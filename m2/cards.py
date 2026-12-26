#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""广东造价争议助手 M2 结果卡批处理（仅标准库）。

用法（在项目目录或工作树根目录执行）：
    python m2/cards.py prepare --root <项目目录> --out <运行目录>
    python m2/cards.py collect --root <项目目录> --out <运行目录>

prepare：
    - 读 验收/questions.json、runs/m1/retrieval.json、prompts/结果卡.txt；
    - 按候选小标题从正文 HTML 取正文（保留事实与省站观点，长文合理限长）；
    - 逐题写出 <out>/Q01.txt 等 UTF-8(LF) 提示文件，列出候选 rank 与原文 URL。

collect：
    - 读 <out>/Q01-1.txt 等原始模型回复，抽取 JSON 对象；
    - 校验 primary/analogy/counter_source 的 quote 是否在第 rank 位候选
      本次可见原文中连续出现；
    - 写出 <out>/cards.json（Q01、Q02 各三次，其余各一次），保留原始回复；
    - 任一次运行失败时对应记录保留 error 与 raw_reply，退出码为 1。

模型标识固定为 DeepSeek Harness（具体版本未提供）；prompt_sha256 按实际写入
（即实际提交）的提示 UTF-8 字节计算。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import html as _html
import json
import re
import sys
from pathlib import Path

MODEL = "DeepSeek Harness（具体版本未提供）"

# 验收要求：Q01、Q02 各三次独立运行，其余各一次，共 12 份。
RUNS_PER_ID = {"Q01": 3, "Q02": 3}
DEFAULT_RUNS = 1

QUESTION_REL = Path("验收") / "questions.json"
RETRIEVAL_REL = Path("runs") / "m1" / "retrieval.json"
PROMPT_REL = Path("prompts") / "结果卡.txt"
DEFAULT_HTML_SUBDIR = Path("广东省造价应用数据原始资料") / "04_争议案例" / "正文HTML"

DEFAULT_MAX_CHARS = 1600
CLIP_MARK = "\n……（此处省略部分原文）……\n"
VISIBLE_MARK = "正文（本次可见，节选）：\n"
ALIAS_MARK = "\n同源别名："

BLOCK_RE = re.compile(r"\[候选 (\d+)\]\n(.*?)\n\[/候选 \1\]", re.S)
FENCE_RE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.S)
# 争点小标题的边界：仅认“一、”“二、”这类顶层标题，避免把“（一）”子项截断。
HEADING_RE = re.compile(r"^(?:[一二三四五六七八九十百]+、|附[件录])")
META_PREFIXES = ("栏目：", "发布日期：", "发布时间：", "原文链接：", "来源：")
WS_RE = re.compile(r"\s+")


# ---------------------------------------------------------------------------
# 基础读写
# ---------------------------------------------------------------------------

def read_text(path: Path, encoding: str = "utf-8") -> str:
    with open(path, "r", encoding=encoding, errors="replace", newline="") as fh:
        return fh.read()


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def load_json(path: Path):
    with open(path, "r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def dump_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fail(message: str) -> "NoReturn":  # type: ignore[name-defined]
    raise SystemExit("错误：" + message)


# ---------------------------------------------------------------------------
# HTML 取正文
# ---------------------------------------------------------------------------

def html_to_lines(raw: str, title: str) -> list:
    """把正文 HTML 转成按段落切分的可见文本行。"""
    body = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "\n", raw)
    body = re.sub(r"(?i)<br\s*/?>", "\n", body)
    body = re.sub(
        r"(?i)</(?:p|div|h[1-6]|li|tr|section|article|table|blockquote)\s*>",
        "\n",
        body,
    )
    body = re.sub(r"(?s)<[^>]+>", "", body)
    body = _html.unescape(body)
    body = body.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")

    lines = []
    title_skipped = False
    for line in body.split("\n"):
        line = re.sub(r"[ \t\f\v]+", " ", line).strip()
        if not line:
            continue
        if any(line.startswith(prefix) for prefix in META_PREFIXES):
            continue
        if not title_skipped and line == title:
            title_skipped = True
            continue
        lines.append(line)
    return lines


