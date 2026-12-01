"""Independent public-development evaluation workers. Never imported by the auditor."""
import argparse
from collections import Counter
import contextlib
import importlib.util
import json
import math
import os
import re
from pathlib import Path
import subprocess
import sys
import unicodedata
from tempfile import TemporaryDirectory

if __name__=="__main__" and sys.flags.isolated:
    sys.path.insert(0,str(Path(__file__).resolve().parent))

from evaluate_run import metric, prediction_errors, read_rows, iou
from protocol.contracts import bbox_ok, strict_loads
from protocol.artifact_hash import digest_obj
from vision import read_json, write_json

VERSION = "1.0"


def conclusion(inputs, outputs, references, context):
    result = metric(references, outputs, inputs, context.get("artifact_versions"))
    return report("conclusion", result, [])


def normalized(value):
    return unicodedata.normalize("NFKC", value).strip()


def evidence(inputs, outputs, references, context):
    tasks = {task["audit_unit_id"]: task for task in inputs}
    pages = {(ref["audit_unit_id"], page["material_id"], page["page_index"]): page
             for ref in references for page in ref.get("evidence", [])}
    details = []
    counts = Counter()
    for row in outputs:
        if not isinstance(row, dict) or row.get("audit_unit_id") not in tasks:
            counts["unidentified_or_extra"] += 1
            continue
        uid = row["audit_unit_id"]
        issues = prediction_errors(row, tasks[uid])
        if issues:
            counts["invalid_outputs"] += 1
            details.append({"audit_unit_id": uid, "issues": issues})
            continue
        for item in row["evidence"]:
            page = pages.get((uid, item["material_id"], item["page_index"]), {})
            text = normalized(item["fact"])
            matched = [fact for fact in page.get("visible_facts", [])
                       if fact.get("readable") and normalized(fact["text"]) == text]
            overlaps = [iou(item["bbox"], fact["bbox"]) for fact in matched
                        if bbox_ok(item.get("bbox")) and bbox_ok(fact.get("bbox"))]
            overlap = max(overlaps, default=None)
            status = "verified_text_and_region" if overlap is not None and overlap >= 0.5 else "needs_review"
            counts[status] += 1
            details.append(dict(item, audit_unit_id=uid, reference_iou=overlap, support=status))
    return report("evidence", dict(counts), details)


def report(plugin, metrics, details, version=VERSION):
    return dict(plugin_id=plugin, plugin_version=version, input_schema_version="1.3.1",
                metrics=metrics, diagnostics=details, errors=[])


BUILTINS={"conclusion":conclusion,"evidence":evidence}
IDENTIFIER=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
SYMBOL=re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
REPORT_FIELDS={"plugin_id","plugin_version","input_schema_version","metrics","diagnostics","errors"}


def registry(path):
    registered={key:(VERSION,None) for key in BUILTINS}
    if path is None:
        return registered
    spec=read_json(path)
    if not isinstance(spec,dict) or set(spec)!={"plugins"} or not isinstance(spec["plugins"],list):
        raise ValueError("Manifest needs a plugins array")
    root=path.resolve().parent
    for entry in spec["plugins"]:
        if not isinstance(entry,dict) or set(entry)!={"id","version","entry"} or not all(
            isinstance(value,str) and value.strip() for value in entry.values()
        ):
            raise ValueError("Malformed plugin registration")
        plugin,version=entry["id"],entry["version"]
        file,separator,symbol=entry["entry"].rpartition(":")
        relative=Path(file)
        script=(root/relative).resolve()
        if (not IDENTIFIER.fullmatch(plugin) or plugin in registered or plugin=="all"
                or not IDENTIFIER.fullmatch(version) or not separator or not SYMBOL.fullmatch(symbol)
                or relative.is_absolute() or not script.is_relative_to(root)
                or script.suffix!=".py" or not script.is_file()):
            raise ValueError(f"Invalid or duplicate plugin registration for {plugin}")
        registered[plugin]=(version,(str(script),symbol))
    return registered


def failed(plugin,version,code):
    reasons={
       "plugin_input_mutation":"插件改写了序列化输入副本；本次评估结果已弃用。",
       "plugin_timeout":"插件超过本次评估时限。",
       "plugin_failed":"插件执行失败或报告不符合注册契约。"
    }
    result=report(plugin,{},[],version)
    result["errors"].append({"code":code,"reason":reasons[code]})
    return result


