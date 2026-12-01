"use strict";

const byId = id => document.getElementById(id);
const filter = byId("rule-filter"), picker = byId("task-select"), run = byId("run");
const viewer = byId("viewer"), frame = byId("image-frame"), image = byId("material-image");
const overlay = byId("evidence-box"), zoom = byId("zoom"), locationLine = byId("location");
const cropPreview = byId("crop-preview"), crop = byId("evidence-crop");
const reason = byId("reason"), verdict = byId("verdict"), findings = byId("findings");
const runtime = byId("runtime"), message = byId("viewer-message");
const numberComparison = byId("number-comparison"), numberViews = byId("number-views");
const weightCalculation = byId("weight-calculation");
const roles = {package_photos: "包装实拍", tag_photos: "附签实拍", certificate_pages: "证明文件"};
const metadataNames = {
  market: "市场", category: "类别", power_mode: "供电方式", declared_model: "申报型号",
  package_longest_edge_mm: "包装最长边（mm）", declared_components: "申报配对"
};
const labels = {pass: "通过", reject: "驳回", ambiguous: "不确定", error: "执行失败"};
const ruleKey = task => task.rule_id + "@" + task.rule_version;
const ruleLabel = key => key.replace("@", " · ");
let tasks = [], rules = {}, cases = {}, current = null, shownMaterial = null, activeBox = null;

async function request(url, options) {
  const response = await fetch(url, options);
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.message || "请求失败。");
  return payload;
}

function resetResult() {
  reason.textContent = "点击运行审核，查看结论和对应证据。";
  verdict.hidden = runtime.hidden = numberComparison.hidden = weightCalculation.hidden = true;
  findings.replaceChildren();
  numberViews.replaceChildren();
  weightCalculation.replaceChildren();
}

function addDeclaration(container, key, value) {
  const term = document.createElement("dt"), detail = document.createElement("dd");
  term.textContent = key;
  detail.textContent = value;
  container.append(term, detail);
}

function showDeclaration() {
  const key = ruleKey(current);
  byId("rule-version").textContent = ruleLabel(key);
  byId("rule-title").textContent = rules[key]?.title || "";
  byId("rule-text").textContent = rules[key]?.rule_text || "";
  const declaration = byId("declaration");
  declaration.replaceChildren();
  addDeclaration(declaration, "审核基准日", current.review_date);
  const sample = cases[current.audit_unit_id];
  if (sample) {
    const source = {
      archived_real_response: "归档真实模型响应",
      archived_visual_facts_with_reviewed_corrections: "归档模型事实（含人工复核修正）",
      synthetic_facts: "合成对照事实"
    }[sample.source];
    if (source) addDeclaration(declaration, "演示响应来源", source);
  }
  Object.entries(current.metadata).forEach(([name, value]) => {
    if (name === "material_context") return;
    const formatted = name === "declared_components" && Array.isArray(value)
      ? value.map(item => item.component_id + " × " + item.model).join("、")
      : typeof value === "object" ? JSON.stringify(value) : String(value);
    addDeclaration(declaration, metadataNames[name] || name, formatted);
  });
}

function materialCaption(material, index) {
  return (roles[material.role] || material.role) + " " + (index + 1) + " · 源页 " + material.page_index;
}

function moveToBox() {
  if (!activeBox || frame.hidden || !image.complete || !image.naturalWidth) return;
  const outer = viewer.getBoundingClientRect(), box = overlay.getBoundingClientRect();
  viewer.scrollLeft += box.left + box.width / 2 - outer.left - outer.width / 2;
  viewer.scrollTop += box.top + box.height / 2 - outer.top - outer.height / 2;
}

function setBox(box) {
  activeBox = box;
  cropPreview.hidden = true;
  overlay.hidden = !box;
  if (!box) return;
  const [left, top, right, bottom] = box;
  Object.assign(overlay.style, {left: left * 100 + "%", top: top * 100 + "%",
    width: (right - left) * 100 + "%", height: (bottom - top) * 100 + "%"});
  requestAnimationFrame(moveToBox);
}

function drawCrop(canvas, source, box) {
  const [left, top, right, bottom] = box;
  const w = source.naturalWidth, h = source.naturalHeight;
  const x1 = Math.floor(left * w), y1 = Math.floor(top * h);
  canvas.width = Math.ceil(right * w) - x1;
  canvas.height = Math.ceil(bottom * h) - y1;
  canvas.getContext("2d").drawImage(source, x1, y1, canvas.width, canvas.height, 0, 0, canvas.width, canvas.height);
}

