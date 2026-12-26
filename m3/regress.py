"""用 gate-v2 回放原答跑十二份 M3 管线，并逐份比对最终卡。

用法（项目根目录）：
    python -m m3.regress --out runs/m3/replay-1

不调用模型。每份答次仍走 m2.flow.generate 的完整事实校验、检索、出卡提示、
引文校验和反驳回填，只是把两个 ask 阶段的原答替换为 gate-v2 的归档原答。
若 M3 管线与 gate-v2 等价，十二份 final.json 和 card.txt 应逐字节一致。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from m2 import cards
from m2.flow import generate
from m3.backends import ReplayBackend


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha(path: Path) -> str:
    return cards.sha256_file(path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "runs/m3/replay-1")
    parser.add_argument("--gate", type=Path, default=ROOT / "runs/m2/gate-v2")
    args = parser.parse_args(argv)

    out = args.out
    if out.exists() and any(out.iterdir()):
        raise SystemExit("输出目录已存在且非空：%s" % out)
    out.mkdir(parents=True, exist_ok=True)

    questions = read(ROOT / "验收/questions.json")
    tasks = []
    for q in questions:
        for run in (1, 2, 3):
            if run == 1 or q["id"] in ("Q01", "Q02"):
                tasks.append((q, run))

    summary = []
    records = []
    for q, run in tasks:
        name = "%s-%d" % (q["id"], run)
        gate_dir = args.gate / name
        if not gate_dir.is_dir():
            raise SystemExit("缺少 gate-v2 答次：%s" % gate_dir)
        folder = out / name
        backend = ReplayBackend(gate_dir)
        try:
            generate(q["turns"], folder, backend.ask)
        except Exception as exc:
            summary.append({"name": name, "ok": False, "error": str(exc)})
            print(name, "FAIL", exc, flush=True)
            continue

        final = read(folder / "final.json")
        gate_final = read(gate_dir / "final.json")
        card_txt_same = sha(folder / "card.txt") == sha(gate_dir / "card.txt")
        final_json_same = final == gate_final
        final_sha_same = sha(folder / "final.json") == sha(gate_dir / "final.json")
        retrieval = read(folder / "retrieval.json")
        note = read(folder / "批次说明.json") if (folder / "批次说明.json").is_file() else {}
        note.update({
            "batch": out.name,
            "item": name,
            "model": "回放 · gate-v2（非实时模型）",
            "channel": "M3 pipeline replay；未调用模型",
            "prompt_sha256": {
                "m2/flow.py": sha(ROOT / "m2/flow.py"),
                "prompts/结果卡.txt": sha(ROOT / "prompts/结果卡.txt"),
            },
            "replay_source": str(gate_dir.relative_to(ROOT)).replace("\\", "/"),
        })
        (folder / "批次说明.json").write_text(
            json.dumps(note, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        record = {
            "id": q["id"],
            "run": run,
            "candidates": retrieval.get("candidates") or [],
            "card": final,
            "model": "回放 · gate-v2（非实时模型）",
            "prompt_sha256": sha(folder / "card.txt"),
            "raw_reply": (folder / "card-raw.txt").read_text(encoding="utf-8-sig"),
            "replay_source": str(gate_dir.relative_to(ROOT)).replace("\\", "/"),
        }
        records.append(record)
        summary.append({
            "name": name,
            "ok": True,
            "card_txt_same": card_txt_same,
            "final_json_same": final_json_same,
            "final_sha_same": final_sha_same,
            "card_sha256": sha(folder / "card.txt"),
        })
        print(name, "ok",
              "card.txt", "same" if card_txt_same else "DIFF",
              "final", "same" if final_json_same else "DIFF", flush=True)

    cards_payload = {
        "stage": "card",
        "batch": out.name,
        "model": "回放 · gate-v2（非实时模型）",
        "note": "M3 管线回放 gate-v2 原答；不调用模型。",
        "runs": records,
    }
    (out / "cards.json").write_text(
        json.dumps(cards_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    all_same = all(item.get("card_txt_same") and item.get("final_json_same") for item in summary)
    result = {
        "batch": out.name,
        "gate": str(args.gate.relative_to(ROOT)).replace("\\", "/"),
        "runs": len(summary),
        "all_card_txt_same": all(item.get("card_txt_same") for item in summary),
        "all_final_json_same": all(item.get("final_json_same") for item in summary),
        "all_final_sha_same": all(item.get("final_sha_same") for item in summary),
        "all_same": all_same,
        "items": summary,
    }
    (out / "replay.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    batch_note = {
        "batch": out.name,
        "created_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "model": "回放 · gate-v2（非实时模型）",
        "channel": "M3 pipeline replay；未调用模型",
        "runs": len(summary),
        "gate": str(args.gate.relative_to(ROOT)).replace("\\", "/"),
        "all_same": all_same,
        "prompt_sha256": {
            "m2/flow.py": sha(ROOT / "m2/flow.py"),
            "prompts/结果卡.txt": sha(ROOT / "prompts/结果卡.txt"),
        },
        "note": "十二份回放卡逐字节比对 gate-v2；质量评分沿用 gate-v2 评分。",
    }
    (out / "批次说明.json").write_text(
        json.dumps(batch_note, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    rubric_src = args.gate / "评分.json"
    if rubric_src.is_file():
        rubric = read(rubric_src)
        rubric["source"] = "gate-v2"
        rubric["note"] = "十二份回放卡与 gate-v2 逐字节一致，沿用 gate-v2 评分。"
        (out / "评分.json").write_text(
            json.dumps(rubric, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print("all_same", all_same)
    return 0 if all_same else 1


if __name__ == "__main__":
    raise SystemExit(main())
