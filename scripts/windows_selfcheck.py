#!/usr/bin/env python3
"""Windows 实机一键自检（只用 Python 标准库）。

用法（在试点包根目录双击 `Windows自检.bat`，或手动运行）：
    python -B scripts/windows_selfcheck.py
    python -B scripts/windows_selfcheck.py --out 自检结果 --port 0

做什么：
1. 收集系统 / Python / 常见浏览器（Edge、Chrome）信息；
2. 用隔离的临时数据目录（不污染正式历史/收藏/反馈）启动回放服务，检查：
   首页、/api/health、案例库检索与原文、Q02 出卡、Q07 更新、引文定位、导出 DOCX/Markdown、
   上传抽取、收藏、反馈、重命名、会话落盘、停服重启持久化、归档/恢复；
3. 检查端口被占用时自动改用下一个端口、关闭后能回到原端口；
4. 把结果写到 自检结果/Windows自检报告.md、Windows自检报告.json，
   保留导出的 自检结果/Windows自检导出-Q07.docx，并生成 自检结果/待回传清单.md
   （只列 Word 版式、浏览器打印/存 PDF 等无法自动判断的人工项）。

注意：本脚本只在包内运行（读取包内 m3/、验收/questions.json、runs/m1/index-fix-1、正文HTML），
不修改项目代码/提示/检索，不调用 DeepSeek API（固定 --backend replay）。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = PACKAGE_ROOT / "自检结果"
REPORT_MD = "Windows自检报告.md"
REPORT_JSON = "Windows自检报告.json"
MANUAL_MD = "待回传清单.md"
EXPORT_DOCX = "Windows自检导出-Q07.docx"
LOG_TXT = "自检日志.txt"


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


# ---------------------------------------------------------------------------
# 子进程：在隔离数据目录里运行 m3.server.main（真实启动路径：bind_server/端口切换/README 输出）
# ---------------------------------------------------------------------------
def serve_child(pkg: str, data_dir: str, port: int) -> int:
    pkg_path = Path(pkg).resolve()
    data = Path(data_dir).resolve()
    data.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(pkg_path))
    from m3 import server as srv
    srv.SESSIONS_DIR = data / "sessions"
    srv.SESSIONS_ARCHIVE_DIR = data / "sessions-archive"
    srv.FAVORITES_PATH = data / "favorites.json"
    srv.FEEDBACK_PATH = data / "feedback.jsonl"
    return srv.main(["--backend", "replay", "--port", str(port)])


class ServerProcess:
    def __init__(self, pkg: Path, data_dir: Path, port: int, log: "Log"):
        self.pkg = pkg
        self.data_dir = data_dir
        self.port = port
        self.log = log
        self.lines: list[str] = []
        self.ready = threading.Event()
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        self.proc = subprocess.Popen(
            [sys.executable, "-u", "-B", str(Path(__file__).resolve()),
             "--serve-child", str(pkg), str(data_dir), str(port)],
            cwd=str(pkg), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1,
        )
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            for line in self.proc.stdout:
                self.lines.append(line.rstrip("\n"))
                if "地址：" in line:
                    self.ready.set()
        except Exception:
            pass

    def wait_ready(self, timeout=25.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.ready.is_set():
                return True
            if self.proc.poll() is not None:
                break
            time.sleep(0.05)
        return False

    def text(self) -> str:
        return "\n".join(self.lines)

    def actual_port(self):
        for line in self.lines:
            match = re.search(r"地址：http://127\.0\.0\.1:(\d+)/", line)
            if match:
                return int(match.group(1))
        return None

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=5)
                except Exception:
                    pass
        self.reader.join(timeout=2)
        for line in self.lines:
            self.log.server_line(line)


class Log:
    def __init__(self):
        self.lines: list[str] = []
        self.checks: list[dict] = []
        self.server_lines: list[str] = []

    def say(self, text: str = "") -> None:
        print(text, flush=True)
        self.lines.append(text)

    def server_line(self, line: str) -> None:
        self.server_lines.append(line)

    def add(self, cid: str, ok: bool, detail="") -> None:
        ok = bool(ok)
        detail = str(detail).replace("\n", " ")[:500]
        self.checks.append({"id": cid, "ok": ok, "detail": detail})
        self.say("%s %s%s" % ("PASS" if ok else "FAIL", cid, (" :: " + detail) if detail else ""))


class Client:
    def __init__(self, port: int):
        self.base = "http://127.0.0.1:%d/" % port

    def request(self, method: str, path: str, data: bytes | None = None, headers=None, timeout=120):
        req = urllib.request.Request(self.base + path.lstrip("/"), data=data, method=method,
                                     headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def get(self, path: str, timeout=60):
        return self.request("GET", path, timeout=timeout)

    def post(self, path: str, payload=None, timeout=180):
        if payload is None:
            return self.request("POST", path, data=b"", timeout=timeout)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return self.request("POST", path, data=body, headers={"Content-Type": "application/json"},
                            timeout=timeout)

    def get_json(self, path: str, timeout=60):
        status, body = self.get(path, timeout=timeout)
        return status, json.loads(body.decode("utf-8"))

    def post_json(self, path: str, payload=None, timeout=180):
        status, body = self.post(path, payload, timeout=timeout)
        return status, json.loads(body.decode("utf-8"))


def detect_browsers() -> list[dict]:
    found: list[dict] = []
    versions: dict[str, str] = {}
    if sys.platform.startswith("win"):
        try:
            import winreg  # type: ignore
            for name, key in (("Microsoft Edge", r"Software\Microsoft\Edge\BLBeacon"),
                              ("Google Chrome", r"Software\Google\Chrome\BLBeacon")):
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
                        version, _ = winreg.QueryValueEx(handle, "version")
                        versions[name] = str(version)
                except OSError:
                    pass
        except Exception:
            pass
        candidates = [
            ("Microsoft Edge", [r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
                                r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"]),
            ("Google Chrome", [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
                               r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
                               r"%LocalAppData%\Google\Chrome\Application\chrome.exe"]),
        ]
        for name, patterns in candidates:
            found_path = ""
            for pattern in patterns:
                path = Path(os.path.expandvars(pattern))
                if path.is_file():
                    found_path = str(path)
                    break
            if found_path or name in versions:
                found.append({"name": name, "version": versions.get(name, ""),
                              "path": found_path, "source": "registry/path" if versions.get(name) else "path"})
        if not found:
            for exe in ("msedge", "chrome", "chrome.exe", "msedge.exe"):
                where = shutil.which(exe)
                if where:
                    found.append({"name": exe, "version": "", "path": where, "source": "PATH"})
    else:
        for name, exe in (("Chromium", "chromium"), ("Chromium", "chromium-browser"),
                          ("Google Chrome", "google-chrome"), ("Firefox", "firefox")):
            where = shutil.which(exe)
            if where and not any(item["path"] == where for item in found):
                found.append({"name": name, "version": "", "path": where, "source": "PATH"})
    return found


def zip_docx_check(path: Path) -> dict:
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            xml = zf.read("word/document.xml").decode("utf-8", errors="replace") if "word/document.xml" in names else ""
        return {
            "ok": "word/document.xml" in names and "首选参照" in xml and "成立条件" in xml,
            "has_heading": "首选参照" in xml,
            "has_condition": "成立条件" in xml,
            "has_keep_next": "<w:keepNext/>" in xml,
            "xml_chars": len(xml),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def write_outputs(out_dir: Path, info: dict, log: Log, files: dict, summary: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    report_md = out_dir / REPORT_MD
    report_json = out_dir / REPORT_JSON
    manual_md = out_dir / MANUAL_MD
    lines = []
    lines.append("# Windows 实机自检报告")
    lines.append("")
    lines.append("生成时间：%s　｜　结论：**%s**（%d/%d 通过）" % (
        info["generated_at"], "全部通过" if summary["pass"] else "有失败项", summary["passed"], summary["total"]))
    lines.append("")
    lines.append("> 本自检在**隔离的临时数据目录**里运行回放服务（不调用 DeepSeek API、不污染你正式的历史/收藏/反馈），")
    lines.append("> 只验证“程序/服务/导出/端口/持久化”是否正常。Word 版式与浏览器打印/另存 PDF 见同目录 `待回传清单.md`。")
    lines.append("")
    lines.append("## 1. 环境")
    lines.append("")
    lines.append("| 项目 | 值 |")
    lines.append("| --- | --- |")
    lines.append("| 操作系统 | %s %s（%s） |" % (info["os"]["system"], info["os"]["release"], info["os"]["version"]))
    lines.append("| Python | %s（%s，%s 位） |" % (info["python"]["version"], info["python"]["executable"], info["python"]["bits"]))
    lines.append("| 自检脚本目录 | %s |" % info["package_root"])
    lines.append("| .env 是否已配置 | %s（本自检不读取 key） |" % ("是" if info["env_file_present"] else "否（当前为回放模式）"))
    if info["browsers"]:
        for browser in info["browsers"]:
            lines.append("| 浏览器 | %s %s（%s） |" % (browser["name"], browser.get("version", ""), browser.get("path", "")))
    else:
        lines.append("| 浏览器 | 未检测到 Edge/Chrome（非 Windows 或无常见浏览器） |")
    lines.append("")
    lines.append("## 2. 自动检查（%d 项）" % summary["total"])
    lines.append("")
    lines.append("| # | 检查 | 结果 | 说明 |")
    lines.append("| --- | --- | --- | --- |")
    for index, item in enumerate(log.checks, 1):
        detail = item["detail"].replace("|", "/").replace("\n", " ")
        lines.append("| %d | %s | %s | %s |" % (index, item["id"], "通过" if item["ok"] else "**失败**", detail))
    lines.append("")
    lines.append("## 3. 导出的文件")
    lines.append("")
    lines.append("- 导出的 Word：`%s`（%s 字节）" % (files.get("docx_name", EXPORT_DOCX), files.get("docx_bytes", 0)))
    lines.append("- 详细 JSON：`%s`；服务输出日志：`%s`" % (REPORT_JSON, LOG_TXT))
    lines.append("- 人工待回传清单：`%s`（只列 Word 版式、浏览器打印/存 PDF 等自动自检无法判断的项目）" % MANUAL_MD)
    lines.append("")
    lines.append("## 4. 说明")
    lines.append("")
    lines.append("- 自检固定使用 `--backend replay`（回放 gate-v2 已评分卡），不需要 API key，也不消耗额度；不验证 DeepSeek 网络/key/实时模型质量。")
    lines.append("- 自检数据写在 `%s`（隔离目录），不会写入正式 `runs/m3/sessions`，也不改 `favorites.json` / `feedback.jsonl`。" % files.get("data_dir", ""))
    lines.append("- 本报告在**未实际运行的 Windows 实机之前**只能算“脚本自测通过”；请把 `%s`、`%s` 与 `%s` 一起交回。" % (REPORT_MD, REPORT_JSON, MANUAL_MD))
    lines.append("")
    report_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    report_json.write_text(json.dumps({
        "generated_at": info["generated_at"], "info": info, "checks": log.checks,
        "summary": summary, "files": files,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    manual = f"""# 待回传清单（自动自检无法判断的人工项）

