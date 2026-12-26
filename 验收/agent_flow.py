"""代执行通道：本会话模型替代 DeepSeek 桥，按阶段落盘。

本机 DeepSeekCodexBridge 在项目外且沙箱不可达，经确认改用 Claude 桌面版
子代理逐次独立执行事实梳理与出卡。提示、检索、结构校验和引文核验沿用
m2.flow / m2.cards 的既有实现，只有 ask 环节改为由外部代理调用并把原答
写回 *-raw.txt。每个阶段单独运行，便于保留每一步的实际输入与原答。

用法（在项目根目录）：
    python -m 验收.agent_flow facts  --out runs/m2/新批次 --items Q01-1 Q02-2 ...
    # 外部执行 facts.txt -> 写回 facts-raw.txt
    python -m 验收.agent_flow cards  --out runs/m2/新批次 --items ...
    # 外部执行 card.txt -> 写回 card-raw.txt
    python -m 验收.agent_flow finish --out runs/m2/新批次 --items ...
    # 如提示引文需重选，再执行 quote-review.txt -> quote-review-raw.txt 后重跑 finish
"""
import argparse
import datetime as _dt
import hashlib
import json
import re
from pathlib import Path

from m1.query import load_index, run_one
from m2 import cards
from m2.flow import FACT, INDEX_REL, RULES, ROOT, load_retrieval_scopes, station_opinions

PREFIX = "请直接完成以下只读文本判断，仅返回所需 JSON，仅使用消息中的材料，无需访问工作目录。\n"
DEFAULT_MODEL = "Claude Sonnet 5（部署标签 deepseek-flash；代 DeepSeek Harness 执行）"


def read(path):
    return path.read_text(encoding="utf-8-sig") if path.is_file() else ""


def data(path):
    return json.loads(read(path) or "null")


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def item_map(questions, names):
    by_id = {q["id"]: q for q in questions}
    result = {}
    for name in names:
        qid, run = name.rsplit("-", 1)
        if qid not in by_id:
            raise SystemExit("未登记题号：" + qid)
        result[name] = (by_id[qid], int(run))
    return result


def ensure_meta(out, items):
    path = out / "批次说明.json"
    if path.is_file():
        return
    _scope_cache, scope_info = load_retrieval_scopes()
    save(path, {
        "batch": out.name,
        "created_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "items": items,
        "model": DEFAULT_MODEL,
        "channel": "Claude 桌面版子代理逐次独立调用；非 DeepSeekCodexBridge",
        "note": "模型更换按交接约定单独建批；提示、检索与校验沿用 m2.flow / m2.cards。",
        "prompt_sha256": {
            "m2/flow.py": sha(ROOT / "m2" / "flow.py"),
            "prompts/结果卡.txt": sha(ROOT / "prompts" / "结果卡.txt"),
        },
        "retrieval_scopes": scope_info,
    })


def stage_facts(out, items):
    for name in items:
        question, run = items[name]
        folder = out / name
        folder.mkdir(parents=True, exist_ok=True)
        turns = question["turns"]
        save(folder / "input.json", turns)
        original = cards.render_turns(turns)
        prompt = PREFIX + FACT + "\n用户原话\n" + original
        (folder / "facts.txt").write_text(prompt, encoding="utf8")
        print(name, "facts.txt", len(prompt), flush=True)


def stage_cards(out, items, max_chars):
    conn, meta, docs, files = load_index(ROOT / INDEX_REL)
    template = (ROOT / "prompts/结果卡.txt").read_text(encoding="utf-8-sig")
    try:
        scope_cache, _scope_info = load_retrieval_scopes()
        for name in items:
            question, run = items[name]
            folder = out / name
            facts, error = cards.extract_json_object(read(folder / "facts-raw.txt"))
            if error:
                save(folder / "error.json", "事实梳理原答无法解析：" + error)
                print(name, "facts error", error, flush=True)
                continue
            if facts.get("state") not in ("ready", "clarify") or not facts.get("evidence") or not any(
                    facts["evidence"] in turn for turn in question["turns"]):
                save(folder / "error.json", "事实梳理缺少有效状态或用户原文依据")
                print(name, "facts invalid", flush=True)
                continue
            found, trace = run_one(conn, meta, docs, files, {"id": name, "turns": question["turns"]},
                                   scope_cache)
            save(folder / "retrieval.json", found)
            source = cards.resolve_source_dir(ROOT, meta)
            blocks = "\n\n".join(cards.build_candidate_block(i, c, source, max_chars)
                                 for i, c in enumerate(found["candidates"], 1))
            prompt = PREFIX + RULES + "\n事实梳理是中间草稿。只要能识别具体争点，即使金额或责任未知，也要比较候选并先给条件意见。仅知被审减时输出 clarify，只问核减行的原文。每个文字字段控制在一到两句，三个引用位置择最短完整连续原句。\n事实梳理（以原话为准）\n" + json.dumps(
                facts, ensure_ascii=False) + "\n" + template.replace(
                "{{turns}}", cards.render_turns(question["turns"])).replace("{{candidates}}", blocks)
            (folder / "card.txt").write_text(prompt, encoding="utf8")
            print(name, "card.txt", len(prompt), "candidates", len(found["candidates"]), flush=True)
    finally:
        conn.close()


