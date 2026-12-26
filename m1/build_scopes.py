"""Build the issue-scope tag cache used by ``m1/query.py --scopes``.

Usage (project root):
    python -B m1/build_scopes.py --index runs/m1/index.sqlite \
        --source "广东省造价应用数据原始资料/04_争议案例/正文HTML" \
        --out runs/m1/neg-fix-1/scopes.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

try:
    from .query import load_index
    from .scopes import TAG_RULES, build_cache
except ImportError:  # direct script
    from query import load_index
    from scopes import TAG_RULES, build_cache


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, default=Path("runs/m1/index.sqlite"))
    parser.add_argument("--source", type=Path, default=None)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    conn, meta, docs, _files = load_index(args.index)
    try:
        source = args.source or Path(meta["source_dir"])
        rows = build_cache(docs, source)
    finally:
        conn.close()
    payload = {
        "version": "scope-v1",
        "source_dir": str(source),
        "index": str(args.index),
        "rules": TAG_RULES,
        "documents": len(rows),
        "docs": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf8")
    print("已写入 %s（%d 条）" % (args.out, len(rows)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
