"""Build the M1 local index from the Guangdong dispute-case HTML corpus.

Usage (run from the worktree root, point --project-root at the real project):

    python m1/build_index.py --project-root "D:/Ai-workspace/广东造价争议案例助手"

The source corpus is read-only.  Outputs go to ``runs/m1`` below the current
directory unless ``--out`` is given.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

try:  # script execution (python m1/build_index.py) or package execution
    from .common import (
        CHINESE,
        compact,
        parse_page,
        shingle_fingerprint,
        title_terms,
        tokenize,
    )
except ImportError:  # pragma: no cover - direct script path
    from common import (
        CHINESE,
        compact,
        parse_page,
        shingle_fingerprint,
        title_terms,
        tokenize,
    )

DEFAULT_SOURCE = Path("广东省造价应用数据原始资料") / "04_争议案例" / "正文HTML"

SCHEMA = """
PRAGMA journal_mode=OFF;
PRAGMA synchronous=OFF;
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE files(
    id INTEGER PRIMARY KEY,
    file TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    kind TEXT NOT NULL,
    ref_no TEXT NOT NULL,
    case_no TEXT NOT NULL,
    chinese_chars INTEGER NOT NULL,
    doc_len INTEGER NOT NULL
);
CREATE TABLE docs(
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL,
    file TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    section TEXT NOT NULL,
    kind TEXT NOT NULL,
    ref_no TEXT NOT NULL,
    case_no TEXT NOT NULL,
    chinese_chars INTEGER NOT NULL,
    doc_len INTEGER NOT NULL,
    fingerprint BLOB NOT NULL,
    aliases TEXT NOT NULL
);
CREATE TABLE terms(
    id INTEGER PRIMARY KEY,
    term TEXT NOT NULL UNIQUE,
    df INTEGER NOT NULL,
    file_df INTEGER NOT NULL
);
CREATE TABLE postings(term_id INTEGER NOT NULL, doc_id INTEGER NOT NULL, tf INTEGER NOT NULL);
CREATE TABLE file_postings(term_id INTEGER NOT NULL, file_id INTEGER NOT NULL, tf INTEGER NOT NULL);
"""
POSTINGS_INDEX = (
    "CREATE INDEX postings_term ON postings(term_id);"
    "CREATE INDEX file_postings_term ON file_postings(term_id);"
)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def resolve_root(value):
    if value:
        return Path(value).expanduser().resolve()
    env = os.environ.get("GD_CASE_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    return Path.cwd().resolve()


def resolve_source(root: Path, value):
    if value:
        return Path(value).expanduser().resolve()
    env = os.environ.get("GD_CASE_SOURCE")
    if env:
        return Path(env).expanduser().resolve()
    return (root / DEFAULT_SOURCE).resolve()


def scan(source: Path, limit=None):
    paths = sorted(
        path
        for path in source.rglob("*")
        if path.is_file() and path.suffix.lower() in (".html", ".htm")
    )
    if limit:
        paths = paths[: int(limit)]
    files = []
    for path in paths:
        record = parse_page(path)
        record["file"] = path.relative_to(source).as_posix()
        files.append(record)
    return files


def build_documents(files):
    """Deduplicate identical (url, section) sources and build section docs."""
    docs = []
    seen = {}
    for record in files:
        record["indexed"] = False
        for section in record.get("sections", []):
            section["indexed"] = False
        if record["status"] not in ("ok", "thin_body") or not record["url"]:
            continue
        for section in record.get("sections", []):
            heading = section["section"]
            text = section["text"]
            key = (record["url"], compact(heading))
            if key in seen:
                target = seen[key]
                alias = {
                    "file": record["file"],
                    "url": record["url"],
                    "section": heading,
                }
                if alias not in target["aliases"]:
                    target["aliases"].append(alias)
                section["duplicate_of"] = target["file"]
                continue
            doc_text = "\n".join(
                [title_terms(record["title"]), heading, text]
            ).strip()
            if not compact(doc_text):
                continue
            doc = {
                "file": record["file"],
                "url": record["url"],
                "title": record["title"],
                "section": heading,
                "kind": record["kind"],
                "ref_no": record["ref_no"],
                "case_no": record["case_no"],
                "chinese_chars": sum(len(run) for run in CHINESE.findall(text)),
                "text": doc_text,
                "body": text,
                "aliases": [],
            }
            section["indexed"] = True
            record["indexed"] = True
            seen[key] = doc
            docs.append(doc)
    return docs


def build_database(path: Path, files, docs, stats, root: Path, source: Path):
    usable_files = [record for record in files if record.get("indexed")]
    file_texts = []
    file_lengths = {}
    file_ids = {}
    for file_id, record in enumerate(usable_files, start=1):
        file_ids[record["file"]] = file_id
        text = "\n".join(
            [title_terms(record["title"]), "\n".join(record.get("lines", []))]
        ).strip()
        file_texts.append((file_id, record, text))
        file_lengths[file_id] = sum(tokenize(text).values())

    vocab = {}
    df = Counter()
    file_df = Counter()
    for doc in docs:
        counts = tokenize(doc["text"])
        doc["doc_len"] = sum(counts.values())
        for term in counts:
            df[term] += 1
            if term not in vocab:
                vocab[term] = len(vocab) + 1
    for _file_id, _record, text in file_texts:
        counts = tokenize(text)
        for term in counts:
            file_df[term] += 1
            if term not in vocab:
                vocab[term] = len(vocab) + 1

    doc_count = len(docs)
    file_count = len(file_texts)
    avgdl = (sum(doc["doc_len"] for doc in docs) / doc_count) if doc_count else 0.0
    file_avgdl = (
        sum(file_lengths.values()) / file_count if file_count else 0.0
    )

    tmp = path.with_name(path.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    conn = sqlite3.connect(str(tmp))
    try:
        conn.executescript(SCHEMA)
        conn.executemany(
            "INSERT INTO files(id,file,url,title,kind,ref_no,case_no,chinese_chars,doc_len)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            [
                (
                    file_id,
                    record["file"],
                    record["url"],
                    record["title"],
                    record["kind"],
                    record["ref_no"],
                    record["case_no"],
                    record["chinese_chars"],
                    file_lengths[file_id],
                )
                for file_id, record, text in file_texts
            ],
        )
        conn.executemany(
            "INSERT INTO docs(id,file_id,file,url,title,section,kind,ref_no,case_no,"
            "chinese_chars,doc_len,fingerprint,aliases) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    doc_id,
                    file_ids[doc["file"]],
                    doc["file"],
                    doc["url"],
                    doc["title"],
                    doc["section"],
                    doc["kind"],
                    doc["ref_no"],
                    doc["case_no"],
                    doc["chinese_chars"],
                    doc["doc_len"],
                    shingle_fingerprint(doc["body"]),
                    json.dumps(doc["aliases"], ensure_ascii=False),
                )
                for doc_id, doc in enumerate(docs, start=1)
            ],
        )
        conn.executemany(
            "INSERT INTO terms(id,term,df,file_df) VALUES(?,?,?,?)",
            [
                (term_id, term, df[term], file_df.get(term, 0))
                for term, term_id in vocab.items()
            ],
        )

        batch = []
        for doc_id, doc in enumerate(docs, start=1):
            for term, tf in tokenize(doc["text"]).items():
                batch.append((vocab[term], doc_id, tf))
            if len(batch) >= 20000:
                conn.executemany(
                    "INSERT INTO postings(term_id,doc_id,tf) VALUES(?,?,?)", batch
                )
                batch.clear()
        if batch:
            conn.executemany(
                "INSERT INTO postings(term_id,doc_id,tf) VALUES(?,?,?)", batch
            )

        batch = []
        for file_id, _record, text in file_texts:
            for term, tf in tokenize(text).items():
                batch.append((vocab[term], file_id, tf))
            if len(batch) >= 20000:
                conn.executemany(
                    "INSERT INTO file_postings(term_id,file_id,tf) VALUES(?,?,?)", batch
                )
                batch.clear()
        if batch:
            conn.executemany(
                "INSERT INTO file_postings(term_id,file_id,tf) VALUES(?,?,?)", batch
            )

        conn.executescript(POSTINGS_INDEX)

        meta = {
            "format": "gd-case-m1-index-v1",
            "built_at": utc_now(),
            "project_root": str(root),
            "source_dir": str(source),
            "documents": doc_count,
            "files": file_count,
            "avgdl": f"{avgdl:.6f}",
            "file_avgdl": f"{file_avgdl:.6f}",
            "k1": "1.2",
            "b": "0.75",
            "tokenizer": "chinese-adjacent-bigram+date-number",
            "scan": json.dumps(stats, ensure_ascii=False),
        }
        conn.executemany(
            "INSERT INTO meta(key,value) VALUES(?,?)",
            [(key, value) for key, value in meta.items()],
        )
        conn.commit()
    finally:
        conn.close()
    if path.exists():
        path.unlink()
    tmp.replace(path)
    return {"documents": doc_count, "files": file_count, "avgdl": avgdl}


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", "--root", dest="project_root", default=None)
    parser.add_argument("--source", default=None)
    parser.add_argument("--out", default="runs/m1")
    parser.add_argument("--limit", type=int, default=None, help="smoke-test only")
    args = parser.parse_args()

    root = resolve_root(args.project_root)
    source = resolve_source(root, args.source)
    if not source.is_dir():
        print(f"资料目录不存在：{source}", file=sys.stderr)
        return 1
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    files = scan(source, args.limit)
    if not files:
        print(f"资料目录没有 HTML：{source}", file=sys.stderr)
        return 1

    docs = build_documents(files)

    kinds = Counter(record["kind"] for record in files)
    statuses = Counter(record["status"] for record in files)
    stats = {
        "total_files": len(files),
        "kind_counts": dict(sorted(kinds.items())),
        "status_counts": dict(sorted(statuses.items())),
        "url_ok": sum(bool(record["url"]) for record in files),
        "url_missing": sum(not record["url"] for record in files),
        "indexed_files": sum(bool(record.get("indexed")) for record in files),
        "indexed_documents": len(docs),
        "duplicate_documents": sum(len(doc["aliases"]) for doc in docs),
        "total_chinese_chars": sum(record["chinese_chars"] for record in files),
        "total_body_chars": sum(record["body_chars"] for record in files),
        "limited": bool(args.limit),
    }

    db_path = out_dir / "index.sqlite"
    built = build_database(db_path, files, docs, stats, root, source)

    manifest = {
        "source_dir": str(source),
        "project_root": str(root),
        "generated_at": utc_now(),
        "counts": stats,
        "index": {
            "format": "gd-case-m1-index-v1",
            "documents": built["documents"],
            "files": built["files"],
            "avgdl": built["avgdl"],
            "k1": 1.2,
            "b": 0.75,
            "tokenizer": "chinese-adjacent-bigram+date-number",
        },
        "documents": [
            {
                "id": doc_id,
                "file": doc["file"],
                "url": doc["url"],
                "title": doc["title"],
                "section": doc["section"],
                "kind": doc["kind"],
                "ref_no": doc["ref_no"],
                "case_no": doc["case_no"],
                "doc_len": doc["doc_len"],
                "chinese_chars": doc["chinese_chars"],
                "aliases": doc["aliases"],
            }
            for doc_id, doc in enumerate(docs, start=1)
        ],
    }
    (out_dir / "index_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    source_manifest = {
        "source_dir": str(source),
        "project_root": str(root),
        "generated_at": utc_now(),
        "counts": stats,
        "files": [
            {
                "file": record["file"],
                "title": record["title"],
                "url": record["url"],
                "kind": record["kind"],
                "case_no": record["case_no"],
                "ref_no": record["ref_no"],
                "status": record["status"],
                "body_chars": record["body_chars"],
                "chinese_chars": record["chinese_chars"],
                "images": record["images"],
                "error": record["error"],
                "indexed": bool(record.get("indexed")),
                "sections": [
                    {
                        "section": section["section"],
                        "chinese_chars": sum(
                            len(run) for run in CHINESE.findall(section["text"])
                        ),
                        "indexed": bool(section.get("indexed")),
                        "duplicate_of": section.get("duplicate_of", ""),
                    }
                    for section in record.get("sections", [])
                ],
            }
            for record in files
        ],
    }
    (out_dir / "sources.json").write_text(
        json.dumps(source_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "scan_stats.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(
        json.dumps(
            {
                "source": str(source),
                "index": str(db_path),
                "files": built["files"],
                "documents": built["documents"],
                "avgdl": round(built["avgdl"], 2),
                "counts": stats,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