function materialUrl(material_id, page_index) {
  return "/api/material?" + new URLSearchParams({unit: current.audit_unit_id, material: material_id, page: page_index});
}

function paintCrop() {
  if (!activeBox || frame.hidden || !image.complete || !image.naturalWidth) return;
  drawCrop(crop, image, activeBox);
  cropPreview.hidden = false;
}

function showNumberComparison(views) {
  for (const [index, {value, proof}] of views.entries()) {
    const figure = document.createElement("figure");
    const caption = document.createElement("figcaption");
    const reading = document.createElement("strong");
    const sourceLabel = document.createElement("p");
    const role = index === 0 ? "主图" : "补图";
    caption.textContent = role;
    reading.textContent = value ?? "编号不可确认";
    sourceLabel.textContent = "材料 " + proof.material_id + " · 源页 " + proof.page_index;
    figure.append(caption, reading, sourceLabel);
    if (proof.bbox) {
      const canvas = document.createElement("canvas");
      canvas.setAttribute("aria-label", role + "材料编号裁图");
      canvas.hidden = true;
      figure.append(canvas);
      const source = new Image();
      source.onload = () => {
        drawCrop(canvas, source, proof.bbox);
        canvas.hidden = false;
      };
      source.onerror = () => figure.append("无法显示裁图");
      source.src = materialUrl(proof.material_id, proof.page_index);
    } else {
      figure.append("编号仅定位到源页");
    }
    numberViews.append(figure);
  }
  numberComparison.hidden = false;
}

function showWeightCalculation(calculation, label) {
  const {actual_g, base_g, percent, allowed_g, comparison} = calculation;
  const relations = {
    equal: "恰好等于上限", below: "小于上限", above: "超过上限", nonpositive: "包装标称重量须均大于零"
  };
  const lines = [
    "实际差值 " + actual_g + " g",
    "允许差值 " + base_g + " g × " + percent + "% = " + allowed_g + " g",
    relations[comparison] + "，判定" + labels[label]
  ];
  for (const text of lines) {
    const item = document.createElement("li");
    item.textContent = text;
    weightCalculation.append(item);
  }
  weightCalculation.hidden = false;
}

function showMaterial(material, proof = null) {
  setBox(proof?.bbox || null);
  byId("materials").querySelectorAll("button").forEach(button => {
    button.setAttribute("aria-pressed", String(button.dataset.material === material?.material_id));
  });
  if (!material) {
    frame.hidden = true;
    message.hidden = false;
    message.textContent = "该任务未提交可供查看的材料。";
    locationLine.textContent = "";
    return;
  }
  const caption = materialCaption(material, current.materials.indexOf(material));
  locationLine.textContent = proof
    ? caption + " · " + (proof.bbox ? "已定位到图中区域" : "仅可定位到源页")
    : caption + " · 选择证据可查看对应位置。";
  if (shownMaterial === material) {
    paintCrop();
    return;
  }
  shownMaterial = material;
  viewer.scrollTo(0, 0);
  message.hidden = false;
  message.textContent = "正在载入原图…";
  frame.hidden = true;
  image.alt = caption;
  image.src = materialUrl(material.material_id, material.page_index);
}

image.addEventListener("load", () => {
  message.hidden = true;
  frame.hidden = false;
  paintCrop();
  requestAnimationFrame(moveToBox);
});
image.addEventListener("error", () => {
  frame.hidden = true;
  message.hidden = false;
  message.textContent = "无法显示此源页。";
});
zoom.addEventListener("change", () => {
  frame.style.setProperty("--zoom", zoom.value + "%");
  requestAnimationFrame(moveToBox);
});

function selectTask() {
  current = tasks.find(task => task.audit_unit_id === picker.value);
  run.disabled = !current;
  if (!current) return;
  shownMaterial = null;
  resetResult();
  showDeclaration();
  zoom.value = "100";
  frame.style.setProperty("--zoom", "100%");
  const tabs = byId("materials");
  tabs.replaceChildren();
  current.materials.forEach((material, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.material = material.material_id;
    button.textContent = materialCaption(material, index);
    button.addEventListener("click", () => {
      findings.querySelectorAll("button").forEach(link => link.setAttribute("aria-pressed", "false"));
      showMaterial(material);
    });
    tabs.append(button);
  });
  showMaterial(current.materials[0]);
}