生成时间：{info["generated_at"]}　｜　自动自检记录：{REPORT_MD}（{summary["passed"]}/{summary["total"]} 通过）

> 首页/health、Q02/Q07 回放、原文、导出 DOCX 结构、上传抽取、收藏/反馈、会话写入、停服重启持久化、归档/恢复、端口占用换端口与关闭后回原端口，已经由 `Windows自检.bat` 自动检查，**不用在这里重复**。
> 请只做下面两项（如愿意可加做第 3 项），把结果/截图放进本文件夹（`{out_dir.name}`）一起交回。

## 1. Microsoft Word 打开导出的文件

1. 用 Microsoft Word 打开本文件夹里的 `{EXPORT_DOCX}`（Q07 更新后的结果卡，2 轮）。
2. 检查：能否正常打开、无修复提示；中文宋体正常；“成立条件：”是**粗体标签 + 常规正文**（不是整段粗体）；标题不会单独留在页底；首选参照的引文缩进、出处 URL 完整；“候选与依据”与免责声明完整。
3. 可选：另存为 PDF 记录页数（参考：LibreOffice 下 replay 样例 3 页；页数不同不算错，只要内容完整、无截断）。

| 步骤 | 通过/异常 | 备注/截图文件名 |
| --- | --- | --- |
| Word 打开无报错 |  |  |
| 版式（粗体标签/标题分页/引文/URL） |  |  |