def worker(plugin,version,entry):
    payload=json.load(sys.stdin)
    saved=digest_obj(payload)
    try:
        with contextlib.redirect_stdout(sys.stderr):
            if entry:
                script,symbol=entry
                sys.path.insert(0,str(Path(script).parent))
                spec=importlib.util.spec_from_file_location("_rc_plugin",script)
                module=importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                function=getattr(module,symbol)
            else:
                function=BUILTINS[plugin]
            result=function(**payload)
    except Exception:
        result=failed(plugin,version,"plugin_failed")
    try:
        unchanged=digest_obj(payload)==saved
    except (TypeError,ValueError,RecursionError):
        unchanged=False
    if not unchanged:
        result=failed(plugin,version,"plugin_input_mutation")
    print(json.dumps(result,ensure_ascii=False,allow_nan=False))


def execute(plugin,payload,timeout,registration=None):
    version,entry=registration or (VERSION,None)
    with TemporaryDirectory(prefix="audit-evaluator-") as isolated:
        # Each worker sees an independent JSON copy and never receives original paths.
        safe_env={k:v for k,v in os.environ.items() if k in {"PATH","LANG","LC_ALL","LC_CTYPE","TZ"}}
        try:
            proc=subprocess.run([sys.executable,"-I","-B",str(Path(__file__).resolve()),
                                "--worker",plugin,version,json.dumps(entry)],cwd=isolated,env=safe_env,
                                input=json.dumps(payload,ensure_ascii=False,allow_nan=False),
                                capture_output=True,text=True,timeout=timeout)
            if proc.returncode:
                return failed(plugin,version,"plugin_failed")
            result=strict_loads(proc.stdout)
            if (not isinstance(result,dict) or set(result)!=REPORT_FIELDS
                or result["plugin_id"]!=plugin or result["plugin_version"]!=version
                or result["input_schema_version"]!="1.3.1"
                or not isinstance(result["metrics"],dict)
                or not isinstance(result["diagnostics"],list) or not isinstance(result["errors"],list)):
                return failed(plugin,version,"plugin_failed")
            return result
        except subprocess.TimeoutExpired:
            return failed(plugin,version,"plugin_timeout")
        except (OSError,ValueError,TypeError):
            return failed(plugin,version,"plugin_failed")


def main():
    if sys.argv[1:2]==["--worker"]:
        worker(sys.argv[2],sys.argv[3],json.loads(sys.argv[4]))
        return
    parser=argparse.ArgumentParser()
    parser.add_argument("--plugin",required=True,help="Registered plugin ID or all")
    parser.add_argument("--registry",type=Path,help="JSON plugin registry; Python entry paths are relative to it")
    parser.add_argument("--config",type=Path,help="JSON object mapping plugin IDs to enabled booleans")
    for name in ("inputs","outputs","references","out"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--timeout",type=float,default=60)
    args=parser.parse_args()
    try:
        plugins=registry(args.registry)
    except (OSError,ValueError,TypeError) as exc:
        parser.error(str(exc))
    if args.plugin not in {*plugins,"all"} or not 0<args.timeout or not math.isfinite(args.timeout):
        parser.error("Unknown plugin or invalid timeout")
    if args.out.resolve() in {getattr(args,key).resolve() for key in ("inputs","outputs","references")}:
        parser.error("Plugin report must not overwrite an input")
    payload={k:read_rows(getattr(args,k),False) for k in ("inputs","outputs","references")}
    payload["context"]={"schema_version":"1.3.1","purpose":"public_development"}
    enabled=read_json(args.config) if args.config else {}
    if not isinstance(enabled,dict) or enabled.keys()-plugins.keys() or any(type(v) is not bool for v in enabled.values()):
        parser.error("Unknown plugin ID or non-boolean enabled flag")
    reports={}
    for plugin in plugins if args.plugin=="all" else [args.plugin]:
        if enabled.get(plugin,True):
            reports[plugin]=execute(plugin,payload,args.timeout,plugins[plugin])
            reports[plugin]["call_count"]=1
        else:
            reports[plugin]=report(plugin,{},[],plugins[plugin][0])
            reports[plugin].update(disabled=True,call_count=0)
    write_json(args.out,reports if args.plugin=="all" else reports[args.plugin])


if __name__=="__main__":
    main()