def html_title(raw: str, filename: str) -> str:
    match = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
    if match:
        title = _html.unescape(re.sub(r"<[^>]+>", "", match.group(1)))
        title = re.sub(r"\s+", " ", title).strip()
        if title:
            return title
    return title_from_filename(filename)


def title_from_filename(filename: str) -> str:
    stem = Path(filename).stem
    stem = re.sub(r"_[0-9a-fA-F]{6,}$", "", stem)
    stem = re.sub(r"^\d{4}-\d{2}-\d{2}[_\- ]*", "", stem)
    return stem.strip() or Path(filename).stem


def clip_text(text: str, limit: int) -> str:
    """长文限长：保留开头事实与省站意见段落，中间用省略标记衔接。"""
    text = text.strip()
    if limit <= 0 or len(text) <= limit:
        return text

    paras = [p.strip() for p in text.split("\n") if p.strip()]
    if len(paras) <= 1:
        return text[:limit].rstrip() + "……"

    head_budget = max(200, int(limit * 0.45))
    head = []
    used = 0
    for para in paras:
        room = head_budget - used
        if room <= 0:
            break
        if len(para) <= room:
            head.append(para)
            used += len(para) + 1
        else:
            if not head:
                head.append(para[:room].rstrip())
                used = room
            break

    key_start = None
    for index in range(len(head), len(paras)):
        para = paras[index]
        if any(key in para for key in ("我站", "经研究", "答复如下")):
            key_start = index
            break
    if key_start is None:
        key_start = max(len(head), len(paras) - 2)
    key_start = min(key_start, len(paras) - 1)

    tail_budget = limit - used - len(CLIP_MARK)
    if tail_budget < 200:
        tail_budget = max(200, limit // 3)
        head_text = "\n".join(head)
        head_room = max(120, limit - tail_budget - len(CLIP_MARK))
        head = [head_text[:head_room].rstrip()]

    tail = []
    remain = max(60, tail_budget)
    for para in paras[key_start:]:
        if len(para) <= remain:
            tail.append(para)
            remain -= len(para) + 1
        else:
            if remain >= 60:
                tail.append(para[:remain].rstrip())
            break
        if remain <= 0:
            break
    if not tail:
        tail = [paras[-1][:max(60, tail_budget)]]

    result = "\n".join(head) + CLIP_MARK + "\n".join(tail)
    if len(result) > limit + 120:
        result = result[: limit + 120].rstrip() + "……"
    return result


def section_text(raw: str, title: str, section: str, max_chars: int) -> str:
    """按候选原小标题取正文；section 为空时取整篇。"""
    lines = html_to_lines(raw, title)
    if not lines:
        raise ValueError("正文为空")

    if section:
        target = re.sub(r"\s+", "", section)
        start = None
        for index, line in enumerate(lines):
            if re.sub(r"\s+", "", line).startswith(target):
                start = index
                break
        if start is None:
            raise ValueError("正文中未找到小标题：%s" % section)

        first = lines[start]
        body = []
        pos = first.find(section)
        if pos >= 0:
            remainder = first[pos + len(section):].strip(" ：:，,")
            if remainder:
                body.append(remainder)
        for line in lines[start + 1:]:
            if HEADING_RE.match(line):
                break
            body.append(line)
        text = "\n".join(body)
    else:
        text = "\n".join(lines)

    if not text.strip():
        raise ValueError("小标题下正文为空：%s" % (section or "（整篇）"))
    return clip_text(text, max_chars)


def resolve_source_dir(root: Path, retrieval: dict) -> Path:
    candidates = []
    source_dir = retrieval.get("source_dir")
    if source_dir:
        path = Path(str(source_dir))
        if path.is_absolute():
            candidates.append(path)
        else:
            candidates.append(root / path)
    candidates.append(root / DEFAULT_HTML_SUBDIR)

    for path in candidates:
        try:
            if path.is_dir():
                return path
        except OSError:
            # 索引里记录的绝对路径可能来自另一台电脑或已失效的挂载点；
            # 无权限/不可访问时继续尝试项目内目录，不让服务启动失败。
            continue
    tried = "\n".join("  " + str(p) for p in candidates)
    fail("找不到候选正文目录，已尝试：\n" + tried)


# ---------------------------------------------------------------------------
# prepare
# ---------------------------------------------------------------------------

def render_turns(turns: list) -> str:
    lines = []
    for index, turn in enumerate(turns, 1):
        lines.append("第%d轮：%s" % (index, str(turn).strip()))
    return "\n".join(lines)


def build_candidate_block(rank: int, cand: dict, source_dir: Path, max_chars: int) -> str:
    filename = str(cand.get("file") or "")
    if not filename:
        fail("候选 %d 缺少 file 字段" % rank)
    path = source_dir / filename
    if not path.is_file():
        fail("候选 %d 正文不存在：%s" % (rank, path))

    raw = read_text(path, encoding="utf-8-sig")
    title = html_title(raw, filename)
    section = str(cand.get("section") or "").strip()
    try:
        text = section_text(raw, title, section, max_chars)
    except ValueError as exc:
        fail("候选 %d（%s）：%s" % (rank, filename, exc))

    parts = [
        "[候选 %d]" % rank,
        "标题：%s" % title,
        "小标题：%s" % (section or "（单一争点，无小标题）"),
        "原文URL：%s" % str(cand.get("url") or ""),
        VISIBLE_MARK.rstrip("\n"),
        text,
    ]
    aliases = cand.get("aliases") or []
    alias_bits = []
    for alias in aliases:
        if not isinstance(alias, dict):
            continue
        alias_file = str(alias.get("file") or "")
        if not alias_file:
            continue
        alias_section = str(alias.get("section") or "").strip()
        alias_bits.append(alias_file + ("（%s）" % alias_section if alias_section else ""))
    if alias_bits:
        parts.append("同源别名：" + "；".join(alias_bits))
    parts.append("[/候选 %d]" % rank)
    return "\n".join(parts)


def cmd_prepare(args) -> int:
    root = Path(args.root)
    out = Path(args.out)

    questions = load_json(root / QUESTION_REL)
    retrieval = load_json(root / RETRIEVAL_REL)
    template = read_text(root / PROMPT_REL)
    if "{{turns}}" not in template or "{{candidates}}" not in template:
        fail("提示模板缺少 {{turns}} 或 {{candidates}} 占位符")
    if not isinstance(questions, list) or not questions:
        fail("验收/questions.json 不是非空数组")

    by_id = {}
    for run in retrieval.get("runs", []):
        if isinstance(run, dict) and run.get("id"):
            by_id[str(run["id"])] = run
    source_dir = resolve_source_dir(root, retrieval)

    out.mkdir(parents=True, exist_ok=True)
    print("prepare: root=%s" % root)
    print("prepare: source_dir=%s" % source_dir)
    for question in questions:
        qid = str(question.get("id") or "")
        if not qid:
            fail("questions.json 中有题目缺少 id")
        turns = question.get("turns") or []
        candidates = (by_id.get(qid) or {}).get("candidates") or []
        if not candidates:
            fail("%s 没有可用的 M1 候选" % qid)

        blocks = [
            build_candidate_block(rank, cand, source_dir, args.max_chars)
            for rank, cand in enumerate(candidates, 1)
        ]
        prompt = template.replace("{{turns}}", render_turns(turns))
        prompt = prompt.replace("{{candidates}}", "\n\n".join(blocks))
        prompt = prompt.replace("\r\n", "\n").replace("\r", "\n")
        if not prompt.endswith("\n"):
            prompt += "\n"

        prompt_path = out / ("%s.txt" % qid)
        write_text(prompt_path, prompt)
        print(
            "  %s: %d candidates, %d chars, sha256=%s"
            % (qid, len(candidates), len(prompt), sha256_text(prompt))
        )

    print("prepare: 已写出 %d 份提示到 %s" % (len(questions), out))
    return 0


# ---------------------------------------------------------------------------
# collect
# ---------------------------------------------------------------------------

def normalize_ws(text: str) -> str:
    return WS_RE.sub("", text)


def visible_from_prompt(prompt: str) -> dict:
    """从提示文件还原每位候选实际可见的正文。"""
    visible = {}
    prompt = prompt.replace("\r\n", "\n").replace("\r", "\n")
    for match in BLOCK_RE.finditer(prompt):
        rank = int(match.group(1))
        block = match.group(2)
        index = block.find(VISIBLE_MARK)
        if index < 0:
            continue
        text = block[index + len(VISIBLE_MARK):]
        alias_index = text.rfind(ALIAS_MARK)
        if alias_index >= 0:
            text = text[:alias_index]
        visible[rank] = text
    return visible


def _balanced_object(text: str, start: int):
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    return None


def extract_json_object(text: str):
    """从原始回复中提取首个可解析且含 state 的 JSON 对象。"""
    if not text:
        return None, "原始回复为空"
    source = text.lstrip("\ufeff").strip()

    attempts = [match.group(1).strip() for match in FENCE_RE.finditer(source)]
    attempts.append(source)
    for attempt in attempts:
        try:
            obj = json.loads(attempt)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict) and "state" in obj:
            return obj, None

    start = source.find("{")
    while start != -1:
        chunk = _balanced_object(source, start)
        if chunk:
            try:
                obj = json.loads(chunk)
            except (ValueError, TypeError):
                obj = None
            if isinstance(obj, dict) and "state" in obj:
                return obj, None
        start = source.find("{", start + 1)
    return None, "回复中未找到可解析且含 state 的 JSON 对象"


