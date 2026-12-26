"""Offline checks for the Guangdong case assistant's implementation handoffs."""
import argparse
import json
import re
import sys
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path


HERE = Path(__file__).resolve().parent
DEFAULT_SOURCE = HERE.parent / "广东省造价应用数据原始资料" / "04_争议案例" / "正文HTML"
NUMBERED = re.compile(r"^[一二三四五六七八九十百]+[、．.]")
MULTI_HEADING = re.compile(r"^[一二三四五六七八九十百]+[、．.]\s*关于")
BOUNDARY = re.compile(r"<hr\b[^>]*>", re.I)


def require(test, message):
    if not test:
        raise ValueError(message)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def compact(value):
    return "".join(value.split())


class Visible(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = True
        if tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False
        if tag in ("p", "div", "li", "tr", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")

    def handle_data(self, text):
        if not self.hidden:
            self.parts.append(text)


def visible(markup):
    parser = Visible()
    parser.feed(markup)
    parser.close()
    return "".join(parser.parts)


@lru_cache(maxsize=128)
def page(path):
    raw = path.read_text(encoding="utf-8-sig")
    parts = BOUNDARY.split(raw, maxsplit=1)
    head, body = parts[0], parts[-1]
    match = re.search(r"原文链接\s*[：:]\s*(https?://[^\s<>]+)", visible(head))
    require(match, f"{path.name} 找不到原文链接")
    return match[1], [line.strip() for line in visible(body).splitlines() if line.strip()]


def source_key(candidate):
    return candidate["url"], compact(candidate["section"])


def source_text(root, candidate):
    require(isinstance(candidate, dict), "候选须为对象")
    require(nonempty(candidate.get("file")) and nonempty(candidate.get("url")), "候选缺文件或原文链接")
    require(isinstance(candidate.get("section"), str), "候选缺 section")
    rel = Path(candidate["file"])
    path = (root / rel).resolve()
    require(not rel.is_absolute() and path.is_relative_to(root), "原文路径须位于资料目录内")
    require(path.suffix.lower() in (".htm", ".html"), "候选须来自 HTML")
    url, lines = page(path)
    require(url == candidate["url"], f"{rel} 的链接与 HTML 原文不符")
    section = compact(candidate["section"])
    if not section:
        require(sum(bool(MULTI_HEADING.match(line)) for line in lines) < 2, f"{rel} 有多个争点，须给出小标题")
        return compact("".join(lines))
    start = next((i for i, line in enumerate(lines) if compact(line) == section), None)
    require(start is not None, f"{rel} 找不到小标题 {candidate['section']}")
    end = next((i for i in range(start + 1, len(lines)) if NUMBERED.match(lines[i])), len(lines))
    return compact("".join(lines[start + 1:end]))


def fixture_set(root):
    questions = load_json(HERE / "questions.json")
    ref = load_json(HERE / "reference.json")
    checks = ref["checks"]
    require(len(questions) == len(checks) and {q["id"] for q in questions} == set(checks), "题目与评审对照不一致")
    require(all(isinstance(q["turns"], list) and q["turns"] and all(map(nonempty, q["turns"])) for q in questions), "题面不能为空")
    mapping = {}
    for label, sources in ref["issues"].items():
        for src in sources:
            require(compact(src["anchor"]) in source_text(root, src), f"{label} 的参考片段未在相应争点找到")
            key = source_key(src)
            require(key not in mapping, "同一出处及争点重复登记")
            mapping[key] = label
    require(all(c["target"] is None or c["target"] in ref["issues"] for c in checks.values()), "参考争点未登记")
    return ref, mapping


def check_citation(citation, bodies, location):
    require(isinstance(citation, dict), f"{location} 引文缺失")
    rank = citation.get("rank")
    require(type(rank) is int and 1 <= rank <= len(bodies), f"{location} 引用候选越界")
    quote = citation.get("quote")
    require(nonempty(quote) and compact(quote) in bodies[rank - 1], f"{location} 引文未在指定争点找到")
    return rank


def check_card(card, bodies):
    require(isinstance(card, dict), "缺结果卡")
    for key in ("issue", "argument", "question"):
        require(nonempty(card.get(key)), f"回归卡缺 {key}")
    if card.get("state") == "clarify":
        for key in ("primary", "analogy", "counter_source"):
            require(card.get(key) is None, f"澄清卡不能指定 {key}")
        require("primary" in card, "澄清卡 primary 应为 null")
        return None
    require(card.get("state") == "matched", "未知卡片状态")
    for key in ("logic", "difference", "condition", "counter", "meeting", "check"):
        require(nonempty(card.get(key)), f"结果卡缺 {key}")
    primary = check_citation(card.get("primary"), bodies, "primary")
    for key in ("analogy", "counter_source"):
        require(key in card, f"结果卡缺 {key}")
        if card[key] is not None:
            rank = check_citation(card[key], bodies, key)
            require(key != "analogy" or rank != primary, "有利类比与首选相同时应只显示首选")
    return primary


def audit(root, ref, mapping, report):
    stage = report["stage"]
    require(stage in ("retrieval", "card"), "未知 stage")
    checks = ref["checks"]
    expected = {(qid, 1) for qid in checks}
    if stage == "card":
        expected.update((qid, n) for qid in ref["repeat"] for n in (2, 3))
    require(isinstance(report["runs"], list), "runs 须为数组")
    seen, controls = set(), {}
    review, hits, total = [], 0, 0
    for row in report["runs"]:
        qid, run = row["id"], row["run"]
        require(type(run) is int and (qid, run) in expected and (qid, run) not in seen, f"意外或重复的运行 {qid}/{run}")
        require(not row.get("error"), f"{qid}/{run} 运行失败：{row.get('error')}")
        seen.add((qid, run))
        candidates = row["candidates"]
        require(isinstance(candidates, list) and len(candidates) <= 8, f"{qid} 候选格式或数量错误")
        bodies = [source_text(root, c) for c in candidates]
        keys = [source_key(c) for c in candidates]
        labels = [mapping.get(k, k) for k in keys]
        require(len(set(labels)) == len(labels), f"{qid} 同一争点重复占位")
        target = checks[qid]["target"]
        rank = labels.index(target) + 1 if target in labels else None
        if target and run == 1:
            total += 1
            hits += int(rank is not None)
            if rank is None:
                review.append(f"{qid} 候选未命中登记争点 {target}，请复核漏案或替代依据")
        detail = f"目标第{rank}位" if rank else ("待复核召回" if target else "信息不足题")
        if stage == "card":
            require(nonempty(row.get("model")) and nonempty(row.get("raw_reply")), f"{qid}/{run} 缺模型记录或真实原答")
            digest = row.get("prompt_sha256")
            require(isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest), f"{qid}/{run} 缺实际输入 SHA256")
            control = (keys, digest, row["model"])
            require(controls.setdefault(qid, control) == control, f"{qid} 复跑时输入、模型记录或候选顺序发生变化")
            chosen = check_card(row["card"], bodies)
            selected = labels[chosen - 1] if chosen else None
            require(target is not None or chosen is None, f"{qid} 信息不足仍指定首案")
            if selected != target:
                review.append(f"{qid}/{run} 首选待人工复核，登记目标为 {target}")
            detail += f"，首选位次 {chosen or '无'}"
        print(f"{qid}/{run}  {detail}")
    require(seen == expected, f"缺少运行 {sorted(expected - seen)}")
    print(f"登记争点进入前八 {hits}/{total}。业务论证与追问另做人工验收。")
    for item in review:
        print(item)
    return 2 if review else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    root = args.source.resolve()
    try:
        ref, mapping = fixture_set(root)
        print(f"验收包有效，{len(ref['checks'])} 道题，{len(mapping)} 处参考原文。")
        if args.report:
            return audit(root, ref, mapping, load_json(args.report))
        return 0
    except (KeyError, OSError, TypeError, ValueError, IndexError) as error:
        print(f"验收失败：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