请交回：Word 窗口截图（至少第 1 页与“可争取的主张”所在页）+ 导出的 PDF（如有）。

## 2. 浏览器打印预览 / 另存为 PDF

1. 双击包里的 `启动M3.bat`，浏览器打开页面后点示例 Q07（或先按《使用说明》配好 key 用你自己的脱敏争议出一张卡）。
2. 在结果卡页面按 `Ctrl+P`（或点“打印 / 存 PDF”）。
3. 检查打印预览：顶部导航、左栏输入区、按钮、反馈区、候选折叠区**不出现**；结果卡正文（争点、首选参照、省站逻辑、差别、主张、反驳、会上/会前、最后一问）完整；引文下方显示出处 URL；A4 下无横向溢出、长 URL 不截断；标题没有孤行。
4. 目标打印机选“另存为 PDF”，保存一份并打开检查内容完整。

| 步骤 | 通过/异常 | 备注/截图文件名 |
| --- | --- | --- |
| 打印预览隐藏界面元素 |  |  |
| 正文完整、URL 可见、无截断 |  |  |
| 另存 PDF 可打开 |  |  |

请交回：打印预览截图 + 另存的 PDF。

## 3. 可选：实时模式与启动脚本（若尚未做过）

- 在 `.env` 写入你的 `DEEPSEEK_API_KEY` 后双击 `启动M3.bat`：浏览器应自动打开；右上角徽标为“实时 · DeepSeek”；输入一条**脱敏**争议能出结果卡。**不要**把 `.env` 或 key 截图/发给项目方。
- 如果双击过两个 `启动M3.bat` 窗口：第二个窗口应显示“端口提示：8765 已被占用……已自动改用 8766”，无 Traceback（自动自检已在临时端口验证同一逻辑，此条只是确认真实双击路径）。
- （可选）上传一个 `.txt` 或 `.docx` 材料能抽取进输入框；装了 `pypdf` 时文字版 PDF 同样可用。

