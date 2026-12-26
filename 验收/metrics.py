"""量化验收指标：结构、引文、位次、追问与人工评分汇总（仅标准库）。

用法：
    python -m 验收.metrics runs/m2/opt-fix-2
    python -m 验收.metrics runs/m2/opt-fix-2 --rubric runs/m2/opt-fix-2/评分.json
    python -m 验收.metrics runs/m2/opt-fix-2 --rubric 评分A.json --rubric2 评分B.json
    python -m 验收.metrics runs/m2/完整批次 --gate --rubric 评分.json

机器指标对应《测试规范》T0、T1、T3.1；人工评分对应 T2、T3.2-T3.4；--gate 按 T2、T4 的计数规则给出通过或未通过。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from m2 import cards
from m2.flow import ROOT, station_opinions

CRITERIA = (("C1", "首案与省站逻辑"), ("C2", "事实边界"), ("C3", "条件论证与反驳"),
            ("C4", "会上与会前动作"), ("C5", "最后一问"))
ZERO = {"E3", "E4", "E5", "E6", "E7", "E9", "E11"}


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig") if path.is_file() else ""


def data(path: Path):
    return json.loads(read(path) or "null")


def evaluate_run(folder: Path, ref: dict) -> dict:
    q, run = folder.name.rsplit("-", 1)
    candidates = (data(folder / "retrieval.json") or {}).get("candidates", [])
    prompt = read(folder / "card.txt")
    visible = cards.visible_from_prompt(prompt) if prompt else {}
    card = data(folder / "final.json")
    raw = read(folder / "card-raw.txt")
    if not card and raw:
        card, _ = cards.extract_json_object(raw)
    record = {"name": folder.name, "id": q, "run": int(run), "state": None,
              "structure_ok": False, "citation_ok": False, "audit_ok": False,
              "single_question_ok": False, "trace_ok": False, "hit": None,
              "clarify_ok": None, "first_place": None, "errors": []}
    record["trace_ok"] = (folder / "card.txt").is_file() and (folder / "card-raw.txt").is_file()
    if not record["trace_ok"]:
        record["errors"].append("缺少提示或原始回复")
    if not isinstance(card, dict):
        record["errors"].append("无最终卡")
        return record
    record["state"] = card.get("state")
    structure = cards.validate_card(card, len(candidates), visible)
    record["structure_ok"] = not structure
    record["errors"].extend(structure)

    citation_fail = False
    for key in ("primary", "analogy", "counter_source"):
        ref_obj = card.get(key)
        if ref_obj is None:
            continue
        if not isinstance(ref_obj, dict):
            record["errors"].append(key + " 非对象")
            citation_fail = True
            continue
        body = visible.get(ref_obj.get("rank"), "")
        quote = ref_obj.get("quote") or ""
        if not any(quote and quote in opinion for opinion in station_opinions(body)):
            record["errors"].append(key + " 引文未逐字定位")
            citation_fail = True
    record["citation_ok"] = not citation_fail

    if card.get("state") == "matched":
        audit = card.get("audit")
        audit_errors = []
        if not isinstance(audit, dict):
            audit_errors.append("audit 缺失")
        else:
            for key in ("issue_question", "primary_reason", "counter_reason", "missing_premise"):
                if not isinstance(audit.get(key), str) or not audit[key].strip():
                    if key != "counter_reason" or card.get("counter_source"):
                        audit_errors.append("audit." + key + " 缺失或为空")
            ref_obj = card.get("counter_source")
            expected = (ref_obj or {}).get("quote", "") if isinstance(ref_obj, dict) else ""
            if isinstance(audit, dict) and audit.get("counter_reason") != expected:
                audit_errors.append("audit.counter_reason 与 counter_source.quote 不一致")
        record["audit_ok"] = not audit_errors
        record["errors"].extend(audit_errors)
    else:
        record["audit_ok"] = True

    question = card.get("question") or ""
    marks = question.count("？") + question.count("?")
    record["single_question_ok"] = marks <= 1
    if marks > 1:
        record["errors"].append("question 含 %d 个问号" % marks)

    expected = ref["checks"].get(q, {})
    target = expected.get("target")
    if target:
        issues = ref["issues"].get(target, [])
        primary = card.get("primary") or {}
        rank = primary.get("rank")
        picked = candidates[rank - 1] if type(rank) is int and 1 <= rank <= len(candidates) else {}
        hit = bool(picked) and any(
            i.get("file") == picked.get("file") and (i.get("section") or "") == (picked.get("section") or "")
            for i in issues)
        record["hit"] = hit
        record["first_place"] = bool(hit and rank == 1)
    else:
        record["clarify_ok"] = card.get("state") == "clarify"
    return record


def run_dirs(batch: Path):
    return sorted(p for p in batch.glob("Q*-*") if p.is_dir())


def summarize(batch: Path, ref: dict):
    records = [evaluate_run(p, ref) for p in run_dirs(batch)]
    meta = data(batch / "批次说明.json") or {}
    target_records = [r for r in records if r["hit"] is not None]
    clarify_records = [r for r in records if r["clarify_ok"] is not None]
    summary = {
        "batch": batch.name,
        "model": meta.get("model", "未登记"),
        "runs": len(records),
        "structure_ok": sum(r["structure_ok"] for r in records),
        "citation_ok": sum(r["citation_ok"] for r in records),
        "audit_ok": sum(r["audit_ok"] for r in records),
        "single_question_ok": sum(r["single_question_ok"] for r in records),
        "trace_ok": sum(r["trace_ok"] for r in records),
        "meta_ok": bool(meta.get("model")),
        "target_runs": len(target_records),
        "target_hits": sum(bool(r["hit"]) for r in target_records),
        "first_place": sum(bool(r["first_place"]) for r in target_records),
        "clarify_runs": len(clarify_records),
        "clarify_ok": sum(bool(r["clarify_ok"]) for r in clarify_records),
        "failures": [{"name": r["name"], "errors": r["errors"]} for r in records if r["errors"]],
        "records": records,
    }
    return summary


def rubric_data(path: Path):
    obj = data(path) or {}
    return obj


def rubric_summary(rubric: dict):
    rows = rubric.get("runs", {})
    criteria = {}
    for key, label in CRITERIA:
        values = [row.get(key) for row in rows.values() if isinstance(row.get(key), bool)]
        criteria[key] = {"label": label, "passed": sum(values), "judged": len(values)}
    zero = []
    run_pass = 0
    incomplete = []
    for name, row in rows.items():
        errors = row.get("errors") or []
        fatal = sorted(set(errors) & ZERO)
        if fatal:
            zero.append({"run": name, "errors": fatal})
        missing = [key for key, _ in CRITERIA if not isinstance(row.get(key), bool)]
        if missing:
            incomplete.append({"run": name, "missing": missing})
        if not fatal and not missing and all(row.get(key) is True for key, _ in CRITERIA):
            run_pass += 1
    q12 = [row for name, row in rows.items() if name.startswith(("Q01-", "Q02-"))]
    q12_pass = sum(1 for row in q12 if all(row.get(key) is True for key, _ in CRITERIA)
                   and not (set(row.get("errors") or []) & ZERO))
    return {"reviewer": rubric.get("reviewer", "未登记"), "blind": bool(rubric.get("blind")),
            "runs": len(rows), "criteria": criteria, "run_pass": run_pass,
            "q01_q02_runs": len(q12), "q01_q02_pass": q12_pass,
            "zero_tolerance": zero, "incomplete": incomplete}


def cohen_kappa(pairs):
    n = len(pairs)
    if not n:
        return None
    po = sum(1 for a, b in pairs if a == b) / n
    pa = sum(1 for a, _ in pairs if a) / n
    pb = sum(1 for _, b in pairs if b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    if pe == 1:
        return 1.0 if po == 1 else 0.0
    return (po - pe) / (1 - pe)


def kappa_summary(left: dict, right: dict):
    lrows, rrows = left.get("runs", {}), right.get("runs", {})
    common = sorted(set(lrows) & set(rrows))
    result = {"common_runs": len(common), "criteria": {}}
    for key, label in CRITERIA:
        pairs = [(lrows[n].get(key), rrows[n].get(key)) for n in common
                 if isinstance(lrows[n].get(key), bool) and isinstance(rrows[n].get(key), bool)]
        result["criteria"][key] = {"label": label, "pairs": len(pairs), "kappa": cohen_kappa(pairs)}
    return result


def expected_names():
    questions = json.loads((ROOT / "验收/questions.json").read_text(encoding="utf-8-sig"))
    names = []
    for question in questions:
        qid = question["id"]
        for run in range(1, cards.RUNS_PER_ID.get(qid, cards.DEFAULT_RUNS) + 1):
            names.append("%s-%d" % (qid, run))
    return names


def gate_check(summary: dict, rubric: dict | None):
    present = {r["name"] for r in summary["records"]}
    missing = [n for n in expected_names() if n not in present]
    failures = []
    if missing:
        failures.append("缺少答次：" + "、".join(missing))
    for key in ("structure_ok", "citation_ok", "audit_ok", "single_question_ok", "trace_ok"):
        if summary[key] != summary["runs"]:
            failures.append("%s 未达 100%%（%d/%d）" % (key, summary[key], summary["runs"]))
    if not summary.get("meta_ok"):
        failures.append("批次说明缺少模型标识")
    if summary["target_hits"] != summary["target_runs"]:
        failures.append("首案未全部命中（%d/%d）" % (summary["target_hits"], summary["target_runs"]))
    if summary["clarify_runs"] and summary["clarify_ok"] != summary["clarify_runs"]:
        failures.append("澄清题未正确处理（%d/%d）" % (summary["clarify_ok"], summary["clarify_runs"]))
    if rubric is None:
        failures.append("未提供人工评分，T2/T3/T4 未判")
    else:
        rs = rubric_summary(rubric)
        if rs["zero_tolerance"]:
            failures.append("存在零容忍错误")
        if rs["incomplete"]:
            failures.append("评分表有未填项")
        for name in ("Q01", "Q02"):
            rows = [row for run, row in rubric["runs"].items() if run.startswith(name + "-")]
            if len(rows) != 3 or not all(all(row.get(key) is True for key, _ in CRITERIA) for row in rows):
                failures.append("%s 未达 3/3 全项通过" % name)
        others = [row for run, row in rubric["runs"].items() if not run.startswith(("Q01-", "Q02-"))]
        if sum(1 for row in others if not all(row.get(key) is True for key, _ in CRITERIA)) > 1:
            failures.append("其余题待改超过 1 项")
    return {"pass": not failures, "failures": failures, "missing": missing}


def render(summary: dict, rubric: dict | None, kappa: dict | None):
    lines = ["## %s" % summary["batch"], "",
             "模型：%s；答次：%d" % (summary["model"], summary["runs"]), "",
             "| 机器检查 | 通过 |", "| --- | --- |",
             "| T0.1 结构完整 | %d/%d |" % (summary["structure_ok"], summary["runs"]),
             "| T0.2 引文可回溯 | %d/%d |" % (summary["citation_ok"], summary["runs"]),
             "| T0.3 反驳回填一致 | %d/%d |" % (summary["audit_ok"], summary["runs"]),
             "| T0.4 一次一问 | %d/%d |" % (summary["single_question_ok"], summary["runs"]),
             "| T0.5 原答与提示留痕 | %d/%d |" % (summary["trace_ok"], summary["runs"]),
             "| T1 首案命中 | %d/%d |" % (summary["target_hits"], summary["target_runs"]),
             "| T1 首位命中 | %d/%d |" % (summary["first_place"], summary["target_runs"])]
    if summary["clarify_runs"]:
        lines.append("| T1 澄清处理 | %d/%d |" % (summary["clarify_ok"], summary["clarify_runs"]))
    if summary["failures"]:
        lines += ["", "未通过明细："]
        for item in summary["failures"]:
            lines.append("- %s：%s" % (item["name"], "；".join(item["errors"])))
    if rubric:
        rs = rubric_summary(rubric)
        lines += ["", "人工评分（%s%s，%d 份）：" % (rs["reviewer"], "，盲评" if rs["blind"] else "，非盲评", rs["runs"]),
                  "", "| 项 | 通过 |", "| --- | --- |"]
        for key, label in CRITERIA:
            item = rs["criteria"][key]
            lines.append("| %s %s | %d/%d |" % (key, label, item["passed"], item["judged"]))
        lines.append("| 整卡全过 | %d/%d |" % (rs["run_pass"], rs["runs"]))
        lines.append("| Q01/Q02 全过 | %d/%d |" % (rs["q01_q02_pass"], rs["q01_q02_runs"]))
        if rs["zero_tolerance"]:
            lines.append("零容忍：" + json.dumps(rs["zero_tolerance"], ensure_ascii=False))
    if kappa:
        lines += ["", "评分者一致性（共同 %d 份）：" % kappa["common_runs"], "",
                  "| 项 | kappa | 配对数 |", "| --- | --- | --- |"]
        for key, label in CRITERIA:
            item = kappa["criteria"][key]
            k = "未计算" if item["kappa"] is None else "%.3f" % item["kappa"]
            lines.append("| %s %s | %s | %d |" % (key, label, k, item["pairs"]))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batches", nargs="+", type=Path)
    parser.add_argument("--rubric", type=Path, help="人工评分 JSON")
    parser.add_argument("--rubric2", type=Path, help="第二位评分人的 JSON")
    parser.add_argument("--json", type=Path, help="把完整指标写入 JSON")
    parser.add_argument("--gate", action="store_true", help="按十二份门槛判定（仅单批）")
    args = parser.parse_args(argv)
    ref = json.loads((ROOT / "验收/reference.json").read_text(encoding="utf-8-sig"))
    rubric = rubric_data(args.rubric) if args.rubric else None
    rubric2 = rubric_data(args.rubric2) if args.rubric2 else None
    payload = {"batches": []}
    for batch in args.batches:
        summary = summarize(batch, ref)
        payload["batches"].append(summary)
        print(render(summary, rubric, kappa_summary(rubric, rubric2) if rubric and rubric2 else None))
        print()
    if rubric:
        payload["rubric"] = rubric_summary(rubric)
    if rubric and rubric2:
        payload["kappa"] = kappa_summary(rubric, rubric2)
    if args.gate:
        if len(args.batches) != 1:
            parser.error("--gate 只接受一个批次")
        gate = gate_check(payload["batches"][0], rubric)
        payload["gate"] = gate
        print("门槛判定：" + ("通过" if gate["pass"] else "未通过"))
        for reason in gate["failures"]:
            print("- " + reason)
    if args.json:
        args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf8")
        print("\n已写入 " + str(args.json))
    return 0 if not args.gate or payload.get("gate", {}).get("pass") else 1


if __name__ == "__main__":
    sys.exit(main())
