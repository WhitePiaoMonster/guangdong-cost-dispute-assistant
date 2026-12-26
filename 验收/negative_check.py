"""检索负样本检查：相似措辞是否把禁用出处带进前八。

用法：
    python -m 验收.negative_check
    python -m 验收.negative_check --json runs/m2/负样本基线.json
    python -m 验收.negative_check --spec 验收/负样本-v2.json --scopes runs/m1/neg-fix-1/scopes.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from m1.query import load_index, run_one
from m1.scopes import load_cache
from m2.flow import INDEX_REL, ROOT


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig") if path.is_file() else ""


def matches(item: dict, forbidden: dict) -> bool:
    if item.get("file") != forbidden.get("file"):
        return False
    section = (forbidden.get("section") or "").strip()
    return not section or (item.get("section") or "").strip() == section


def check_query(name: str, turns, candidates, title_by_file, forbidden, expected):
    polluted = []
    for rank, cand in enumerate(candidates, 1):
        items = [cand] + list(cand.get("aliases") or [])
        if any(matches(item, f) for item in items for f in forbidden):
            polluted.append(rank)
    expected_rank = None
    for rank, cand in enumerate(candidates, 1):
        items = [cand] + list(cand.get("aliases") or [])
        for item in items:
            title = title_by_file.get(item.get("file"), "")
            section = (item.get("section") or "").strip()
            want_section = (expected.get("section") or "").strip()
            if expected.get("title", "") in title and (not want_section or section == want_section):
                expected_rank = rank
                break
        if expected_rank:
            break
    top = []
    for cand in candidates[:3]:
        top.append({"title": title_by_file.get(cand.get("file"), ""),
                    "section": cand.get("section") or ""})
    return {"id": name, "polluted_ranks": polluted, "expected_rank": expected_rank,
            "top3": top}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--spec", type=Path, default=ROOT / "验收/负样本.json",
                        help="负样本集 JSON（默认 验收/负样本.json）")
    parser.add_argument("--index", type=Path, default=ROOT / INDEX_REL,
                        help="索引路径（换版检索时指向新索引）")
    parser.add_argument("--scopes", type=Path, default=None,
                        help="争点标签缓存 JSON（可选，启用检索层去污染重排）")
    args = parser.parse_args(argv)
    spec = json.loads(args.spec.read_text(encoding="utf-8-sig"))
    conn, meta, docs, files = load_index(args.index)
    scope_cache = load_cache(args.scopes) if args.scopes else None
    title_by_file = {d["file"]: d["title"] for d in docs.values()}
    results = []
    try:
        for query in spec["queries"]:
            found, _trace = run_one(conn, meta, docs, files,
                                    {"id": query["id"], "turns": query["turns"]},
                                    scope_cache)
            results.append(check_query(query["id"], query["turns"], found["candidates"],
                                       title_by_file, query["forbidden"], query["expected"]))
    finally:
        conn.close()
    print("| 编号 | 首位候选 | 期望位次 | 禁用出处位次 |")
    print("| --- | --- | --- | --- |")
    for item in results:
        top = item["top3"][0] if item["top3"] else {"title": "无", "section": ""}
        label = top["title"] + ("（" + top["section"] + "）" if top["section"] else "")
        polluted = "、".join(str(r) for r in item["polluted_ranks"]) or "无"
        print("| %s | %s | %s | %s |" % (item["id"], label,
              item["expected_rank"] or "未命中", polluted))
    polluted_queries = sum(1 for item in results if item["polluted_ranks"])
    expected_queries = sum(1 for item in results if item["expected_rank"])
    print("\n负样本 %d 条；禁用出处污染 %d 条；期望出处前八命中 %d 条。"
          % (len(results), polluted_queries, expected_queries))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({"version": spec.get("version"), "frozen": spec.get("frozen"),
                                         "spec": str(args.spec),
                                         "results": results,
                                         "polluted_queries": polluted_queries,
                                         "expected_hits": expected_queries},
                                        ensure_ascii=False, indent=2), encoding="utf8")
        print("已写入 " + str(args.json))
    return 1 if polluted_queries else 0


if __name__ == "__main__":
    sys.exit(main())
