"""Image extraction gateway, response validation and content-addressed cache."""
import base64
import json
import os
import re
import stat
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from protocol.artifact_hash import digest_bytes, digest_obj
from protocol.contracts import bbox_ok, nonempty, regular_bytes, strict_loads
from transport import StagedOpener
from response_diagnostics import sanitize


class AuditError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def material_path(root, material):
    path = root
    for part in material["relative_path"].split("/"):
        path = path / part
        info = path.lstat()
        if (stat.S_ISLNK(info.st_mode) or
                getattr(info, "st_reparse_tag", None) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)):
            raise AuditError("unsafe_material_path", "材料路径包含链接。")
    if not path.resolve().is_relative_to(root.resolve()):
        raise AuditError("unsafe_material_path", "材料路径超出输入目录。")
    return path


def material_image(root, material):
    try:
        raw = regular_bytes(material_path(root, material))
    except (OSError, ValueError) as exc:
        raise AuditError("material_unavailable", "无法读取提交的源材料。") from exc
    media = material["media_type"]
    if media == "image/png" and raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return raw, media
    if media == "image/jpeg" and raw.startswith(b"\xff\xd8\xff"):
        return raw, media
    if media != "application/pdf":
        raise AuditError("invalid_material_image", "源材料内容与声明的图片类型不符。")
    try:
        import pymupdf
    except ImportError as exc:
        raise AuditError("pdf_renderer_unavailable", "PDF 材料需要安装可选依赖 PyMuPDF。") from exc
    try:
        with pymupdf.open(stream=raw, filetype="pdf") as document:
            page = document[material["page_index"] - 1]
            scale = 1800 / max(page.rect.width, page.rect.height)
            image = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            return image.tobytes("png"), "image/png"
    except (ValueError, RuntimeError, IndexError, ZeroDivisionError) as exc:
        raise AuditError("pdf_page_unavailable", "无法渲染指定的 PDF 源页。") from exc