def check_ref(ref, label: str, cand_count: int, visible: dict, errors: list) -> None:
    if ref is None:
        return
    if not isinstance(ref, dict):
        errors.append("%s 必须是引文对象或 null" % label)
        return
    rank = ref.get("rank")
    quote = ref.get("quote")
    if isinstance(rank, bool) or not isinstance(rank, int) or not (1 <= rank <= cand_count):
        errors.append("%s.rank 不在候选位次 1..%d 内：%r" % (label, cand_count, rank))
        return
    if not isinstance(quote, str) or not quote.strip():
        errors.append("%s.quote 为空" % label)
        return
    text = visible.get(rank)
    if not text:
        errors.append("缺少第 %d 位候选的可见原文，无法校验 %s.quote" % (rank, label))
        return
    if normalize_ws(quote) not in normalize_ws(text):
        errors.append(
            "%s.quote 不是第 %d 位候选本次可见原文中的连续正文" % (label, rank)
        )


def validate_card(card, cand_count: int, visible: dict) -> list:
    errors = []
    if not isinstance(card, dict):
        return ["JSON 顶层不是对象"]

    state = card.get("state")
    if state not in ("matched", "clarify"):
        errors.append("state 必须为 matched 或 clarify")
    issue = card.get("issue")
    if not isinstance(issue, str) or not issue.strip():
        errors.append("issue 缺失或为空")

    if state == "matched":
        for key in ("logic", "difference", "condition", "argument", "counter", "meeting", "check"):
            value = card.get(key)
            if not isinstance(value, str) or not value.strip():
                errors.append("%s 缺失或为空" % key)
        question = card.get("question")
        if not isinstance(question, str):
            errors.append("question 缺失或不是字符串")
        for key in ("primary", "analogy", "counter_source"):
            if key not in card:
                errors.append("%s 缺失（无独立依据时填 null）" % key)
        if card.get("primary") is None:
            errors.append("matched 卡必须提供 primary")
        check_ref(card.get("primary"), "primary", cand_count, visible, errors)
        check_ref(card.get("analogy"), "analogy", cand_count, visible, errors)
        check_ref(card.get("counter_source"), "counter_source", cand_count, visible, errors)
    elif state == "clarify":
        for key in ("primary", "argument", "question"):
            if key not in card:
                errors.append("%s 缺失" % key)
        if card.get("primary") is not None:
            errors.append("clarify 的 primary 必须为 null")
        argument = card.get("argument")
        if not isinstance(argument, str) or not argument.strip():
            errors.append("argument 缺失或为空")
        question = card.get("question")
        if not isinstance(question, str):
            errors.append("question 缺失或不是字符串")

    return errors


