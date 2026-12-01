"""Parent-bound teacher decisions. Structured proposals can restore only compiled authority."""
import argparse
from copy import deepcopy
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

from advanced import fact_schema, result_from_response
from app import Auditor, compile_rule, load_tasks
from protocol.contracts import strict_loads
from protocol.artifact_hash import digest_bytes, path_digest
from vision import AuditError, material_image, read_json, write_json


def witness_facts(intent, task, rule, inputs):
    witness=intent.get("witness")
    schema=fact_schema(rule["rule_id"])
    if not isinstance(witness,dict) or not schema:
        raise ValueError("缺本规则的结构化决定性事实。")
    facts=witness.get("facts")
    if not isinstance(facts,dict) or set(facts)!={schema[0]}:
        raise ValueError("见证应只包含本规则的结构化原图事实。")
    images={m["material_id"]:digest_bytes(material_image(inputs.parent,m)[0]) for m in task["materials"]}
    if not images or witness.get("image_sha256_by_material")!=images:
        raise ValueError("复核见证与输入材料哈希不一致。")
    return facts


def evaluate_proposal(item, task, rule, inputs):
    try:
        encoded = strict_loads(item["teacher_proposal"])
        intent = encoded.get("intent") if isinstance(encoded,dict) else None
    except (TypeError,ValueError):
        intent = None
    rules = [rule["rule_text"]]
    result = dict(item,rule_id=rule["rule_id"],rule_version=rule["version"],rule_citations=rules,
                  decision="defer",changes=[])
    def conclude(decision, reason, changes=None):
        return result | dict(decision=decision,reason=reason,changes=changes or [])
    if not isinstance(intent,dict):
        # Plain teacher text may explicitly propose a threshold that the cited rule leaves undefined.
        proposal=item["teacher_proposal"]
        terms=re.findall(r"未定义[“「]([^”」]+)[”」]",rule["rule_text"])
        if (re.search(r"(?:设为|设定为|改为|添加|补充|采用|增加|补一个)",proposal)
                and not re.search(r"不应|不要|不得|不能|避免|拒绝|禁止|去掉|移除|取消",proposal)):
            for term in terms:
                if term in proposal and re.search(r"[0-9]+(?:\.[0-9]+)?\s*(?:mm|毫米|厘米|cm)",proposal,re.I):
                    return conclude("reject",f"指定版本未定义「{term}」的范围；普通反馈不能新增阈值。")
        return conclude("defer","普通建议已留痕；缺可复算的结构化见证或正式版本授权，保留当前行为。")
    if intent.get("kind")=="introduce_numeric_threshold":
        term=intent.get("term")
        if (isinstance(term,str) and term and re.search(r"未定义[“「]"+re.escape(term)+r"[”」]",
                  rule["rule_text"]) and type(intent.get("value")) in (int,float)):
            return conclude("reject",f"指定版本明确未定义「{term}」，缺正式版本授权，数值不能进入规则。")
        return conclude("defer","需要带版本的阈值授权和相关适用条件。")
    if intent.get("kind")=="request_decision":
        try:
            facts=witness_facts(intent,task,rule,inputs)
            current=result_from_response(facts,task,rule,{})
        except (KeyError,ValueError,TypeError,OSError,RuntimeError,AuditError):
            return conclude("defer","需补齐绑定源页的决定性事实。")
        if current["label"]=="ambiguous":
            return conclude("defer",current["reason"])
        return conclude("defer","更改单次结论缺可以修改规则参数的依据。")
    if intent.get("kind")!="restore_rule_parameter":
        return conclude("defer","缺受支持的数值参数、源页事实或规则依据。")
    policy=rule.get("numeric_policy",{})
    after=compile_rule(rule).get("numeric_policy",{})
    key=intent.get("parameter")
    if not isinstance(key,str) or key not in after or key not in policy:
        return conclude("defer","该参数没有可核对的编译口径。")
    expected=after[key]
    if type(intent.get("proposed_value")) is not type(expected) or intent["proposed_value"]!=expected:
        return conclude("reject","建议参数与指定版本经编译的原文约束冲突。")
    if expected==policy[key]:
        return conclude("defer","当前执行参数已经符合规则；缺可复现的其他缺陷。")
    quote=intent.get("rule_quote")
    if not isinstance(quote,str) or not quote.strip() or quote not in rule["rule_text"]:
        return conclude("defer","缺指定版本的直接规则引文。")
    try:
        facts=witness_facts(intent,task,rule,inputs)
        amended=deepcopy(rule)
        amended["numeric_policy"][key]=expected
        before=result_from_response(facts,task,rule,{})
        changed=result_from_response(facts,task,amended,{})
    except (KeyError,ValueError,TypeError,OSError,RuntimeError,AuditError):
        return conclude("defer","见证不完整或无法由程序复算，需补材料、页码或字段。")
    old=(before["label"],before["applicability"])
    new=(changed["label"],changed["applicability"])
    if list(old)!=intent["witness"].get("observed_label_and_applicability") or old==new or not changed["evidence"]:
        return conclude("defer","见证没有复现关于该参数的决定性差异。")
    change=dict(path=f"numeric_policy.{key}",before=policy[key],after=expected,
                observed_before=list(old),computed_after=list(new))
    return conclude("accept","同一见证复现旧参数偏差，采纳原文编译口径。", [change])