| 步骤 | 通过/异常 | 备注 |
| --- | --- | --- |
| 双击 启动M3.bat 自动打开浏览器 |  |  |
| 实时徽标与出卡（已配 key 时） |  |  |

## 回传汇总

- `{REPORT_MD}`、`{REPORT_JSON}`、`{LOG_TXT}`（自动生成）
- `{EXPORT_DOCX}`（自动导出）
- 上面两张表的结果 + 截图 / 另存的 PDF（如有）
"""
    manual_md.write_text(manual, encoding="utf-8")
    (out_dir / LOG_TXT).write_text("\n".join(log.lines + ["", "---- 服务进程输出 ----"] + log.server_lines) + "\n",
                                   encoding="utf-8")


def run_selfcheck(out_dir: Path, requested_port: int) -> int:
    log = Log()
    generated_at = now_iso()
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    run_tag = time.strftime("%Y%m%d-%H%M%S")
    data_root = out_dir / "自检数据" / ("run-" + run_tag)
    main_data = data_root / "main"
    main_data.mkdir(parents=True, exist_ok=True)

    info = {
        "generated_at": generated_at,
        "package_root": str(PACKAGE_ROOT),
        "env_file_present": (PACKAGE_ROOT / ".env").is_file(),
        "os": {
            "system": platform.system(), "release": platform.release(),
            "version": platform.version(), "platform": platform.platform(),
        },
        "python": {
            "version": sys.version.split()[0], "executable": sys.executable,
            "bits": "64" if sys.maxsize > 2 ** 32 else "32",
        },
        "browsers": detect_browsers(),
    }
    log.say("==== 广东造价争议案例助手 · Windows 自检 %s ====" % generated_at)
    log.say("系统：%s %s ｜ Python %s (%s 位) ｜ 包目录：%s" % (
        info["os"]["system"], info["os"]["release"], info["python"]["version"],
        info["python"]["bits"], PACKAGE_ROOT))
    if info["browsers"]:
        log.say("检测到浏览器：" + "；".join("%s %s" % (b["name"], b.get("version", "")) for b in info["browsers"]))
    else:
        log.say("未检测到 Edge/Chrome（非 Windows 或无常见浏览器）")

    questions_path = PACKAGE_ROOT / "验收/questions.json"
    questions = json.loads(questions_path.read_text(encoding="utf-8-sig"))
    by_id = {q["id"]: q for q in questions}

    port = requested_port or free_port()
    files = {"data_dir": str(data_root), "docx_name": EXPORT_DOCX}
    docx_path = out_dir / EXPORT_DOCX

    # ---------------- 1. 启动回放服务（隔离数据） ----------------
    srv = ServerProcess(PACKAGE_ROOT, main_data, port, log)
    ready = srv.wait_ready(25)
    actual = srv.actual_port() or port
    log.add("server.start_replay", ready and actual == port and "后端：回放（gate-v2 已评分卡）" in srv.text()
            and "Traceback" not in srv.text(),
            "ready=%s 期望端口=%s 实际端口=%s 后端=%s" % (
                ready, port, actual, next((l for l in srv.lines if l.startswith("后端：")), "")))
    if not ready:
        srv.stop()
        summary = {"total": len(log.checks), "passed": sum(1 for c in log.checks if c["ok"]),
                   "failed": sum(1 for c in log.checks if not c["ok"]), "pass": False}
        files["docx_bytes"] = 0
        write_outputs(out_dir, info, log, files, summary)
        log.say("启动失败，详见 %s" % (out_dir / REPORT_MD))
        return 1

    client = Client(actual)
    sid = ""
    try:
        status, health = client.get_json("/api/health")
        lib = health.get("library", {})
        log.add("http.health", status == 200 and health.get("ok") and health.get("live") is False
                and "回放" in str(health.get("backend", "")) and lib.get("total", 0) > 0
                and lib.get("files", 0) > 0 and len(health.get("examples", [])) >= 3
                and health.get("favorites_count") == 0 and health.get("feedback_count") == 0,
                "live=%s backend=%s library=%s/%s examples=%s favorites=%s feedback=%s" % (
                    health.get("live"), health.get("backend"), lib.get("total"), lib.get("files"),
                    len(health.get("examples", [])), health.get("favorites_count"), health.get("feedback_count")))
        status, body = client.get("/")
        text = body.decode("utf-8", errors="replace")
        log.add("ui.index", status == 200 and len(body) > 50000 and "分析这条争议" in text,
                "status=%s bytes=%d" % (status, len(body)))
        status, found = client.get_json("/api/library?" + urllib.parse.urlencode({"q": "土方运距", "limit": 5}))
        items = found.get("items", [])
        src_item = next((it for it in items if it.get("file")), None)
        log.add("library.search", status == 200 and found.get("total", 0) > 0 and src_item is not None,
                "total=%s first=%s" % (found.get("total"), (src_item or {}).get("title", "")[:30]))
        if src_item:
            qs = urllib.parse.urlencode({"file": src_item["file"], "section": src_item.get("section", "")})
            status, source = client.get_json("/api/source?" + qs)
            log.add("library.source_open", status == 200 and source.get("ok")
                    and len(source.get("text", "")) > 50 and source.get("url", "").startswith("http"),
                    "chars=%s url=%s" % (len(source.get("text", "")), source.get("url", "")[:46]))
        else:
            log.add("library.source_open", False, "搜索未返回可用案例")
        # Q02 -> Q07
        status, first = client.post_json("/api/analyze", {"turns": by_id["Q02"]["turns"]})
        gate_q02_path = PACKAGE_ROOT / "runs/m2/gate-v2/Q02-1/final.json"
        gate_q02 = json.loads(gate_q02_path.read_text(encoding="utf-8-sig")) if gate_q02_path.is_file() else None
        log.add("replay.Q02", status == 200 and first.get("ok") and first.get("card", {}).get("state") == "matched"
                and first.get("card", {}).get("primary", {}).get("rank") == 1
                and (gate_q02 is None or first.get("card") == gate_q02),
                "state=%s primary_rank=%s equal_gate=%s" % (
                    first.get("card", {}).get("state"), first.get("card", {}).get("primary", {}).get("rank"),
                    None if gate_q02 is None else first.get("card") == gate_q02))
        sid = first.get("session_id", "")
        status, second = client.post_json("/api/analyze", {"session_id": sid, "turns": by_id["Q07"]["turns"]})
        gate_q07_path = PACKAGE_ROOT / "runs/m2/gate-v2/Q07-1/final.json"
        gate_q07 = json.loads(gate_q07_path.read_text(encoding="utf-8-sig")) if gate_q07_path.is_file() else None
        log.add("replay.Q07_update", status == 200 and second.get("ok")
                and second.get("card", {}).get("primary", {}).get("rank") == 5
                and second.get("previous", {}).get("primary", {}).get("rank") == 1
                and "6月12日" in str(second.get("card", {}).get("question", ""))
                and (gate_q07 is None or second.get("card") == gate_q07),
                "primary_rank=%s previous_rank=%s equal_gate=%s" % (
                    second.get("card", {}).get("primary", {}).get("rank"),
                    second.get("previous", {}).get("primary", {}).get("rank"),
                    None if gate_q07 is None else second.get("card") == gate_q07))
        cands = second.get("candidates", [])
        cand = cands[4] if len(cands) > 4 else (cands[0] if cands else None)
        quote = second.get("card", {}).get("primary", {}).get("quote", "")
        if cand:
            qs = urllib.parse.urlencode({"file": cand["file"], "section": cand.get("section", ""), "quote": quote})
            status, source = client.get_json("/api/source?" + qs)
            log.add("source.quote", status == 200 and source.get("ok") and quote in source.get("text", ""),
                    "quote_in_text=%s chars=%s" % (quote in source.get("text", ""), len(source.get("text", ""))))
        else:
            log.add("source.quote", False, "无候选项")
        # export docx / md
        status, docx_bytes = client.get("/api/export?" + urllib.parse.urlencode(
            {"session_id": sid, "turn": 2, "format": "docx"}))
        docx_path.write_bytes(docx_bytes)
        zcheck = zip_docx_check(docx_path)
        files["docx_bytes"] = len(docx_bytes)
        log.add("export.docx", status == 200 and docx_bytes[:2] == b"PK" and zcheck.get("ok", False),
                "status=%s bytes=%d keepNext=%s" % (status, len(docx_bytes), zcheck.get("has_keep_next")))
        status, md_bytes = client.get("/api/export?" + urllib.parse.urlencode(
            {"session_id": sid, "turn": 2, "format": "md"}))
        md_text = md_bytes.decode("utf-8", errors="replace")
        log.add("export.markdown", status == 200 and "首选参照" in md_text and "http" in md_text,
                "status=%s chars=%d" % (status, len(md_text)))
        # upload extract
        upload_text = "自检上传抽取：本行用于确认文本材料能进入输入框。\n"
        status, body = client.request("POST", "/api/extract?name=selfcheck.txt", data=upload_text.encode("utf-8"),
                                      headers={"Content-Type": "application/octet-stream"})
        ext = json.loads(body.decode("utf-8"))
        log.add("upload.extract_txt", status == 200 and ext.get("ok") and "自检上传抽取" in ext.get("text", ""),
                "chars=%s" % ext.get("chars"))
        # favorites / feedback / rename
        if src_item:
            status, fav = client.post_json("/api/favorites", {
                "file": src_item["file"], "section": src_item.get("section", ""), "title": src_item.get("title", "")})
            status2, favs = client.get_json("/api/favorites")
            log.add("favorites.add", status == 200 and fav.get("ok") and favs.get("count") == 1,
                    "count=%s" % favs.get("count"))
        else:
            log.add("favorites.add", False, "无案例可用于收藏")
        status, fb = client.post_json("/api/feedback", {"session_id": sid, "turn": 2, "rating": "useful",
                                                        "note": "Windows 自检自动生成，非真实反馈"})
        fb_file = main_data / "feedback.jsonl"
        log.add("feedback.add", status == 200 and fb.get("ok") and fb_file.is_file(),
                "feedback.jsonl=%s" % fb_file.is_file())
        status, renamed = client.post_json("/api/session/%s/rename" % sid, {"name": "Windows自检会话"})
        log.add("session.rename", status == 200 and renamed.get("ok")
                and renamed.get("session", {}).get("name") == "Windows自检会话",
                "name=%s" % renamed.get("session", {}).get("name"))
        sess_root = main_data / "sessions"
        sids = sorted(p.name for p in sess_root.iterdir() if p.is_dir()) if sess_root.is_dir() else []
        turns = sorted(p.name for p in (sess_root / sid).iterdir() if p.is_dir()) if sid and (sess_root / sid).is_dir() else []
        log.add("filesystem.session_written", len(sids) == 1 and len(turns) == 2
                and (sess_root / sid / "session.json").is_file()
                and (main_data / "favorites.json").is_file() and fb_file.is_file(),
                "sessions=%s turns=%s favorites=%s feedback=%s" % (
                    sids, turns, (main_data / "favorites.json").is_file(), fb_file.is_file()))
    finally:
        srv.stop()
    log.add("server.no_traceback_1", "Traceback" not in srv.text(), "第一次启动输出无 Traceback")

    # ---------------- 2. 重启持久化（同一端口、同一隔离数据目录） ----------------
    srv2 = ServerProcess(PACKAGE_ROOT, main_data, port, log)
    ready2 = srv2.wait_ready(25)
    actual2 = srv2.actual_port() or port
    log.add("restart.same_port", ready2 and actual2 == port and "Traceback" not in srv2.text(),
            "ready=%s 实际端口=%s" % (ready2, actual2))
    if ready2:
        client2 = Client(actual2)
        try:
            status, sessions = client2.get_json("/api/sessions")
            row = next((it for it in sessions.get("items", []) if it.get("id") == sid), None)
            log.add("restart.session_persisted", row is not None and row.get("name") == "Windows自检会话"
                    and row.get("turn_count") == 2,
                    "row=%s" % ({k: row.get(k) for k in ("id", "name", "turn_count")} if row else None))
            status, detail = client2.get_json("/api/session/%s" % sid)
            log.add("restart.detail_persisted", status == 200
                    and detail.get("session", {}).get("name") == "Windows自检会话"
                    and detail.get("latest", {}).get("card", {}).get("primary", {}).get("rank") == 5
                    and len(detail.get("session", {}).get("turns", [])) == 2,
                    "latest_rank=%s turns=%s" % (
                        detail.get("latest", {}).get("card", {}).get("primary", {}).get("rank"),
                        len(detail.get("session", {}).get("turns", []))))
            status, favs = client2.get_json("/api/favorites")
            log.add("restart.favorites_persisted", favs.get("count") == 1, "count=%s" % favs.get("count"))
            status, health3 = client2.get_json("/api/health")
            log.add("restart.health_counts", health3.get("favorites_count") == 1 and health3.get("feedback_count") == 1
                    and health3.get("live") is False,
                    "favorites=%s feedback=%s live=%s" % (
                        health3.get("favorites_count"), health3.get("feedback_count"), health3.get("live")))
            # 归档 / 恢复（第四轮新增功能）
            status, arch = client2.post_json("/api/session/%s/archive" % sid)
            archived_items = client2.get_json("/api/sessions?archived=1")[1].get("items", [])
            active_items = client2.get_json("/api/sessions")[1].get("items", [])
            status_404, _ = client2.get("/api/session/%s" % sid)
            log.add("archive.hide", status == 200 and arch.get("ok") and arch.get("archived")
                    and any(it["id"] == sid for it in archived_items)
                    and not any(it["id"] == sid for it in active_items) and status_404 == 404
                    and (main_data / "sessions-archive" / sid / "session.json").is_file(),
                    "archived_list=%d active_list=%d detail_status=%s" % (
                        len(archived_items), len(active_items), status_404))
            status, rest = client2.post_json("/api/session/%s/restore" % sid)
            status_ok, detail_ok = client2.get_json("/api/session/%s" % sid)
            log.add("archive.restore", status == 200 and rest.get("ok") and rest.get("restored")
                    and status_ok == 200 and detail_ok.get("latest", {}).get("card", {}).get("primary", {}).get("rank") == 5,
                    "restore_status=%s detail_status=%s" % (status, status_ok))
        finally:
            srv2.stop()
    else:
        srv2.stop()
    log.add("server.no_traceback_2", "Traceback" not in srv2.text(), "重启输出无 Traceback")

    # ---------------- 3. 端口被占用自动换端口；关闭后回原端口 ----------------
    if requested_port:
        base_port = requested_port
    else:
        base_port = free_port()
    port_a_data = data_root / "port-a"
    port_b_data = data_root / "port-b"
    port_c_data = data_root / "port-c"
    s1 = ServerProcess(PACKAGE_ROOT, port_a_data, base_port, log)
    ready_a = s1.wait_ready(25)
    actual_a = s1.actual_port() or base_port
    s2 = ServerProcess(PACKAGE_ROOT, port_b_data, base_port, log) if ready_a else None
    ready_b = s2.wait_ready(25) if s2 else False
    actual_b = (s2.actual_port() or base_port) if s2 else None
    text_b = s2.text() if s2 else ""
    health_b = None
    if ready_b and actual_b:
        try:
            status_b, health_b = Client(actual_b).get_json("/api/health")
        except Exception as exc:
            health_b = {"error": str(exc)}
    log.add("port.switch_when_busy", ready_a and actual_a == base_port and ready_b
            and actual_b == base_port + 1 and "端口提示" in text_b and "已被占用" in text_b
            and "已自动改用" in text_b and "Traceback" not in text_b
            and isinstance(health_b, dict) and health_b.get("ok") is True,
            "第一实例=%s 第二实例=%s 第二实例后端=%s health=%s" % (
                actual_a, actual_b, next((l for l in (s2.lines if s2 else []) if l.startswith("后端：")), ""),
                (health_b or {}).get("ok") if isinstance(health_b, dict) else health_b))
    if s2:
        s2.stop()
    s1.stop()
    s3 = ServerProcess(PACKAGE_ROOT, port_c_data, base_port, log)
    ready_c = s3.wait_ready(25)
    actual_c = s3.actual_port() or base_port
    log.add("port.reuse_after_close", ready_c and actual_c == base_port and "端口提示" not in s3.text()
            and "Traceback" not in s3.text(),
            "关闭两个实例后再启动实际端口=%s（期望 %s）" % (actual_c, base_port))
    s3.stop()

    # ---------------- 4. 写报告 ----------------
    summary = {
        "total": len(log.checks),
        "passed": sum(1 for c in log.checks if c["ok"]),
        "failed": sum(1 for c in log.checks if not c["ok"]),
        "pass": all(c["ok"] for c in log.checks),
    }
    files["report_md"] = REPORT_MD
    files["report_json"] = REPORT_JSON
    files["manual_md"] = MANUAL_MD
    files["log_txt"] = LOG_TXT
    write_outputs(out_dir, info, log, files, summary)
    log.say("==== 汇总：%d/%d 通过（%s）====" % (summary["passed"], summary["total"], "PASS" if summary["pass"] else "FAIL"))
    log.say("报告：%s" % (out_dir / REPORT_MD))
    log.say("人工待回传清单：%s" % (out_dir / MANUAL_MD))
    log.say("导出 Word：%s" % docx_path)
    # 把汇总行与路径也追加到日志文件
    with (out_dir / LOG_TXT).open("a", encoding="utf-8") as handle:
        handle.write("\n==== 汇总：%d/%d 通过（%s）====\n" % (summary["passed"], summary["total"], "PASS" if summary["pass"] else "FAIL"))
        handle.write("报告：%s\n人工待回传清单：%s\n导出 Word：%s\n" % (out_dir / REPORT_MD, out_dir / MANUAL_MD, docx_path))
    return 0 if summary["pass"] else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Windows 实机一键自检（标准库）")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="结果目录（默认 包根/自检结果）")
    parser.add_argument("--port", type=int, default=0, help="起始端口（默认自动找空闲端口）")
    parser.add_argument("--serve-child", nargs=3, metavar=("PKG", "DATA_DIR", "PORT"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.serve_child:
        pkg, data_dir, port = args.serve_child
        return serve_child(pkg, data_dir, int(port))
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    return run_selfcheck(args.out, args.port)


if __name__ == "__main__":
    raise SystemExit(main())
