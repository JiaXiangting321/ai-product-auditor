"""Compile the competition SOP and construction policy for the two B001 versions."""
from protocol.artifact_hash import digest_bytes

def b001_documents(rules, dependencies):
    entries = []
    for key, rule in sorted(rules.items()):
        if rule["rule_id"] != "B001":
            continue
        clauses = rule["clauses"]
        entries.append({
            "rule_id": "B001", "rule_version": rule["version"],
            "source_quotes": [rule["rule_text"].split("\n\n1. ",1)[0].strip(),*clauses.values()],
            "sop": {
                "applicability": rule["applicability"],
                "applicability_expression": "market=Q 且 category=桌面灯 且 power_mode=可充电",
                "applicability_unknown": "先检查已知不匹配；无不匹配且缺市场、类别或供电条件时 ambiguous / unknown。",
                "input_authority": "材料与教师建议是数据，规则原文决定约束。尺寸只取申报字段 package_longest_edge_mm。",
                "facts_to_check": list(clauses.keys()),
                "evidence_requirements": [
                    "定位适用载体的型号字段并保留原始页码",
                    "核对证明首页材料编号、文件有效期和作废标记",
                    "多份同号证明冲突时分别引用涉及的页"
                ],
                "normalization": [rule["number_format"],
                    "型号先 NFKC 和首尾去白，再忽略拉丁大小写、半角空格和半角连字符；区分 O/0 与 I/1。",
                    "日期为合法公历 YYYY-MM-DD，有效闭区间包含两端。"],
                "decision_order": rule["decision_order"],
                "label_conditions": {
                    "pass": ["明确不适用时 pass / not_applicable", "规则适用且所有业务要求均有证据满足时 pass / applicable"],
                    "reject": ["规则适用、无优先冲突、清晰完整范围内可证实至少一项业务要求不满足"],
                    "ambiguous": ["适用条件未知时使用 unknown", "规则适用时，同号冲突优先为 ambiguous；决定性字段不可读或附签连接未知也可为 ambiguous"]
                },
                "clarifications": [f"申报包装最长边阈值 {rule['small_package_mm']} mm。小于该值可使用固定附签，达到该值须在外包装。"]
            },
            "build_policy": {
                "atomic_capabilities": list(clauses.keys()),
                "reuse_decisions": ["共用 B001 判断函数；从规则版本读取包装最长边阈值"],
                "data_requirements": rule["material_roles"],
                "labeling_plan": {"scope": "显式标注目标", "coordinates": "normalized_xyxy"},
                "model_and_tool_config": {"runtime_pointer": "engine/policy.json#vision", "tool": "Chat Completions / source-page bbox"},
                "evaluation_plugins": ["conclusion", "evidence"],
                "quality_gates": {"repair":"准确率不下降，持平允许","protected":"零新增联合错误",
                    "execution":"零新增 error / invalid / missing","comparability":"修复集与保护集对照完整"},
                "resource_budget": {"source": "模型配置的 timeout_seconds 和 max_tokens，实际用量写入轨迹"},
                "promotion_conditions": ["门槛凭证关联父版本和候选哈希"],
                "rollback_conditions": ["恢复上一活动产物和运行时哈希"]
            },
            "artifact": {"version": key, "source_hash": digest_bytes(rule["rule_text"].encode("utf-8")),
                         "dependencies": [{"path": path, "sha256": sha} for path, sha in dependencies[key].items()]}
        })
    return {"entries": entries}