def normalize_card(card: dict) -> dict:
    if card.get("state") == "matched":
        order = [
            "state", "issue", "primary", "logic", "difference", "condition",
            "argument", "analogy", "counter", "counter_source", "meeting",
            "check", "question",
        ]
    else:
        order = ["state", "issue", "primary", "argument", "question"]
    ordered = {key: card[key] for key in order if key in card}
    for key, value in card.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def cmd_collect(args) -> int:
    root = Path(args.root)
    out = Path(args.out)

    questions = load_json(root / QUESTION_REL)
    retrieval = load_json(root / RETRIEVAL_REL)
    if not isinstance(questions, list) or not questions:
        fail("验收/questions.json 不是非空数组")

    by_id = {}
    for run in retrieval.get("runs", []):
        if isinstance(run, dict) and run.get("id"):
            by_id[str(run["id"])] = run

    records = []
    failures = 0

    for question in questions:
        qid = str(question.get("id") or "")
        if not qid:
            fail("questions.json 中有题目缺少 id")
        runs = RUNS_PER_ID.get(qid, DEFAULT_RUNS)
        candidates = (by_id.get(qid) or {}).get("candidates") or []

        prompt_path = out / ("%s.txt" % qid)
        prompt = None
        prompt_sha = None
        visible = {}
        if prompt_path.is_file():
            prompt = read_text(prompt_path)
            prompt_sha = sha256_file(prompt_path)
            visible = visible_from_prompt(prompt)

        for run_index in range(1, runs + 1):
            raw_path = out / ("%s-%d.txt" % (qid, run_index))
            raw_reply = None
            if raw_path.is_file():
                raw_reply = read_text(raw_path)

            record = {"id": qid, "run": run_index, "candidates": candidates}

            error = None
            if not candidates:
                error = "没有可用的 M1 候选"
            elif prompt is None:
                error = "缺少提示文件 %s.txt（请先运行 prepare）" % qid
            elif raw_reply is None:
                error = "缺少原始回复文件 %s-%d.txt" % (qid, run_index)
            else:
                card, parse_error = extract_json_object(raw_reply)
                if parse_error:
                    error = parse_error
                else:
                    errors = validate_card(card, len(candidates), visible)
                    if errors:
                        error = "；".join(errors)
                    else:
                        record["card"] = normalize_card(card)

            if error is not None:
                record["error"] = error
                failures += 1
                print("[FAIL] %s-%d: %s" % (qid, run_index, error), file=sys.stderr)
            else:
                print("[OK]   %s-%d: card=%s" % (qid, run_index, record["card"].get("state")))

            record["model"] = MODEL
            record["prompt_sha256"] = prompt_sha
            record["raw_reply"] = raw_reply
            records.append(record)

    payload = {
        "stage": "card",
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "model": MODEL,
        "runs": records,
    }
    cards_path = out / "cards.json"
    dump_json(cards_path, payload)

    total = len(records)
    print(
        "collect: %d runs, %d ok, %d failed -> %s"
        % (total, total - failures, failures, cards_path)
    )
    return 1 if failures else 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    parser = argparse.ArgumentParser(description="广东造价争议助手 M2 结果卡批处理")
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser("prepare", help="生成每题提示文件")
    prepare.add_argument("--root", required=True, help="项目目录")
    prepare.add_argument("--out", required=True, help="运行目录")
    prepare.add_argument(
        "--max-chars",
        type=int,
        default=DEFAULT_MAX_CHARS,
        help="每份候选正文字符上限（默认 %d）" % DEFAULT_MAX_CHARS,
    )

    collect = subparsers.add_parser("collect", help="校验模型回复并汇总 cards.json")
    collect.add_argument("--root", required=True, help="项目目录")
    collect.add_argument("--out", required=True, help="运行目录")

    args = parser.parse_args(argv)
    if args.command == "prepare":
        return cmd_prepare(args)
    return cmd_collect(args)


if __name__ == "__main__":
    sys.exit(main())