function filterTasks() {
  picker.replaceChildren();
  tasks.filter(task => ruleKey(task) === filter.value).forEach((task, index) => {
    const model = task.metadata.declared_model;
    const suffix = task.audit_unit_id.slice(-8);
    const caption = cases[task.audit_unit_id]?.caption;
    picker.add(new Option((caption || ((model ? model + " · " : "") + "单元 " + (index + 1))) + " · " + suffix, task.audit_unit_id));
  });
  selectTask();
}

function showResult(payload) {
  const prediction = payload.prediction;
  const state = prediction.label || prediction.execution_status;
  verdict.textContent = labels[state];
  verdict.dataset.state = state;
  verdict.hidden = false;
  reason.textContent = prediction.reason;
  runtime.textContent = [prediction.applicability, "视觉请求 " + payload.call_count + " 次",
    Math.round(prediction.latency_ms) + " ms", prediction.error_code, prediction.artifact_version].filter(Boolean).join(" · ");
  runtime.hidden = false;
  if (payload.number_comparison) showNumberComparison(payload.number_comparison);
  if (payload.weight_calculation) showWeightCalculation(payload.weight_calculation, state);
  if (payload.date_sources) {
    const dates = document.createElement("ul");
    dates.setAttribute("aria-label", "日期来源");
    const lines = [
      ...payload.date_sources.document.map(row =>
        "证明 " + row.material_id + " 第 " + row.page_index + " 源页 · " +
        row.field + " " + (row.value || "待确认")),
      ...Object.entries(payload.date_sources.task).map(([field, value]) =>
        "任务 · " + field + " " + (value || "待确认"))
    ];
    for (const text of lines) {
      const row = document.createElement("li");
      row.textContent = text;
      dates.append(row);
    }
    findings.append(dates);
  }
  const seen = new Set();
  const sections = new Map();
  payload.findings.forEach(finding => {
    finding.evidence.forEach(proof => {
      const key = JSON.stringify(proof);
      if (seen.has(key) || !prediction.evidence.some(item => JSON.stringify(item) === key)) return;
      seen.add(key);
      let section = sections.get(finding.reason);
      if (!section) {
        section = document.createElement("section");
        section.className = "finding";
        if (finding.reason !== prediction.reason) {
          const title = document.createElement("p");
          title.textContent = finding.reason;
          section.append(title);
        }
        sections.set(finding.reason, section);
        findings.append(section);
      }
      const button = document.createElement("button");
      button.type = "button";
      button.className = "evidence-link";
      button.setAttribute("aria-pressed", "false");
      button.textContent = proof.fact;
      button.title = proof.rule_quote || "";
      button.addEventListener("click", () => {
        findings.querySelectorAll("button").forEach(link => link.setAttribute("aria-pressed", String(link === button)));
        const material = current.materials.find(item => item.material_id === proof.material_id &&
          item.page_index === proof.page_index);
        showMaterial(material, proof);
      });
      section.append(button);
    });
  });
}

filter.addEventListener("change", filterTasks);
picker.addEventListener("change", selectTask);
run.addEventListener("click", async () => {
  run.disabled = filter.disabled = picker.disabled = true;
  resetResult();
  setBox(null);
  reason.textContent = "正在审核申报和材料…";
  try {
    showResult(await request("/api/audit", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({audit_unit_id: current.audit_unit_id})}));
  } catch (error) {
    reason.textContent = error.message || "审核请求失败。";
  } finally {
    run.disabled = filter.disabled = picker.disabled = false;
  }
});

request("/api/tasks").then(payload => {
  tasks = payload.tasks;
  rules = payload.rules;
  cases = payload.cases || {};
  const exportNames = {"predictions.jsonl":"审核预测","annotations.jsonl":"标注结果",
    "conclusion.json":"结论评估","evidence.json":"证据评估","resource-report.json":"资源记录"};
  const exportLinks = byId("export-links");
  for (const name of payload.exports || []) {
    if (!exportNames[name]) continue;
    const link = document.createElement("a");
    link.href = "/exports/" + name;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = exportNames[name];
    exportLinks.append(link);
  }
  byId("exports").hidden = exportLinks.childElementCount === 0;
  byId("model-status").textContent = payload.mode === "recorded"
    ? "本地离线回放 · 无模型请求"
    : "实时审核 · " + (payload.model || "视觉模型未配置");
  run.textContent = payload.mode === "recorded" ? "查看审核回放" : "运行审核";
  const keys = [...new Set(tasks.map(ruleKey))].sort();
  const primary = keys.indexOf("R041@3.0");
  if (primary > 0) keys.unshift(...keys.splice(primary, 1));
  keys.forEach(key => filter.add(new Option(ruleLabel(key), key)));
  filterTasks();
}).catch(error => { reason.textContent = error.message; });
