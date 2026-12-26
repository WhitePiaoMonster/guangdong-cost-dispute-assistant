"""M3 实时十二份批次：Q01、Q02 各三次，Q03–Q08 各一次。

用法（项目根目录）：
    python -m m3.live_batch --out runs/m3/live-batch-1

不覆盖已有批次目录；每题独立留痕 facts/card/final/validation，便于逐题评分。
实时出卡会在冻结提示末尾追加 LIVE_CARD_SUFFIX，回放与 gate-v2 不受影响。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from m2 import cards
from m2.flow import generate
from m3.backends import DeepSeekBackend, LIVE_CARD_SUFFIX


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def now_iso() -> str:
    return _dt.datetime.now().astimezone().replace(microsecond=0).isoformat()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "runs/m3/live-batch-1")
    parser.add_argument("--only", default="", help="只跑指定题号，逗号分隔，如 Q01,Q02")
    args = parser.parse_args(argv)

    questions = read(ROOT / "验收/questions.json")
    by_id = {q["id"]: q for q in questions}
    plan = [
        ("Q01-1", "Q01"), ("Q01-2", "Q01"), ("Q01-3", "Q01"),
        ("Q02-1", "Q02"), ("Q02-2", "Q02"), ("Q02-3", "Q02"),
        ("Q03-1", "Q03"), ("Q04-1", "Q04"), ("Q05-1", "Q05"),
        ("Q06-1", "Q06"), ("Q07-1", "Q07"), ("Q08-1", "Q08"),
    ]
    only = {item.strip() for item in args.only.split(",") if item.strip()}
    if only:
        plan = [pair for pair in plan if pair[1] in only or pair[0] in only]
    out = args.out if args.out.is_absolute() else ROOT / args.out
    if out.exists():
        raise SystemExit("批次目录已存在：%s（换一个 --out）" % out)
    out.mkdir(parents=True, exist_ok=False)

    backend = DeepSeekBackend()
    started_at = now_iso()
    items = []
    for run_id, qid in plan:
        question = by_id[qid]
        folder = out / run_id
        started = time.time()
        error = None
        try:
            generate(question["turns"], folder, backend.ask)
        except Exception as exc:  # 单题失败不阻塞其余题
            error = str(exc)
        elapsed_ms = int((time.time() - started) * 1000)
        final = read(folder / "final.json") if (folder / "final.json").is_file() else None
        validation = read(folder / "validation.json") if (folder / "validation.json").is_file() else []
        note_path = folder / "批次说明.json"
        note = read(note_path) if note_path.is_file() else {}
        note.update({
            "batch": out.name,
            "item": run_id,
            "question_id": qid,
            "model": backend.model_label,
            "channel": backend.channel,
            "elapsed_ms": elapsed_ms,
            "ok": error is None and final is not None,
            "prompt_sha256": {
                "m2/flow.py": cards.sha256_file(ROOT / "m2/flow.py"),
                "prompts/结果卡.txt": cards.sha256_file(ROOT / "prompts/结果卡.txt"),
                "m3/backends.py": cards.sha256_file(ROOT / "m3/backends.py"),
                "live_card_suffix": hashlib.sha256(LIVE_CARD_SUFFIX.encode("utf-8")).hexdigest(),
            },
        })
        note_path.write_text(json.dumps(note, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result = {
            "item": run_id,
            "question_id": qid,
            "ok": error is None and final is not None,
            "error": error,
            "elapsed_ms": elapsed_ms,
            "state": (final or {}).get("state"),
            "primary_rank": ((final or {}).get("primary") or {}).get("rank"),
            "question": (final or {}).get("question"),
            "validation": validation,
            "run_dir": str(folder.relative_to(ROOT)).replace("\\", "/"),
        }
        items.append(result)
        print("%-7s %-6s %s %sms" % (
            run_id, "OK" if result["ok"] else "FAIL", result["state"] or "-", elapsed_ms
        ), flush=True)
        if error:
            print("        %s" % error[:300], flush=True)

    payload = {
        "batch": out.name,
        "model": backend.model_label,
        "channel": backend.channel,
        "started_at": started_at,
        "finished_at": now_iso(),
        "items": items,
        "summary": {
            "planned": len(plan),
            "ok": sum(1 for item in items if item["ok"]),
            "failed": sum(1 for item in items if not item["ok"]),
        },
    }
    (out / "cards.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    meta = {
        "batch": out.name,
        "model": backend.model_label,
        "channel": backend.channel,
        "runs": len(items),
        "started_at": started_at,
        "finished_at": payload["finished_at"],
        "prompt_sha256": {
            "m2/flow.py": cards.sha256_file(ROOT / "m2/flow.py"),
            "prompts/结果卡.txt": cards.sha256_file(ROOT / "prompts/结果卡.txt"),
            "m3/backends.py": cards.sha256_file(ROOT / "m3/backends.py"),
            "live_card_suffix": hashlib.sha256(LIVE_CARD_SUFFIX.encode("utf-8")).hexdigest(),
        },
    }
    (out / "批次说明.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("已写入 %s（%d/%d）" % (out.relative_to(ROOT), payload["summary"]["ok"], len(plan)))
    return 0 if payload["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