def quote_repair(card, visible, folder):
    choices = {}
    for key in ("primary", "analogy", "counter_source"):
        ref = card.get(key)
        if not isinstance(ref, dict) or type(ref.get("rank")) is not int:
            continue
        paragraphs = station_opinions(visible.get(ref["rank"], ""))
        if isinstance(ref.get("quote"), str) and ref["quote"] and any(ref["quote"] in p for p in paragraphs):
            continue
        sentences = [s for p in paragraphs for s in re.findall(r"[^。！？]+[。！？]?", p) if s.strip()]
        if sentences:
            choices[key] = sentences
    if not choices:
        return True
    review = data(folder / "quote-review-raw.txt")
    if not review:
        prompt = ("为原卡中引文失真的字段重选证据，各字段只从同一候选的省站原句列表选一个编号（从1起算）。"
                  "对照字段用途与卡中理由，找不到支持它的原句就选0。仅返回JSON，含state=selection及各字段的整数编号。\n"
                  + json.dumps({"卡": card, "原句": choices}, ensure_ascii=False))
        (folder / "quote-review.txt").write_text(PREFIX + prompt, encoding="utf8")
        return False
    if review.get("state") != "selection":
        return True
    for key, sentences in choices.items():
        n = review.get(key)
        if type(n) is int and 1 <= n <= len(sentences):
            card[key]["quote"] = sentences[n - 1]
    return True


def stage_finish(out, items):
    pending = 0
    for name in items:
        folder = out / name
        card, error = cards.extract_json_object(read(folder / "card-raw.txt"))
        if error:
            save(folder / "error.json", "出卡原答无法解析：" + error)
            print(name, "card error", error, flush=True)
            continue
        visible = cards.visible_from_prompt(read(folder / "card.txt"))
        if card.get("state") == "matched" and not quote_repair(card, visible, folder):
            pending += 1
            print(name, "需要引文复核，已写 quote-review.txt", flush=True)
            continue
        errors = cards.validate_card(card, len(visible), visible)
        if card.get("state") == "matched":
            audit = card.get("audit")
            if not isinstance(audit, dict) or not all(isinstance(audit.get(k), str) and audit[k].strip()
                    for k in ("issue_question", "primary_reason", "missing_premise")):
                errors.append("缺少争点、首案理由或待核事实")
            for key in ("primary", "analogy", "counter_source"):
                ref = card.get(key)
                if not isinstance(ref, dict):
                    continue
                body = visible.get(ref.get("rank"), "")
                if not any(ref.get("quote") and ref["quote"] in opinion for opinion in station_opinions(body)):
                    errors.append(key + " 未在对应省站意见段落逐字定位")
            if not errors:
                audit["counter_reason"] = (card.get("counter_source") or {}).get("quote", "")
        elif not (card.get("question") or "").strip():
            errors.append("待澄清卡缺少追问")
        save(folder / "validation.json", errors)
        if errors:
            save(folder / "error.json", "；".join(errors))
            print(name, "invalid", "；".join(errors), flush=True)
        else:
            save(folder / "final.json", card)
            print(name, "ok", card.get("state"), flush=True)
    return 2 if pending else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("facts", "cards", "finish"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--items", nargs="+", required=True)
    parser.add_argument("--max-chars", type=int, default=cards.DEFAULT_MAX_CHARS)
    args = parser.parse_args()
    questions = json.loads((ROOT / "验收/questions.json").read_text(encoding="utf-8-sig"))
    items = item_map(questions, args.items)
    args.out.mkdir(parents=True, exist_ok=True)
    ensure_meta(args.out, args.items)
    if args.stage == "facts":
        stage_facts(args.out, items)
        raise SystemExit(0)
    if args.stage == "cards":
        stage_cards(args.out, items, args.max_chars)
        raise SystemExit(0)
    raise SystemExit(stage_finish(args.out, items))
