"""Query the M1 index with user turns and emit ``runs/m1/retrieval.json``.

The runner never opens ``验收/reference.json``.  Only the question ids and the
user turns from ``验收/questions.json`` are read.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

try:  # script execution (python m1/query.py) or package execution
    from .common import (
        compact,
        containment,
        iter_tokens,
        jaccard,
        shingles,
        title_terms,
        unpack_fingerprint,
    )
    from .scopes import load_cache as load_scope_cache
    from .scopes import query_tags as scope_query_tags
    from .scopes import rerank as scope_rerank
except ImportError:  # pragma: no cover - direct script path
    from common import (
        compact,
        containment,
        iter_tokens,
        jaccard,
        shingles,
        title_terms,
        unpack_fingerprint,
    )
    from scopes import load_cache as load_scope_cache
    from scopes import query_tags as scope_query_tags
    from scopes import rerank as scope_rerank

METHOD = (
    "中文相邻双字 BM25（标题+争点小标题+正文，k1=1.2, b=0.75），"
    "日期/数字作为独立词项保留；编号案例整篇为一个单元，非编号复函/咨询意见按中文序号小标题切争点；"
    "同 (url, section) 去重，同文号且正文 Jaccard>=0.80、较小集合重合度>=0.50 "
    "或标题与复函小标题重合时合并为来源别名。"
)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_index(path: Path):
    if not path.is_file():
        raise SystemExit(f"索引不存在：{path}（先运行 m1/build_index.py）")
    conn = sqlite3.connect(str(path))
    meta = dict(conn.execute("SELECT key,value FROM meta"))
    docs = {}
    for row in conn.execute(
        "SELECT id,file_id,file,url,title,section,kind,ref_no,case_no,"
        "chinese_chars,doc_len,fingerprint,aliases FROM docs"
    ):
        docs[row[0]] = {
            "id": row[0],
            "file_id": row[1],
            "file": row[2],
            "url": row[3],
            "title": row[4],
            "section": row[5],
            "kind": row[6],
            "ref_no": row[7],
            "case_no": row[8],
            "chinese_chars": row[9],
            "doc_len": row[10],
            "fingerprint": row[11],
            "aliases": json.loads(row[12] or "[]"),
        }
    files = {
        row[0]: {"file": row[1], "doc_len": row[2], "title": row[3], "url": row[4]}
        for row in conn.execute("SELECT id,file,doc_len,title,url FROM files")
    }
    return conn, meta, docs, files


def term_rows(conn, tokens):
    ordered = sorted(tokens)
    if not ordered:
        return {}
    result = {}
    for start in range(0, len(ordered), 400):
        chunk = ordered[start:start + 400]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT id,term,df,file_df FROM terms WHERE term IN ({placeholders})",
            chunk,
        )
        result.update(
            {row[1]: {"id": row[0], "df": row[2], "file_df": row[3]} for row in rows}
        )
    return result


def iter_postings(conn, table, id_column, term_ids):
    for start in range(0, len(term_ids), 400):
        chunk = term_ids[start:start + 400]
        placeholders = ",".join("?" for _ in chunk)
        yield from conn.execute(
            f"SELECT term_id,{id_column},tf FROM {table}"
            f" WHERE term_id IN ({placeholders})",
            chunk,
        )


def score_documents(conn, tokens, docs, meta):
    n_docs = float(meta["documents"])
    avgdl = float(meta["avgdl"]) or 1.0
    k1, b = 1.2, 0.75
    info = term_rows(conn, tokens)
    if not info:
        return {}, info
    tids = [item["id"] for item in info.values()]
    scores = {}
    idf = {
        item["id"]: math.log1p(
            (n_docs - item["df"] + 0.5) / (item["df"] + 0.5)
        )
        for item in info.values()
    }
    for term_id, doc_id, tf in iter_postings(conn, "postings", "doc_id", tids):
        doc = docs.get(doc_id)
        if not doc:
            continue
        length = doc["doc_len"] or 1
        denom = tf + k1 * (1.0 - b + b * length / avgdl)
        scores[doc_id] = scores.get(doc_id, 0.0) + idf[term_id] * (
            tf * (k1 + 1.0) / denom
        )
    return scores, info


def score_files(conn, tokens, files, meta):
    n_files = float(meta["files"])
    avgdl = float(meta["file_avgdl"]) or 1.0
    k1, b = 1.2, 0.75
    info = term_rows(conn, tokens)
    if not info:
        return {}
    tids = [item["id"] for item in info.values()]
    idf = {
        item["id"]: math.log1p(
            (n_files - item["file_df"] + 0.5) / (item["file_df"] + 0.5)
        )
        for item in info.values()
    }
    scores = {}
    for term_id, file_id, tf in iter_postings(
        conn, "file_postings", "file_id", tids
    ):
        item = files.get(file_id)
        if not item:
            continue
        length = item["doc_len"] or 1
        denom = tf + k1 * (1.0 - b + b * length / avgdl)
        scores[file_id] = scores.get(file_id, 0.0) + idf[term_id] * (
            tf * (k1 + 1.0) / denom
        )
    return scores


def ranked_documents(scores, docs, limit=30):
    ordered = sorted(
        scores.items(),
        key=lambda item: (
            -item[1],
            docs[item[0]]["file"],
            docs[item[0]]["section"],
            item[0],
        ),
    )
    result = []
    for rank, (doc_id, score) in enumerate(ordered[:limit], start=1):
        doc = docs[doc_id]
        result.append(
            {
                "rank": rank,
                "doc_id": doc_id,
                "score": round(score, 6),
                "file": doc["file"],
                "url": doc["url"],
                "title": doc["title"],
                "section": doc["section"],
                "kind": doc["kind"],
                "ref_no": doc["ref_no"],
            }
        )
    return result


def deduplicate(pre, docs, limit=8, threshold=0.80):
    """Collapse identical sources and verifiable same-document aliases.

    A numbered sharing article often rewrites one issue of a reply letter and
    cites that letter's document number.  When the document number matches and
    the issue text overlaps, only one candidate slot is used; the precise reply
    section is preferred over the whole numbered article, and the other source
    is kept in ``aliases``.
    """
    kept = []
    seen_keys = set()
    shingle_cache = {}
    merge_log = []

    def shingle_for(doc_id):
        if doc_id not in shingle_cache:
            shingle_cache[doc_id] = unpack_fingerprint(
                docs[doc_id]["fingerprint"]
            )
        return shingle_cache[doc_id]

    def alias_of(doc):
        return {"file": doc["file"], "url": doc["url"], "section": doc["section"]}

    def heading_overlap(left, right):
        """Compare a numbered article's title with the other source's heading."""
        if left["section"] and not right["section"]:
            return jaccard(shingles(title_terms(right["title"])), shingles(left["section"]))
        if right["section"] and not left["section"]:
            return jaccard(shingles(title_terms(left["title"])), shingles(right["section"]))
        return 0.0

    def as_candidate(doc, score):
        return {
            "id": doc["id"],
            "file": doc["file"],
            "url": doc["url"],
            "title": doc["title"],
            "section": doc["section"],
            "ref_no": doc["ref_no"],
            "kind": doc["kind"],
            "score": score,
            "aliases": list(doc.get("aliases", [])),
        }

    for entry in pre:
        doc = docs[entry["doc_id"]]
        key = (doc["url"], compact(doc["section"]))
        if key in seen_keys:
            continue
        match_index = None
        if doc["ref_no"]:
            for index, existing in enumerate(kept):
                if existing["ref_no"] != doc["ref_no"]:
                    continue
                left = shingle_for(existing["id"])
                right = shingle_for(doc["id"])
                if (
                    jaccard(left, right) >= threshold
                    or containment(left, right) >= 0.50
                    or heading_overlap(existing, doc) >= 0.45
                ):
                    match_index = index
                    break
        if match_index is not None:
            existing = kept[match_index]
            precise = bool(doc["section"])
            existing_precise = bool(existing["section"])
            if precise and not existing_precise:
                aliases = list(existing["aliases"])
                alias = alias_of(existing)
                if alias not in aliases:
                    aliases.append(alias)
                for item in doc.get("aliases", []):
                    if item not in aliases:
                        aliases.append(item)
                kept[match_index] = as_candidate(doc, entry["score"])
                kept[match_index]["aliases"] = aliases
                seen_keys.add(key)
                merge_log.append(
                    {
                        "kept": doc["file"],
                        "merged": existing["file"],
                        "ref_no": doc["ref_no"],
                        "reason": "同文号且争点内容重合；保留复函小标题来源",
                    }
                )
            else:
                alias = alias_of(doc)
                if alias not in existing["aliases"]:
                    existing["aliases"].append(alias)
                merge_log.append(
                    {
                        "kept": existing["file"],
                        "merged": doc["file"],
                        "ref_no": doc["ref_no"],
                        "reason": "同文号且争点内容重合",
                    }
                )
            continue
        seen_keys.add(key)
        kept.append(as_candidate(doc, entry["score"]))
        if len(kept) >= limit:
            break
    return kept, merge_log


def run_one(conn, meta, docs, files, question, scope_cache=None, limit=8):
    turns = question.get("turns") or []
    if not isinstance(turns, list) or not all(
        isinstance(turn, str) and turn.strip() for turn in turns
    ):
        raise ValueError(f"{question.get('id')} 的 turns 格式错误")
    query_text = "\n".join(turns)
    tokens = sorted(set(iter_tokens(query_text)))

    doc_scores, _info = score_documents(conn, tokens, docs, meta)
    pre = ranked_documents(doc_scores, docs, limit=60)
    qtags = sorted(scope_query_tags(query_text)) if scope_cache else []
    drops = []
    if scope_cache:
        pre, drops = scope_rerank(pre, docs, set(qtags), scope_cache)
    kept, merge_log = deduplicate(pre, docs, limit=limit)

    file_scores = score_files(conn, tokens, files, meta)
    whole = sorted(
        file_scores.items(),
        key=lambda item: (-item[1], files[item[0]]["file"]),
    )[:limit]
    whole_doc = [
        {
            "rank": rank,
            "score": round(score, 6),
            "file": files[file_id]["file"],
            "title": files[file_id]["title"],
        }
        for rank, (file_id, score) in enumerate(whole, start=1)
    ]

    candidates = []
    for entry in kept:
        candidate = {
            "file": entry["file"],
            "url": entry["url"],
            "section": entry["section"],
        }
        if entry["aliases"]:
            candidate["aliases"] = entry["aliases"]
        candidates.append(candidate)

    post = [
        {
            "rank": rank,
            "score": entry["score"],
            "file": entry["file"],
            "url": entry["url"],
            "title": entry["title"],
            "section": entry["section"],
            "kind": entry["kind"],
            "ref_no": entry["ref_no"],
            "aliases": entry["aliases"],
        }
        for rank, entry in enumerate(kept, start=1)
    ]

    trace = {
        "id": question.get("id"),
        "turns": turns,
        "query_text": query_text,
        "top_terms": tokens,
        "query_scopes": qtags,
        "scope_drops": drops,
        "pre_dedup": pre,
        "post_dedup": post,
        "whole_doc": whole_doc,
        "merge_log": merge_log,
        "candidate_count": len(candidates),
    }
    return {"id": question.get("id"), "run": 1, "candidates": candidates}, trace


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", "--root", dest="project_root", default=None)
    parser.add_argument("--index", default="runs/m1/index.sqlite")
    parser.add_argument("--questions", default=None)
    parser.add_argument("--out", default="runs/m1/retrieval.json")
    parser.add_argument("--trace", default="runs/m1/trace.json")
    parser.add_argument("--scopes", default=None, help="争点标签缓存 JSON（可选，启用负样本去污染重排）")
    args = parser.parse_args()

    root = (
        Path(args.project_root).expanduser().resolve()
        if args.project_root
        else Path(os.environ.get("GD_CASE_ROOT") or Path.cwd()).expanduser().resolve()
    )
    questions_path = (
        Path(args.questions).expanduser().resolve()
        if args.questions
        else (root / "验收" / "questions.json").resolve()
    )
    questions = json.loads(questions_path.read_text(encoding="utf-8-sig"))
    if not isinstance(questions, list) or not questions:
        raise SystemExit(f"题库为空或格式错误：{questions_path}")

    conn, meta, docs, files = load_index(Path(args.index))
    scope_cache = load_scope_cache(Path(args.scopes)) if args.scopes else None
    try:
        runs, traces = [], []
        for question in questions:
            run, trace = run_one(conn, meta, docs, files, question, scope_cache)
            runs.append(run)
            traces.append(trace)
    finally:
        conn.close()

    report = {
        "stage": "retrieval",
        "generated_at": utc_now(),
        "method": METHOD,
        "source_dir": meta.get("source_dir", ""),
        "index_format": meta.get("format", ""),
        "runs": runs,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    trace_path = Path(args.trace)
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    trace_path.write_text(
        json.dumps(
            {
                "generated_at": utc_now(),
                "method": METHOD,
                "questions": str(questions_path),
                "index": str(Path(args.index).resolve()),
                "scope_cache": str(Path(args.scopes).resolve()) if args.scopes else "",
                "queries": traces,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"已写入 {out_path}（{len(runs)} 题）和 {trace_path}")
    for run in runs:
        print(run["id"], len(run["candidates"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
