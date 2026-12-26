"""One-shot M1 runner: build index, retrieve eight questions, run check, report.

    python m1/run_m1.py --project-root "D:/Ai-workspace/广东造价争议案例助手"

This wrapper is optional; ``m1/build_index.py`` and ``m1/query.py`` are the two
required repeatable entries.  The wrapper only sequences them and keeps logs.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

try:  # script execution (python m1/run_m1.py) or package execution
    from . import report as report_module
except ImportError:  # pragma: no cover - direct script path
    import report as report_module


HERE = Path(__file__).resolve().parent


def decode(data: bytes) -> str:
    for encoding in ("utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def run_command(command, cwd=None):
    print("$", " ".join(str(part) for part in command))
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [str(part) for part in command],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        env=env,
    )
    output = decode(proc.stdout) + decode(proc.stderr)
    if output:
        print(output.rstrip())
    return proc.returncode, output


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", "--root", dest="project_root", default=None)
    parser.add_argument("--source", default=None)
    parser.add_argument("--out", default="runs/m1")
    parser.add_argument("--skip-check", action="store_true")
    args = parser.parse_args()

    root = (
        Path(args.project_root).expanduser().resolve()
        if args.project_root
        else Path(os.environ.get("GD_CASE_ROOT") or Path.cwd()).expanduser().resolve()
    )
    if args.source:
        source = Path(args.source).expanduser().resolve()
    elif os.environ.get("GD_CASE_SOURCE"):
        source = Path(os.environ["GD_CASE_SOURCE"]).expanduser().resolve()
    else:
        source = (
            root
            / "广东省造价应用数据原始资料"
            / "04_争议案例"
            / "正文HTML"
        ).resolve()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    build_cmd = [
        sys.executable,
        HERE / "build_index.py",
        "--project-root",
        root,
        "--out",
        out_dir,
    ]
    if args.source:
        build_cmd += ["--source", source]
    query_cmd = [
        sys.executable,
        HERE / "query.py",
        "--project-root",
        root,
        "--index",
        out_dir / "index.sqlite",
        "--questions",
        root / "验收" / "questions.json",
        "--out",
        out_dir / "retrieval.json",
        "--trace",
        out_dir / "trace.json",
    ]
    check_cmd = [
        sys.executable,
        root / "验收" / "check.py",
        "--source",
        source,
        "--report",
        out_dir / "retrieval.json",
    ]
    commands = [
        " ".join(str(part) for part in build_cmd),
        " ".join(str(part) for part in query_cmd),
        " ".join(str(part) for part in check_cmd),
    ]

    log = []
    code, output = run_command(build_cmd)
    log.append(f"$ {commands[0]}\n{output}")
    if code != 0:
        print("建库失败。", file=sys.stderr)
        return 1

    code, output = run_command(query_cmd)
    log.append(f"$ {commands[1]}\n{output}")
    if code != 0:
        print("检索失败。", file=sys.stderr)
        return 1

    check_text = ""
    check_code = None
    check_path = root / "验收" / "check.py"
    if not args.skip_check and check_path.is_file():
        check_code, check_text = run_command(check_cmd)
        (out_dir / "check_output.txt").write_text(check_text, encoding="utf-8")
        log.append(f"$ {commands[2]}\nexit={check_code}\n{check_text}")
    elif args.skip_check:
        check_text = "本次使用 --skip-check，未运行验收核对器。"
    else:
        check_text = f"未找到验收核对器：{check_path}"

    (out_dir / "run_log.txt").write_text("\n\n".join(log), encoding="utf-8")

    stats_path = out_dir / "scan_stats.json"
    trace_path = out_dir / "trace.json"
    stats = (
        json.loads(stats_path.read_text(encoding="utf-8-sig"))
        if stats_path.is_file()
        else {}
    )
    trace = (
        json.loads(trace_path.read_text(encoding="utf-8-sig"))
        if trace_path.is_file()
        else {"queries": []}
    )
    report_module.generate(
        out_dir, root, source, stats, trace, check_text, check_code, commands
    )
    print(f"报告：{out_dir / 'report.md'}")
    print(f"复现说明：{out_dir / '复现说明.md'}")
    if check_code is None:
        return 0
    return int(check_code)


if __name__ == "__main__":
    raise SystemExit(main())