def atomic_text(path, content):
    from tempfile import NamedTemporaryFile

    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent,
                            prefix=f".{path.name}.", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def write_json(path, value):
    atomic_text(path, json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n")


def write_rows(path, items):
    atomic_text(path, "".join(json.dumps(x, ensure_ascii=False, allow_nan=False) + "\n" for x in items))


def read_json(path):
    return strict_loads(regular_bytes(path).decode("utf-8"))


def enum(value, choices):
    if value not in choices:
        raise ValueError(f"Expected one of {choices}")
    return value


def items(value, maximum=400):
    if not isinstance(value, list) or len(value) > maximum:
        raise ValueError("Expected a bounded list")
    return value


def box(value, window=None):
    """Use the source frame. A future extraction crop can supply its normalized window."""
    if not bbox_ok(value):
        return None
    if window is None:
        return value
    x1, y1, x2, y2 = window
    left, top, right, bottom = value
    return [x1 + left * (x2 - x1), y1 + top * (y2 - y1),
            x1 + right * (x2 - x1), y1 + bottom * (y2 - y1)]


def text_or_none(value):
    if value is not None and not nonempty(value, 512):
        raise ValueError("Expected visible text or null")
    return value


COVERAGE = ("complete", "partial", "unclear", "irrelevant")
PAIR_STATES = ("present", "absent", "unreadable")
B001_KEYS = {"label": ("model", "number"), "certificate": ("number", "models", "start", "end")}


def label_or_proof(raw, role):
    expected = "certificate" if role == "certificate_pages" else "label"
    kind = enum(raw["kind"], (expected,))
    coverage = enum(raw["coverage"], COVERAGE[:3])
    obj = {
        "kind": kind, "coverage": coverage, "bbox": box(raw.get("bbox")),
        "validity": enum(raw["validity"], ("active", "void", "unknown")),
        "validity_bbox": box(raw.get("validity_bbox")), "fields": {},
    }
    if kind == "label":
        obj.update(carrier=enum(raw["carrier"], ("package", "tag", "other", "unknown")),
                   connection=enum(raw["connection"], ("attached", "detached", "unknown")),
                   connection_bbox=box(raw.get("connection_bbox")))
    for key in B001_KEYS[kind]:
        field = raw["fields"][key]
        status = enum(field["status"], ("readable", "missing", "unreadable"))
        field_box = box(field.get("bbox"))
        if status == "missing" and coverage != "complete":
            status = "unreadable"
        value = line = None
        if status == "readable":
            value = text_or_none(field["value"])
            line = text_or_none(field.get("line"))
            if value is None:
                raise ValueError("Readable field requires visible value")
        elif status == "missing":
            field_box = field_box or obj["bbox"]
        obj["fields"][key] = {"status": status, "value": value, "line": line, "bbox": field_box}
    return obj


def anchor(raw):
    return {"value": text_or_none(raw["value"]), "bbox": box(raw.get("bbox"))}


def pair_state(raw):
    return {"status": enum(raw["status"], PAIR_STATES), "bbox": box(raw.get("bbox"))}


def parse_page_message(answer, rule, event):
    try:
        return strict_loads(answer)
    except ValueError as exc:
        syntax = exc.__cause__
        if rule != "R050" or not isinstance(syntax, json.JSONDecodeError):
            raise
        # This encoding closes the table where the outer cells array should end.
        # Accept only a complete closing suffix. Never finish a truncated message.
        if not re.fullmatch(r"\}\s*\]\s*\}\s*\]\s*\}\s*", answer[syntax.pos:]):
            raise
        page = strict_loads(answer[:syntax.pos] + "]}]}")
        tables = page["tables"]
        if not isinstance(tables, list) or len(tables) != 1 or tables[0]["kind"] != "matrix":
            raise
        table = tables[0]
        rows, columns = table["rows"], table["columns"]
        cells = table["cells"]
        if not (1 < len(rows) <= 60 and 0 < len(columns) <= 60 and len(cells) == 1
                and isinstance(cells[0], list) and len(cells[0]) == len(rows) * len(columns)):
            raise
        # Bind each cell to one header on each axis using its own geometry.
        # Duplicate assignments or ambiguous intersections invalidate the recovery.
        def centers(headers, axis):
            if not all(isinstance(h, dict) and bbox_ok(h["bbox"]) and nonempty(h["value"], 512) for h in headers):
                raise ValueError("Missing matrix anchor")
            if len({h["value"] for h in headers}) != len(headers):
                raise ValueError("Duplicate matrix anchor")
            return [(h["bbox"][axis] + h["bbox"][axis + 2]) / 2 for h in headers]

        ys, xs = centers(rows, 1), centers(columns, 0)
        grid = [[None for _ in columns] for _ in rows]
        for cell in cells[0]:
            bounds = cell["bbox"]
            if not bbox_ok(bounds):
                raise
            rr = [i for i, y in enumerate(ys) if bounds[1] < y < bounds[3]]
            cc = [j for j, x in enumerate(xs) if bounds[0] < x < bounds[2]]
            if len(rr) != 1 or len(cc) != 1 or grid[rr[0]][cc[0]] is not None:
                raise
            grid[rr[0]][cc[0]] = cell
        table["cells"] = grid
        event["matrix_response_recovery"] = {"method": "unique_header_intersections",
                                             "raw_sha256": digest_bytes(answer.encode()),
                                             "rows": len(rows), "columns": len(columns)}
        return page


def component_table(raw):
    kind = enum(raw["kind"], ("list", "matrix"))
    result = {"kind": kind, "coverage": enum(raw["coverage"], COVERAGE[:3]),
              "bbox": box(raw.get("bbox"))}
    if kind == "list":
        result["records"] = [
            pair_state(row) | {"component": anchor(row["component"]), "model": anchor(row["model"])}
            for row in items(raw["records"])
        ]
        return result
    rows = [anchor(row) for row in items(raw["rows"], 60)]
    columns = [anchor(col) for col in items(raw["columns"], 60)]
    cells = [[pair_state(cell) for cell in items(row, 60)] for row in items(raw["cells"], 60)]
    if not rows or not columns or len(cells) != len(rows) or any(len(row) != len(columns) for row in cells):
        raise ValueError("Matrix does not align with its visible row and column headings")
    legend = raw["legend"]
    normalized = {"bbox":box(legend.get("bbox")),"entry_boxes":{}}
    for state in ("present","absent"):
        entry=legend[state]
        normalized[state]=text_or_none(entry["value"] if isinstance(entry,dict) else entry)
        prior=legend.get("entry_boxes",{}).get(state)
        normalized["entry_boxes"][state]=box(entry.get("bbox") if isinstance(entry,dict) else prior)
    result.update(rows=rows,columns=columns,cells=cells,legend=normalized)
    if (not normalized["present"] or not normalized["absent"]
            or normalized["present"].strip()==normalized["absent"].strip()):
        result["coverage"] = "unclear"
        for row in cells:
            for cell in row:
                cell["status"] = "unreadable"
    return result


def normalize(raw, rule, role):
    result = {"coverage": enum(raw["coverage"], COVERAGE), "region": box(raw.get("region"))}
    if rule == "B001":
        result["objects"] = [label_or_proof(row, role) for row in items(raw["objects"], 40)]
        count = len(result["objects"])
    else:
        result["tables"] = [component_table(row) for row in items(raw["tables"], 20)]
        count = len(result["tables"])
    if count and result["coverage"] == "irrelevant":
        raise ValueError("Irrelevant page contradicts its observed objects")
    return result


def response_usage(response):
    usage = response.get("usage")
    if isinstance(usage, dict):
        return {key: value for key, value in usage.items() if type(value) is int and value >= 0}
    return None


def completion_text(response):
    choice = response["choices"][0]
    if choice.get("finish_reason") not in (None, "stop"):
        raise ValueError("Response did not finish")
    answer = choice["message"]["content"].strip()
    if answer.startswith("```json\n") and answer.endswith("```"):
        answer = answer[8:-3].strip()
    return answer


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Vision:
    def __init__(self, config, prompts, cache_dir):
        self.config = config
        self.prompts = prompts
        self.cache_dir = cache_dir if config["cache"] else None
        self.diagnostic_dir = cache_dir.parent/"invalid-responses" if cache_dir is not None else None
        self.gateway = os.environ.get("OPENAI_BASE_URL", "").strip().rstrip("/")
        self.opener = StagedOpener()

    def extract(self, root, material, rule, rule_version, events):
        image, media_type = material_image(root, material)
        model = self.config["model"]
        image_hash = digest_bytes(image)
        event = {"material_id": material["material_id"], "page_index": material["page_index"],
                 "model": model, "rule_id":rule, "rule_version":rule_version, "image_sha256": image_hash, "call_count": 0, "usage": None,
                 "request_ms": None, "cache_hit": False, "status": "pending"}
        events.append(event)
        try:
            result = self._extract(image, media_type, material["role"], rule, event)
            if rule=="R050":
                from matrix_geometry import reconcile_page
                reconcile_page(result,image,event)
        except AuditError as exc:
            event.update(status="error", error_code=exc.code)
            raise
        event["status"] = "completed"
        return result

    def _extract(self, image, media_type, role, rule, event):
        self.connection_secret()
        key = digest_obj({"image": event["image_sha256"], "media_type": media_type, "role": role, "rule": rule, "rule_version":event["rule_version"],
                          "vision_configuration": self.config, "prompts": [self.prompts["common"],self.prompts[rule]],
                          "gateway": self.gateway})
        cached = self.cache_dir / f"{key}.json" if self.cache_dir is not None else None
        if cached is not None and cached.is_file():
            try:
                result = normalize(read_json(cached), rule, role)
                event.update(cache_hit=True, cache_key=key)
                return result
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        prompt = self.prompts["common"] + f"\n当前申报材料角色为 {role}。\n" + self.prompts[rule]
        url = f"data:{media_type};base64," + base64.b64encode(image).decode("ascii")
        content = [{"type": "text", "text": prompt},
                   {"type": "image_url", "image_url": {"url": url, "detail": self.config["image_detail"]}}]
        event["cache_key"] = key
        answer = self.complete(content, event)
        try:
            result = normalize(parse_page_message(answer, rule, event), rule, role)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            event["parse_error_type"] = type(exc).__name__
            event["validation_stage"]="page_facts"
            self.retain_invalid(answer,event)
            raise AuditError("invalid_model_response", "视觉响应未满足结构化事实约定。") from exc
        if cached is not None:
            try:
                write_json(cached, result)
            except OSError:
                event["cache_write_error"] = True
        return result

    def retain_invalid(self,answer,event):
        if self.diagnostic_dir is None:
            return
        redacted,truncated=sanitize(answer,os.environ.get("OPENAI_API_KEY"))
        name=uuid4().hex+".json"
        try:
            write_json(self.diagnostic_dir/name,{
                "response":redacted,"truncated":truncated,
                "request_id":event.get("request_id"),"http_status":event.get("http_status"),
                "stage":event.get("validation_stage"),
                "field":event.get("validation_field"),"code":event.get("validation_code"),
                "exception":event.get("parse_error_type",event.get("response_parse_error_type")),
            })
        except OSError:
            event["invalid_response_write_error"]=True
            return
        event["invalid_response_path"]="invalid-responses/"+name

    def connection_secret(self):
        if not self.config["model"]:
            raise AuditError("model_not_configured", "构建配置缺少视觉模型 ID。")
        if not self.gateway:
            raise AuditError("gateway_not_configured", "未配置环境变量 OPENAI_BASE_URL。")
        secret = os.environ.get("OPENAI_API_KEY")
        if not secret:
            raise AuditError("api_key_missing", "未配置环境变量 OPENAI_API_KEY。")
        parsed = urlsplit(self.gateway)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or
                parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise AuditError("invalid_gateway_url", "视觉网关需为不含凭据或查询参数的 HTTP(S) 基地址。")
        return secret

    def complete(self, content, event):
        secret = self.connection_secret()
        payload = dict(self.config["request_options"], model=self.config["model"],
                       messages=[{"role": "user", "content": content}])
        payload[self.config["token_limit_field"]] = self.config["max_tokens"]
        if self.config["response_format_json"]:
            payload["response_format"] = {"type": "json_object"}
        request = urllib.request.Request(self.gateway + "/chat/completions",
                                         data=json.dumps(payload, ensure_ascii=False).encode(),
                                         headers={"Content-Type": "application/json",
                                                  "Authorization": "Bearer " + secret})
        started = time.monotonic()
        event.update(call_count=1)
        try:
            options = {"event": event} if isinstance(self.opener, StagedOpener) else {}
            if not options:
                event["transport"] = {"route": "unknown", "failure_stage": None, "stages": {}}
            with self.opener.open(request, timeout=self.config["timeout_seconds"], **options) as response:
                event["http_status"] = response.status
                data = response.read(4 * 1024 * 1024 + 1)
        except urllib.error.HTTPError as exc:
            event["http_status"] = exc.code
            try:
                response = strict_loads(exc.read(4 * 1024 * 1024 + 1).decode("utf-8"))
                event["usage"] = response_usage(response)
            except (ValueError, TypeError, AttributeError, OSError):
                pass
            exc.close()
            raise AuditError("model_http_error", f"视觉网关请求返回 HTTP {exc.code}。") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            cause = getattr(exc, "reason", exc)
            if not event["transport"]["failure_stage"]:
                event["transport"]["failure_stage"] = "unknown"
            event["transport_exception"] = type(cause).__name__
            if type(getattr(cause, "errno", None)) is int:
                event["transport_errno"] = cause.errno
            code = "model_timeout" if isinstance(cause, TimeoutError) else "model_connection_error"
            raise AuditError(code, "视觉网关连接失败或请求超时。") from exc
        finally:
            event["request_ms"] = round((time.monotonic() - started) * 1000, 2)
        try:
            if len(data) > 4 * 1024 * 1024:
                raise ValueError("Oversized response")
            response = strict_loads(data.decode("utf-8"))
            event["usage"] = response_usage(response)
            return completion_text(response)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            event.update(response_parse_error_type=type(exc).__name__,
                         validation_stage="provider_envelope",validation_field="$response",
                         validation_code="invalid_provider_envelope")
            self.retain_invalid(data.decode("utf-8",errors="replace"),event)
            raise AuditError("invalid_model_response", "视觉响应未满足消息约定。") from exc
