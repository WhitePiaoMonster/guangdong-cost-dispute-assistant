"""单题冒烟：用实时 DeepSeek 或 gate-v2 回放跑一份完整结果卡。

用法：
    python -m m3.smoke --item Q02 --out runs/m3/live-smoke-1
    python -m m3.smoke --item Q02 --replay --out runs/m3/replay-smoke-1

只用于通道和管线冒烟，不作为质量评分批次。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from m2 import cards
from m2.flow import generate
from m3.backends import DeepSeekBackend, ReplayBackend


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--item", default="Q02")
    parser.add_argument("--out", type=Path, default=ROOT / "runs/m3/live-smoke-1")
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args(argv)

    questions = read(ROOT / "验收/questions.json")
    by_id = {q["id"]: q for q in questions}
    if args.item not in by_id:
        raise SystemExit("未登记题号：%s" % args.item)
    question = by_id[args.item]
    out = args.out if args.out.is_absolute() else ROOT / args.out
    folder = out / (args.item + "-1")
    if folder.exists():
        raise SystemExit("答次目录已存在：%s（换一个 --out）" % folder)

    if args.replay:
        backend = ReplayBackend(ROOT / "runs/m2/gate-v2" / (args.item + "-1"))
    else:
        backend = DeepSeekBackend()
    started = time.time()
    error = None
    try:
        generate(question["turns"], folder, backend.ask)
    except Exception as exc:
        error = str(exc)
    elapsed = time.time() - started

    final = read(folder / "final.json") if (folder / "final.json").is_file() else None
    validation = read(folder / "validation.json") if (folder / "validation.json").is_file() else []
    note = read(folder / "批次说明.json") if (folder / "批次说明.json").is_file() else {}
    note.update({
        "batch": out.name,
        "item": args.item + "-1",
        "model": backend.model_label,
        "channel": backend.channel,
        "elapsed_ms": int(elapsed * 1000),
        "ok": error is None and final is not None,
        "prompt_sha256": {
            "m2/flow.py": cards.sha256_file(ROOT / "m2/flow.py"),
            "prompts/结果卡.txt": cards.sha256_file(ROOT / "prompts/结果卡.txt"),
        },
    })
    (folder / "批次说明.json").write_text(
        json.dumps(note, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    result = {
        "item": args.item + "-1",
        "backend": backend.channel,
        "model": backend.model_label,
        "elapsed_ms": int(elapsed * 1000),
        "ok": error is None and final is not None,
        "error": error,
        "validation": validation,
        "state": (final or {}).get("state"),
        "primary_rank": ((final or {}).get("primary") or {}).get("rank"),
        "question": (final or {}).get("question"),
        "run_dir": str(folder.relative_to(ROOT)).replace("\\", "/"),
    }
    (folder / "smoke.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    batch_path = out / "smoke.json"
    batch = read(batch_path) if batch_path.is_file() else {"items": []}
    items = [item for item in batch.get("items", []) if item.get("item") != result["item"]]
    items.append(result)
    batch["items"] = items
    batch["batch"] = out.name
    batch_path.write_text(
        json.dumps(batch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