def bind_engine(candidate):
    engine_digest=path_digest(candidate/"engine")
    manifest=read_json(candidate/"artifact_manifest.json")
    for entry in manifest["entries"]:
        entry.update(sha256=engine_digest,artifact_version="sha256:"+engine_digest)
    write_json(candidate/"artifact_manifest.json",manifest)
    return engine_digest


def iterate(base, feedback, inputs, out):
    parent=path_digest(base)
    packet=read_json(feedback)
    if (packet.get("schema_version")!="1.3.1" or packet.get("base_artifact_sha256")!=parent
            or not isinstance(packet.get("feedback_id"),str) or not packet["feedback_id"].strip()
            or not isinstance(packet.get("items"),list)):
        raise ValueError("Feedback schema or baseline hash mismatch")
    if out.exists() or out.resolve().is_relative_to(base.resolve()):
        raise ValueError("Candidate requires a new directory outside baseline")
    policy=deepcopy(Auditor(base,None).policy)
    tasks=load_tasks(inputs)
    decisions=[]
    seen=set()
    keys={"packet_id","audit_unit_id","teacher_proposal","teacher_source"}
    for item in packet["items"]:
        if (not isinstance(item,dict) or set(item)!=keys
                or not all(isinstance(item[k],str) and item[k].strip() for k in keys)):
            raise ValueError("Malformed feedback item")
        if item["packet_id"] in seen or item["audit_unit_id"] not in tasks:
            raise ValueError("Duplicate packet or unknown repair unit")
        seen.add(item["packet_id"])
        task=tasks[item["audit_unit_id"]]
        try:
            rule=policy["rules"][task["rule_id"]+"@"+task["rule_version"]]
        except KeyError as exc:
            raise ValueError("Feedback task rule is absent from the baseline") from exc
        decision=evaluate_proposal(item,task,rule,inputs)
        decisions.append(decision)
        for change in decision["changes"]:
            rule["numeric_policy"][change["path"].split(".",1)[1]]=change["after"]
    out.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as tmp:
        candidate=Path(tmp)/"candidate"
        shutil.copytree(base,candidate)
        if path_digest(candidate)!=parent:
            raise ValueError("Baseline changed during candidate creation")
        changed=any(item["changes"] for item in decisions)
        if changed:
            write_json(candidate/"engine/policy.json",policy)
            bind_engine(candidate)
        auditor=Auditor(candidate,None)
        write_json(candidate/"iteration_report.json",dict(schema_version="1.3.1",
            action="changed" if changed else "no_change",base_artifact_sha256=parent,
            candidate_engine=auditor.version,feedback_id=packet["feedback_id"],decisions=decisions))
        candidate.rename(out)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    for name in ("base","feedback","input","out"):
        cli.add_argument("--"+name,required=True,type=Path)
    args=cli.parse_args()
    iterate(args.base,args.feedback,args.input,args.out)
