"""M3 本地网页服务：交互分析、原文查看与质量记录。

运行（在项目根目录）：
    python -m m3.server --backend auto
    python -m m3.server --backend replay --port 8765
    python -m m3.server --backend deepseek

``auto`` 在检测到 DEEPSEEK_API_KEY 时使用 DeepSeek API，否则使用 gate-v2
回放。服务只监听 127.0.0.1，不对外网开放。
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import json
import os
import re
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from m2 import cards
from m2.flow import INDEX_REL, generate, load_retrieval_scopes
from m3.backends import (
    BackendError,
    DeepSeekBackend,
    ReplayBackend,
    make_backend,
    replay_run_for_turns,
)
from m3.exporter import card_to_docx, card_to_markdown, safe_filename
from m3.extract import ExtractError, extract_text
from m3.filelock import FileLock, LockBusy
from m3.library import Library

SESSIONS_DIR = ROOT / "runs" / "m3" / "sessions"
SESSIONS_ARCHIVE_DIR = ROOT / "runs" / "m3" / "sessions-archive"
FAVORITES_PATH = ROOT / "runs" / "m3" / "favorites.json"
FEEDBACK_PATH = ROOT / "runs" / "m3" / "feedback.jsonl"
UI_PATH = ROOT / "m3" / "ui.html"
QUALITY_PATH = ROOT / "m3" / "quality.json"
MAX_BODY = 1_000_000
MAX_UPLOAD = 10 * 1024 * 1024
MAX_TURNS = 8
MAX_TURN_CHARS = 6000
MAX_SOURCE_CHARS = 80_000


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, payload) -> None:
    """原子写 JSON：同目录唯一临时文件 → fsync → os.replace（避免并发写同一 .tmp）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class ClientError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def query_int(query: dict, key: str, default: int) -> int:
    """读取查询参数中的整数；缺省或非法时退回默认值，避免 500。"""
    raw = (query.get(key) or [""])[0]
    try:
        return int(raw) if str(raw).strip() else default
    except (TypeError, ValueError):
        return default


class App:
    def __init__(self, backend_name: str = "auto", api_key: str | None = None,
                 base_url: str | None = None, model: str | None = None,
                 timeout: int = 240):
        self.backend_name = backend_name
        self.api_key = api_key
        self.backend_error = None
        try:
            self.backend = make_backend(
                backend_name, api_key=api_key, base_url=base_url, model=model, timeout=timeout
            )
        except BackendError as exc:
            self.backend = None
            self.backend_error = str(exc)
        self.sessions_dir = SESSIONS_DIR
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir = SESSIONS_ARCHIVE_DIR
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        self.archive_index_path = self.archive_dir / "index.jsonl"
        self.busy_sessions = set()
        # 跨进程锁目录与两个实例共享的数据目录同父目录（默认 runs/m3/.locks）
        self.lock_dir = self.sessions_dir.parent / ".locks"
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        self.store_lock_path = self.lock_dir / "store.lock"
        self.session_locks_dir = self.lock_dir / "sessions"
        self.library = Library(ROOT, ROOT / INDEX_REL)
        self.source_dir = self.library.source_dir
        self.file_url = {}
        for doc in self.library.docs.values():
            if doc.get("file") and doc.get("url"):
                self.file_url.setdefault(doc["file"], doc["url"])
        self.favorites_path = FAVORITES_PATH
        self.feedback_path = FEEDBACK_PATH
        self.favorites = self._load_favorites()
        self.store_lock = threading.Lock()
        self.examples = self._load_examples()
        self.quality = self._load_quality()
        self.started_at = now_iso()
        self.lock = threading.RLock()

    # ------------------------------------------------------------------
    # 启动数据
    # ------------------------------------------------------------------
    def _load_examples(self):
        questions = read_json(ROOT / "验收/questions.json")
        by_id = {q["id"]: q for q in questions}
        wanted = [
            ("Q02", "施工方提议改场，各方同意", "初始卡：578，追问改场原因"),
            ("Q07", "补入招标答疑与 6 月 12 日通知", "更新卡：551，限定 6 月 12 日后"),
            ("Q06", "只知被审减，争点不明", "先问核减行原话"),
        ]
        result = []
        for qid, label, note in wanted:
            if qid in by_id:
                result.append({"id": qid, "label": label, "note": note, "turns": by_id[qid]["turns"]})
        return result

    def _load_quality(self):
        if QUALITY_PATH.is_file():
            try:
                return read_json(QUALITY_PATH)
            except Exception:
                pass
        return {"gate": None, "t4": None, "note": "尚未生成质量记录。"}

    @staticmethod
    def _favorite_key(file: str, section: str) -> str:
        return (file or "") + "\n" + (section or "")

    def _load_favorites(self):
        if self.favorites_path.is_file():
            try:
                data = read_json(self.favorites_path)
                if isinstance(data, dict) and isinstance(data.get("items"), list):
                    return data
            except Exception:
                pass
        return {"items": [], "updated_at": now_iso()}

    def _save_favorites(self):
        self.favorites["updated_at"] = now_iso()
        write_json(self.favorites_path, self.favorites)

    @contextlib.contextmanager
    def _store_guard(self, timeout: float = 30.0):
        """跨进程互斥：同一数据目录的写操作（收藏/反馈/归档审计）串行执行。"""
        lock = FileLock(self.store_lock_path, timeout=timeout)
        try:
            lock.acquire()
        except LockBusy:
            raise ClientError(503, "本机另一个助手实例正在写入数据，请稍后重试")
        try:
            yield
        finally:
            lock.release()

    def _session_lock_path(self, session_id: str) -> Path:
        if not re.fullmatch(r"[0-9A-Za-z_-]{6,64}", session_id or ""):
            raise ClientError(400, "会话编号格式不正确")
        return self.session_locks_dir / (session_id + ".lock")

    @contextlib.contextmanager
    def _session_busy_guard(self, session_id: str, busy_message: str):
        """非阻塞独占某会话的跨进程锁：另一个实例正在分析该会话时立即 409。"""
        lock = FileLock(self._session_lock_path(session_id), timeout=0.0)
        try:
            lock.acquire()
        except LockBusy:
            raise ClientError(409, busy_message)
        try:
            yield
        finally:
            lock.release()

    def favorite_keys(self):
        return {self._favorite_key(item.get("file", ""), item.get("section", ""))
                for item in self._load_favorites().get("items", [])}

    def toggle_favorite(self, file: str, section: str, title: str = "", note: str = "") -> dict:
        file = (file or "").strip()
        section = (section or "").strip()
        if not file:
            raise ClientError(400, "缺少案例文件")
        key = self._favorite_key(file, section)
        with self.store_lock:
            with self._store_guard():
                # 锁内重新读取磁盘最新收藏，基于最新列表增删后原子写回；
                # 不能基于本进程启动时的缓存覆盖另一实例刚写入的收藏。
                current = self._load_favorites()
                items = list(current.get("items", []))
                existing = [item for item in items
                            if self._favorite_key(item.get("file", ""), item.get("section", "")) == key]
                if existing:
                    items = [item for item in items
                             if self._favorite_key(item.get("file", ""), item.get("section", "")) != key]
                    favorite = False
                else:
                    items.append({
                        "file": file,
                        "section": section,
                        "title": (title or "").strip(),
                        "note": (note or "").strip(),
                        "created_at": now_iso(),
                    })
                    favorite = True
                current["items"] = items
                current["updated_at"] = now_iso()
                write_json(self.favorites_path, current)
                self.favorites = current
                return {"favorite": favorite, "items": list(items)}

    # ------------------------------------------------------------------
    # 会话
    # ------------------------------------------------------------------
    def _session_path(self, session_id: str) -> Path:
        if not re.fullmatch(r"[0-9A-Za-z_-]{6,64}", session_id or ""):
            raise ClientError(400, "会话编号格式不正确")
        return self.sessions_dir / session_id

    def load_session(self, session_id: str) -> dict:
        folder = self._session_path(session_id)
        path = folder / "session.json"
        if not path.is_file():
            raise ClientError(404, "会话不存在")
        try:
            return read_json(path)
        except (OSError, ValueError):
            raise ClientError(500, "会话文件损坏，无法打开。记录在：%s" % self._rel(path))

    def new_session(self, name: str = "") -> str:
        session_id = _dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        folder = self.sessions_dir / session_id
        folder.mkdir(parents=True, exist_ok=False)
        write_json(folder / "session.json", {
            "id": session_id,
            "name": (name or "").strip(),
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "turns": [],
            "history": [],
        })
        return session_id

    def save_session(self, session: dict) -> None:
        folder = self._session_path(session["id"])
        session["updated_at"] = now_iso()
        write_json(folder / "session.json", session)

    @staticmethod
    def default_name(turns) -> str:
        text = (turns[0] if turns else "").strip().replace("\n", " ")
        return (text[:30] + "…") if len(text) > 30 else text

    def list_sessions(self, limit: int = 50) -> list:
        try:
            limit = min(max(int(limit), 1), 200)
        except (TypeError, ValueError):
            limit = 50
        rows = []
        for folder in self.sessions_dir.iterdir():
            if not folder.is_dir():
                continue
            path = folder / "session.json"
            if not path.is_file():
                continue
            try:
                session = read_json(path)
            except Exception:
                continue
            history = session.get("history") or []
            turns = session.get("turns") or []
            rows.append({
                "id": session.get("id", folder.name),
                "name": session.get("name") or self.default_name(turns),
                "created_at": session.get("created_at", ""),
                "updated_at": session.get("updated_at") or session.get("created_at", ""),
                "turn_count": len(turns),
                "first_turn": (turns[0][:80] if turns else ""),
                "last": history[-1] if history else None,
            })
        rows.sort(key=lambda item: item.get("updated_at", ""), reverse=True)
        return rows[:limit]

    def rename_session(self, session_id: str, name: str) -> dict:
        session = self.load_session(session_id)
        session["name"] = (name or "").strip()[:80]
        self.save_session(session)
        return session

    # ------------------------------------------------------------------
    # 会话归档 / 恢复 / 永久删除（方案 A+B：默认归档可恢复；永久删除仅限已归档且二次确认）
    # ------------------------------------------------------------------
    def _archive_path(self, session_id: str) -> Path:
        if not re.fullmatch(r"[0-9A-Za-z_-]{6,64}", session_id or ""):
            raise ClientError(400, "会话编号格式不正确")
        return self.archive_dir / session_id

    def _archive_log(self, record: dict) -> None:
        """追加审计行；调用方必须已持有 `_store_guard()`（跨进程互斥），防止并发写坏。"""
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        line = {"at": now_iso(), **record}
        with self.archive_index_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _archive_times(self) -> dict:
        times = {}
        if self.archive_index_path.is_file():
            try:
                for line in self.archive_index_path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(rec, dict) and rec.get("action") == "archive" and rec.get("id"):
                        times[rec["id"]] = rec.get("archived_at") or rec.get("at", "")
            except OSError:
                pass
        return times

    def archived_count(self) -> int:
        try:
            return sum(1 for folder in self.archive_dir.iterdir()
                       if folder.is_dir() and (folder / "session.json").is_file())
        except OSError:
            return 0

    def archive_session(self, session_id: str) -> dict:
        self._session_path(session_id)
        with self.lock:
            with self._store_guard():
                with self._session_busy_guard(session_id, "该会话正在分析中，请等结果出来后再归档"):
                    if session_id in self.busy_sessions:
                        raise ClientError(409, "该会话正在分析中，请等结果出来后再归档")
                    session = self.load_session(session_id)
                    src = self._session_path(session_id)
                    dst = self._archive_path(session_id)
                    if dst.exists():
                        raise ClientError(409, "归档目录中已存在同一会话，未移动")
                    self.archive_dir.mkdir(parents=True, exist_ok=True)
                    os.rename(src, dst)
                    name = session.get("name") or self.default_name(session.get("turns") or [])
                    self._archive_log({
                        "action": "archive", "id": session_id, "name": name,
                        "archived_at": now_iso(), "turn_count": len(session.get("turns") or []),
                    })
        return {"archived": True, "id": session_id, "name": name}

    def restore_session(self, session_id: str) -> dict:
        self._archive_path(session_id)
        with self.lock:
            with self._store_guard():
                with self._session_busy_guard(session_id, "该会话正在分析中，请等结果出来后再操作"):
                    src = self._archive_path(session_id)
                    if not (src / "session.json").is_file():
                        raise ClientError(404, "归档中不存在该会话")
                    try:
                        session = read_json(src / "session.json")
                    except (OSError, ValueError):
                        raise ClientError(500, "归档会话文件损坏，无法恢复")
                    dst = self._session_path(session_id)
                    if dst.exists():
                        raise ClientError(409, "现役会话中已存在同一会话，未恢复")
                    os.rename(src, dst)
                    name = session.get("name") or self.default_name(session.get("turns") or [])
                    self._archive_log({
                        "action": "restore", "id": session_id, "name": name,
                        "restored_at": now_iso(), "turn_count": len(session.get("turns") or []),
                    })
        return {"restored": True, "id": session_id, "name": name}

    def delete_archived_session(self, session_id: str, confirm: str = "") -> dict:
        folder = self._archive_path(session_id)
        with self.lock:
            with self._store_guard():
                with self._session_busy_guard(session_id, "该会话正在分析中，请等结果出来后再操作"):
                    if str(confirm or "").strip() != "永久删除":
                        raise ClientError(400, "永久删除需要二次确认：confirm 必须为“永久删除”")
                    if not (folder / "session.json").is_file():
                        raise ClientError(404, "归档中不存在该会话；永久删除只对已归档会话开放")
                    session = self._read_json_or_none(folder / "session.json") or {}
                    files = sum(1 for path in folder.rglob("*") if path.is_file())
                    shutil.rmtree(folder)
                    name = session.get("name") or self.default_name(session.get("turns") or [])
                    self._archive_log({
                        "action": "delete", "id": session_id, "name": name,
                        "deleted_at": now_iso(), "turn_count": len(session.get("turns") or []),
                        "files": files,
                    })
        return {"deleted": True, "id": session_id, "files": files}

    def list_archived_sessions(self, limit: int = 50) -> list:
        try:
            limit = min(max(int(limit), 1), 200)
        except (TypeError, ValueError):
            limit = 50
        times = self._archive_times()
        rows = []
        if not self.archive_dir.is_dir():
            return rows
        for folder in self.archive_dir.iterdir():
            if not folder.is_dir():
                continue
            path = folder / "session.json"
            if not path.is_file():
                continue
            try:
                session = read_json(path)
            except Exception:
                continue
            history = session.get("history") or []
            turns = session.get("turns") or []
            sid = session.get("id", folder.name)
            archived_at = times.get(sid, "")
            if not archived_at:
                try:
                    archived_at = _dt.datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
                except OSError:
                    archived_at = ""
            rows.append({
                "id": sid,
                "name": session.get("name") or self.default_name(turns),
                "created_at": session.get("created_at", ""),
                "updated_at": session.get("updated_at") or session.get("created_at", ""),
                "archived_at": archived_at,
                "turn_count": len(turns),
                "first_turn": (turns[0][:80] if turns else ""),
                "last": history[-1] if history else None,
            })
        rows.sort(key=lambda item: item.get("archived_at", ""), reverse=True)
        return rows[:limit]

    def session_detail(self, session_id: str) -> dict:
        session = self.load_session(session_id)
        folder = self._session_path(session_id)
        turns = sorted(
            [p for p in folder.iterdir() if p.is_dir() and p.name.startswith("turn-")],
            key=lambda p: p.name,
        )
        latest = None
        for turn_dir in turns:
            final = self._read_json_or_none(turn_dir / "final.json")
            if not final:
                continue
            retrieval = self._read_json_or_none(turn_dir / "retrieval.json") or {}
            run = self._read_json_or_none(turn_dir / "run.json") or {}
            candidates = self._enrich_candidates(retrieval.get("candidates") or [])
            history = session.get("history") or []
            latest = {
                "ok": True,
                "session_id": session_id,
                "name": session.get("name") or self.default_name(session.get("turns") or []),
                "turns": session.get("turns") or [],
                "turn": run.get("turn") or (history[-1].get("turn") if history else len(session.get("turns") or [])),
                "backend": run.get("backend", ""),
                "model": run.get("model", ""),
                "elapsed_ms": run.get("elapsed_ms", 0),
                "run_dir": self._rel(turn_dir),
                "card": final,
                "candidates": candidates,
                "validation": self._read_json_or_none(turn_dir / "validation.json") or [],
                "previous": history[-2] if len(history) > 1 else None,
                "history": history,
            }
        return {"session": session, "latest": latest}

    # ------------------------------------------------------------------
    # 分析
    # ------------------------------------------------------------------
    def analyze(self, session_id=None, turns=None, name: str = "") -> dict:
        """对既有会话分析时登记本进程 busy_sessions 并持有跨进程会话锁，避免分析中被归档/恢复/删除。"""
        tracked = session_id if isinstance(session_id, str) and session_id else None
        busy_guard = None
        if tracked:
            with self.lock:
                if tracked in self.busy_sessions:
                    raise ClientError(409, "该会话正在分析中，请等结果出来后再操作")
                self.busy_sessions.add(tracked)
            try:
                busy_guard = self._session_busy_guard(tracked, "该会话正在分析中，请等结果出来后再操作")
                busy_guard.__enter__()
            except BaseException:
                with self.lock:
                    self.busy_sessions.discard(tracked)
                raise
        try:
            return self._analyze(session_id, turns, name)
        finally:
            if busy_guard is not None:
                busy_guard.__exit__(None, None, None)
            if tracked:
                with self.lock:
                    self.busy_sessions.discard(tracked)

    def _analyze(self, session_id: str | None, turns, name: str = "") -> dict:
        if not isinstance(turns, list) or not turns:
            raise ClientError(400, "请至少输入一轮案情")
        cleaned = [str(turn).strip() for turn in turns]
        if any(not turn for turn in cleaned):
            raise ClientError(400, "案情轮次不能为空")
        if len(cleaned) > MAX_TURNS:
            raise ClientError(400, "最多支持 %d 轮" % MAX_TURNS)
        if any(len(turn) > MAX_TURN_CHARS for turn in cleaned):
            raise ClientError(400, "单轮案情不能超过 %d 字" % MAX_TURN_CHARS)

        if self.backend is None:
            raise BackendError(self._with_error_hint(self.backend_error or "模型后端未配置"))

        if session_id:
            session = self.load_session(session_id)
            old_turns = [str(turn) for turn in session.get("turns") or []]
            if cleaned[:len(old_turns)] != old_turns:
                raise ClientError(409, "补充事实必须保留前几轮原话；若要修改前文，请新开会话")
            if cleaned == old_turns:
                raise ClientError(400, "请先补充一条新事实，再更新结果卡")
            if name.strip():
                session["name"] = name.strip()[:80]
        else:
            session_id = self.new_session(name.strip() or self.default_name(cleaned))
            session = self.load_session(session_id)
            old_turns = []

        backend = self.backend
        if isinstance(backend, ReplayBackend):
            backend = ReplayBackend(replay_run_for_turns(cleaned))

        turn_no = len(cleaned)
        folder = self._session_path(session_id) / (
            "turn-%d-%s-%s" % (turn_no, _dt.datetime.now().strftime("%H%M%S"), secrets.token_hex(2))
        )

        started = time.time()
        error = None
        try:
            generate(cleaned, folder, backend.ask)
        except Exception as exc:  # 保留现场，交给界面展示
            error = self._with_error_hint(str(exc) or exc.__class__.__name__)
            if not isinstance(exc, (BackendError, ValueError, ClientError)):
                traceback.print_exc()
        elapsed_ms = int((time.time() - started) * 1000)

        final = self._read_json_or_none(folder / "final.json")
        retrieval = self._read_json_or_none(folder / "retrieval.json") or {}
        validation = self._read_json_or_none(folder / "validation.json") or []
        candidates = self._enrich_candidates(retrieval.get("candidates") or [])
        prompt_sha = self._prompt_sha()

        batch_note = self._read_json_or_none(folder / "批次说明.json") or {}
        batch_note.update({
            "batch": "m3-session",
            "session_id": session_id,
            "turn": turn_no,
            "model": backend.model_label,
            "channel": backend.channel,
            "elapsed_ms": elapsed_ms,
            "ok": error is None,
            "prompt_sha256": prompt_sha,
        })
        write_json(folder / "批次说明.json", batch_note)

        if error is None and final:
            summary = self._summary(final, candidates, turn_no)
            session["turns"] = cleaned
            session["history"] = (session.get("history") or []) + [summary]
            if not session.get("name"):
                session["name"] = self.default_name(cleaned)
            session["updated_at"] = now_iso()
            self.save_session(session)
            previous = session["history"][-2] if len(session["history"]) > 1 else None
            result = {
                "ok": True,
                "session_id": session_id,
                "name": session.get("name", ""),
                "turns": cleaned,
                "turn": turn_no,
                "backend": backend.channel,
                "model": backend.model_label,
                "elapsed_ms": elapsed_ms,
                "run_dir": self._rel(folder),
                "card": final,
                "candidates": candidates,
                "validation": [],
                "previous": previous,
                "history": session["history"],
                "prompt_sha256": prompt_sha,
            }
        else:
            raw = ""
            raw_path = folder / "card-raw.txt"
            if raw_path.is_file():
                raw = raw_path.read_text(encoding="utf-8-sig")
            result = {
                "ok": False,
                "session_id": session_id,
                "turns": cleaned,
                "turn": turn_no,
                "backend": backend.channel,
                "model": backend.model_label,
                "elapsed_ms": elapsed_ms,
                "run_dir": self._rel(folder),
                "error": error or "模型未产出完整结果卡",
                "validation": validation,
                "card_raw": raw[-12000:],
                "candidates": candidates,
                "prompt_sha256": prompt_sha,
            }
        write_json(folder / "run.json", result)
        return result

    @staticmethod
    def _with_error_hint(message: str) -> str:
        """给常见失败补一句使用者能照着做的提示；原始错误信息保留在前。"""
        message = str(message or "")
        if not message or "提示：" in message:
            return message
        hints = []
        lowered = message.lower()
        if ("鉴权失败" in message or "DEEPSEEK_API_KEY" in message or "api key" in lowered):
            hints.append("请检查项目根目录 .env 中的 DEEPSEEK_API_KEY 是否正确，"
                         "保存后重新双击 启动M3.bat。")
        if any(token in lowered for token in (
                "urlerror", "urlopen", "timed out", "timeout", "temporary failure",
                "name or service", "connection", "网络", "调用失败", "输出被截断")):
            hints.append("请检查网络连接后重试；已完成的会话仍保存在历史中。")
        if hints:
            return message + "\n提示：" + " ".join(hints)
        return message

    def _read_json_or_none(self, path: Path):
        if not path.is_file():
            return None
        try:
            return read_json(path)
        except Exception:
            return None

    def _enrich_candidates(self, candidates):
        result = []
        for index, cand in enumerate(candidates, 1):
            filename = str(cand.get("file") or "")
            title = cards.title_from_filename(filename)
            snippet = ""
            path = self.source_dir / filename
            if path.is_file():
                try:
                    raw = path.read_text(encoding="utf-8-sig", errors="replace")
                    title = cards.html_title(raw, filename)
                    snippet = cards.section_text(
                        raw, title, str(cand.get("section") or "").strip(), 360
                    )
                except Exception:
                    snippet = ""
            result.append({
                "rank": index,
                "file": filename,
                "section": str(cand.get("section") or ""),
                "url": str(cand.get("url") or self.file_url.get(filename) or ""),
                "title": title,
                "snippet": snippet,
                "aliases": cand.get("aliases") or [],
            })
        return result

    def _summary(self, card, candidates, turn_no):
        primary = card.get("primary") if isinstance(card, dict) else None
        picked = None
        if isinstance(primary, dict) and type(primary.get("rank")) is int:
            rank = primary["rank"]
            if 1 <= rank <= len(candidates):
                picked = candidates[rank - 1]
        return {
            "turn": turn_no,
            "state": card.get("state"),
            "issue": card.get("issue", ""),
            "primary": {
                "rank": primary.get("rank") if isinstance(primary, dict) else None,
                "file": picked.get("file") if picked else None,
                "title": picked.get("title") if picked else None,
                "section": picked.get("section") if picked else None,
                "quote": primary.get("quote") if isinstance(primary, dict) else None,
            } if isinstance(primary, dict) else None,
            "question": card.get("question", ""),
            "argument": card.get("argument", ""),
        }

    def _prompt_sha(self):
        return {
            "m2/flow.py": cards.sha256_file(ROOT / "m2/flow.py"),
            "prompts/结果卡.txt": cards.sha256_file(ROOT / "prompts/结果卡.txt"),
        }

    def _rel(self, path: Path) -> str:
        try:
            return path.relative_to(ROOT).as_posix()
        except ValueError:
            return str(path)

    # ------------------------------------------------------------------
    # 原文与健康
    # ------------------------------------------------------------------
    def source(self, filename: str, section: str = "", quote: str = "") -> dict:
        if not filename or Path(filename).is_absolute():
            raise ClientError(400, "原文路径不正确")
        path = (self.source_dir / filename).resolve()
        base = self.source_dir.resolve()
        try:
            path.relative_to(base)
        except ValueError:
            raise ClientError(400, "原文路径越界")
        if path.suffix.lower() not in (".html", ".htm") or not path.is_file():
            raise ClientError(404, "原文不存在")
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
        title = cards.html_title(raw, filename)
        try:
            text = cards.section_text(raw, title, section.strip(), 0)
        except ValueError as exc:
            raise ClientError(404, str(exc))
        clipped = len(text) > MAX_SOURCE_CHARS
        if clipped:
            text = text[:MAX_SOURCE_CHARS]
        return {
            "ok": True,
            "file": filename,
            "section": section,
            "title": title,
            "url": self.file_url.get(filename, ""),
            "text": text,
            "clipped": clipped,
            "quote": quote,
        }

    # ------------------------------------------------------------------
    # 案例库、收藏、上传、反馈、导出
    # ------------------------------------------------------------------
    def library_search(self, q: str = "", kind: str = "", year: str = "",
                       specialty: str = "", limit: int = 20, offset: int = 0) -> dict:
        result = self.library.search(q, kind, year, specialty, limit, offset)
        keys = self.favorite_keys()
        for item in result.get("items", []):
            item["favorite"] = self._favorite_key(item.get("file", ""), item.get("section", "")) in keys
        return result

    def library_stats(self) -> dict:
        stats = self.library.stats()
        stats["favorites"] = len(self._load_favorites().get("items", []))
        return stats

    def favorites_list(self) -> list:
        # 读取磁盘最新内容，避免两个实例同时运行时看到各自的旧缓存。
        items = list(self._load_favorites().get("items", []))
        items.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return items

    def extract_material(self, filename: str, data: bytes) -> dict:
        try:
            text = extract_text(filename, data)
        except ExtractError as exc:
            raise ClientError(400, str(exc))
        return {
            "ok": True,
            "filename": filename,
            "chars": len(text),
            "text": text,
        }

    def add_feedback(self, session_id: str, turn, rating: str, note: str = "") -> dict:
        rating = rating if rating in ("useful", "fix") else "useful"
        line = {
            "created_at": now_iso(),
            "session_id": session_id or "",
            "turn": turn,
            "rating": rating,
            "note": (note or "").strip()[:2000],
        }
        with self.store_lock:
            with self._store_guard():
                self.feedback_path.parent.mkdir(parents=True, exist_ok=True)
                with self.feedback_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(line, ensure_ascii=False) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
        return {"ok": True, "feedback": line}

    def feedback_count(self) -> int:
        if not self.feedback_path.is_file():
            return 0
        try:
            with self.feedback_path.open("r", encoding="utf-8") as handle:
                return sum(1 for _ in handle)
        except OSError:
            return 0

    def _export_payload(self, session_id: str, turn=None) -> dict:
        session = self.load_session(session_id)
        folder = self._session_path(session_id)
        turn_dirs = sorted(
            [p for p in folder.iterdir() if p.is_dir() and p.name.startswith("turn-")],
            key=lambda p: p.name,
        )
        chosen = None
        for turn_dir in turn_dirs:
            if not (turn_dir / "final.json").is_file():
                continue
            run = self._read_json_or_none(turn_dir / "run.json") or {}
            if turn not in (None, "") and str(run.get("turn", "")) != str(turn):
                continue
            chosen = (turn_dir, run)
        if chosen is None:
            raise ClientError(404, "没有可导出的完整结果卡")
        turn_dir, run = chosen
        final = self._read_json_or_none(turn_dir / "final.json")
        retrieval = self._read_json_or_none(turn_dir / "retrieval.json") or {}
        return {
            "ok": True,
            "session_id": session_id,
            "name": session.get("name") or self.default_name(session.get("turns") or []),
            "turns": session.get("turns") or [],
            "turn": run.get("turn", ""),
            "backend": run.get("backend", ""),
            "model": run.get("model", ""),
            "elapsed_ms": run.get("elapsed_ms", 0),
            "card": final,
            "candidates": self._enrich_candidates(retrieval.get("candidates") or []),
        }

    def export_file(self, session_id: str, turn=None, fmt: str = "docx"):
        payload = self._export_payload(session_id, turn)
        name = payload.get("name") or ("结果卡-" + session_id)
        if fmt == "md":
            content = card_to_markdown(payload).encode("utf-8")
            return safe_filename(name, ".md"), content, "text/markdown; charset=utf-8"
        if fmt == "docx":
            content = card_to_docx(payload)
            return safe_filename(name, ".docx"), content, (
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            )
        raise ClientError(400, "导出格式只支持 md 或 docx")

    def health(self) -> dict:
        scopes, scope_info = load_retrieval_scopes()
        return {
            "ok": True,
            "backend": self.backend.channel if self.backend else self.backend_name,
            "model": self.backend.model_label if self.backend else "未连接",
            "live": isinstance(self.backend, DeepSeekBackend),
            "key_configured": bool((self.api_key or os.environ.get("DEEPSEEK_API_KEY") or "").strip()),
            "backend_error": self.backend_error,
            "started_at": self.started_at,
            "prompt_sha256": self._prompt_sha(),
            "retrieval_scopes": scope_info,
            "source_dir": self._rel(self.source_dir),
            "sessions_dir": self._rel(self.sessions_dir),
            "archive_dir": self._rel(self.archive_dir),
            "archived_count": self.archived_count(),
            "library": self.library.stats(),
            "favorites_count": len(self._load_favorites().get("items", [])),
            "feedback_count": self.feedback_count(),
            "quality": self.quality,
            "examples": self.examples,
        }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "GDCaseM3/1.0"

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):
        sys.stdout.write("[%s] %s\n" % (_dt.datetime.now().strftime("%H:%M:%S"), fmt % args))
        sys.stdout.flush()

    def _send(self, status: int, body: bytes, content_type: str):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, message: str):
        # 出错时可能还没读完请求体（如超大上传、无效 JSON），关闭连接避免残留字节被当成下一个请求。
        self.close_connection = True
        self._json(status, {"ok": False, "error": message})

    def _content_length(self) -> int:
        try:
            return int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            raise ClientError(400, "请求长度不正确")

    def _read_json(self):
        length = self._content_length()
        if length <= 0:
            raise ClientError(400, "请求体为空")
        if length > MAX_BODY:
            raise ClientError(413, "请求体过大")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ClientError(400, "请求体不是有效 JSON")
        if not isinstance(data, dict):
            raise ClientError(400, "请求体必须是 JSON 对象")
        return data

    def do_HEAD(self):
        self.do_GET()

    def _download(self, filename: str, body: bytes, content_type: str):
        quoted = urllib.parse.quote(filename)
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quoted)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                self._serve_ui()
            elif path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
            elif path == "/api/health":
                self._json(200, self.app.health())
            elif path == "/api/quality":
                self._json(200, {"ok": True, **self.app.quality})
            elif path == "/api/examples":
                self._json(200, {"ok": True, "examples": self.app.examples})
            elif path == "/api/library/stats":
                self._json(200, {"ok": True, **self.app.library_stats()})
            elif path == "/api/library":
                result = self.app.library_search(
                    q=(query.get("q") or [""])[0],
                    kind=(query.get("kind") or [""])[0],
                    year=(query.get("year") or [""])[0],
                    specialty=(query.get("specialty") or [""])[0],
                    limit=query_int(query, "limit", 20),
                    offset=query_int(query, "offset", 0),
                )
                self._json(200, {"ok": True, **result})
            elif path == "/api/favorites":
                self._json(200, {"ok": True, "items": self.app.favorites_list(),
                                 "count": len(self.app.favorites_list())})
            elif path == "/api/sessions":
                limit = query_int(query, "limit", 50)
                archived = (query.get("archived") or [""])[0] in ("1", "true", "yes")
                items = (self.app.list_archived_sessions(limit) if archived
                         else self.app.list_sessions(limit))
                self._json(200, {"ok": True, "archived": archived, "items": items})
            elif path == "/api/export":
                session_id = (query.get("session_id") or [""])[0]
                turn = (query.get("turn") or [""])[0] or None
                fmt = (query.get("format") or ["docx"])[0]
                filename, content, content_type = self.app.export_file(session_id, turn, fmt)
                self._download(filename, content, content_type)
            elif path == "/api/source":
                filename = (query.get("file") or [""])[0]
                section = (query.get("section") or [""])[0]
                quote = (query.get("quote") or [""])[0]
                self._json(200, self.app.source(filename, section, quote))
            elif path.startswith("/api/session/"):
                session_id = path[len("/api/session/"):].strip("/")
                self._json(200, {"ok": True, **self.app.session_detail(session_id)})
            else:
                self._error(404, "未找到该地址")
        except ClientError as exc:
            self._error(exc.status, exc.message)
        except BackendError as exc:
            self._error(502, str(exc))
        except Exception as exc:
            traceback.print_exc()
            self._error(500, "服务端错误：%s" % exc)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if path == "/api/analyze":
                data = self._read_json()
                result = self.app.analyze(data.get("session_id"), data.get("turns"),
                                          data.get("name", ""))
                self._json(200, result)
            elif path == "/api/new":
                data = self._read_json() if self._content_length() > 0 else {}
                session_id = self.app.new_session(data.get("name", ""))
                self._json(200, {"ok": True, "session_id": session_id})
            elif path == "/api/favorites":
                data = self._read_json()
                result = self.app.toggle_favorite(
                    data.get("file", ""), data.get("section", ""),
                    data.get("title", ""), data.get("note", ""),
                )
                self._json(200, {"ok": True, **result})
            elif path == "/api/feedback":
                data = self._read_json()
                result = self.app.add_feedback(
                    data.get("session_id", ""), data.get("turn"),
                    data.get("rating", "useful"), data.get("note", ""),
                )
                self._json(200, result)
            elif path == "/api/extract":
                filename = (query.get("name") or [""])[0]
                length = self._content_length()
                if length <= 0:
                    raise ClientError(400, "文件为空")
                if length > MAX_UPLOAD:
                    raise ClientError(413, "文件超过 10 MB")
                data = self.rfile.read(length)
                self._json(200, self.app.extract_material(filename, data))
            elif path.startswith("/api/session/") and path.endswith(("/archive", "/restore", "/delete")):
                action = path.rsplit("/", 1)[-1]
                session_id = path[len("/api/session/"):-(len(action) + 1)].strip("/")
                if action == "archive":
                    if self._content_length() > 0:
                        self._read_json()
                    result = self.app.archive_session(session_id)
                elif action == "restore":
                    if self._content_length() > 0:
                        self._read_json()
                    result = self.app.restore_session(session_id)
                else:
                    data = self._read_json() if self._content_length() > 0 else {}
                    result = self.app.delete_archived_session(session_id, data.get("confirm", ""))
                self._json(200, {"ok": True, **result})
            elif path.startswith("/api/session/") and path.endswith("/rename"):
                session_id = path[len("/api/session/"):-len("/rename")].strip("/")
                data = self._read_json()
                session = self.app.rename_session(session_id, data.get("name", ""))
                self._json(200, {"ok": True, "session": session})
            else:
                self._error(404, "未找到该地址")
        except ClientError as exc:
            self._error(exc.status, exc.message)
        except BackendError as exc:
            self._error(502, str(exc))
        except Exception as exc:
            traceback.print_exc()
            self._error(500, "服务端错误：%s" % exc)

    def _serve_ui(self):
        if not UI_PATH.is_file():
            self._error(500, "界面文件缺失：m3/ui.html")
            return
        body = UI_PATH.read_bytes()
        self._send(200, body, "text/html; charset=utf-8")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


DEFAULT_PORT_TRIES = 10


def port_is_listening(host: str, port: int, timeout: float = 0.35) -> bool:
    """探测该端口是否已有服务在监听。

    用连接探测而不是依赖绑定失败：TIME_WAIT 残留不会被误判为占用；Windows 上
    SO_REUSEADDR 可能允许重复绑定同一端口，先探测可以避免两个实例抢同一端口。
    """
    probe_host = host if host not in ("0.0.0.0", "::", "") else "127.0.0.1"
    try:
        with socket.create_connection((probe_host, port), timeout=timeout):
            return True
    except OSError:
        return False


def bind_server(host: str, start_port: int, tries: int = DEFAULT_PORT_TRIES):
    """从 start_port 起寻找可用端口并绑定；被占用则依次尝试后续端口。

    返回 (server, actual_port)。所有尝试均失败时抛出最后一条 OSError。
    """
    tries = max(1, int(tries))
    last_error = None
    for offset in range(tries):
        port = start_port + offset
        if port_is_listening(host, port):
            last_error = OSError("端口 %d 已被占用（已有程序在监听）" % port)
            continue
        try:
            return Server((host, port), Handler), port
        except OSError as exc:
            last_error = exc
            continue
    raise OSError("端口 %d–%d 均不可用：%s" % (start_port, start_port + tries - 1, last_error))


def check_backend(app: App) -> int:
    if app.backend is None:
        print("后端不可用：" + (app.backend_error or "未知原因"))
        return 1
    if isinstance(app.backend, ReplayBackend):
        print("回放后端可读；示例数：%d" % len(app.examples))
        return 0
    print("正在检查 DeepSeek API：%s" % app.backend.model_label)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        try:
            result = app.backend.ask(folder, "health", '只返回 JSON：{"state":"ok"}')
            print("API 可用，返回：%s" % json.dumps(result, ensure_ascii=False))
            return 0
        except Exception as exc:
            print("API 检查失败：%s" % exc)
            return 2


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="广东造价争议案例助手 M3 本地网页服务")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机")
    parser.add_argument("--port", type=int, default=8765, help="监听端口，默认 8765")
    parser.add_argument("--backend", choices=("auto", "deepseek", "replay"), default="auto",
                        help="auto：有 DEEPSEEK_API_KEY 时实时，否则回放；也可强制 deepseek/replay")
    parser.add_argument("--model", default=os.environ.get("DEEPSEEK_MODEL") or "deepseek-chat")
    parser.add_argument("--base-url", default=os.environ.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com")
    parser.add_argument("--api-key", default=None, help="不建议在命令行传；优先用环境变量 DEEPSEEK_API_KEY")
    parser.add_argument("--timeout", type=int, default=240, help="单次模型调用超时秒数")
    parser.add_argument("--open", action="store_true", help="启动后打开浏览器")
    parser.add_argument("--check", action="store_true", help="只检查后端连通性，不启动服务")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    app = App(args.backend, api_key=args.api_key, base_url=args.base_url,
              model=args.model, timeout=args.timeout)
    if args.check:
        return check_backend(app)
    try:
        server, actual_port = bind_server(args.host, args.port)
    except OSError as exc:
        print("=" * 64)
        print("启动失败：%s 的端口 %d–%d 均无法监听（%s）" % (
            args.host, args.port, args.port + DEFAULT_PORT_TRIES - 1, exc))
        print("请关闭占用端口的程序后重试，或换一个起始端口：")
        print("  python -m m3.server --port 9000")
        print("=" * 64)
        return 1
    server.app = app
    url = "http://%s:%d/" % ("127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host, actual_port)
    print("=" * 64)
    print("广东造价争议案例助手 · M3 原型")
    if actual_port != args.port:
        print("端口提示：%d 已被占用（可能已打开过一个助手窗口，或端口被其他程序占用）。" % args.port)
        print("          已自动改用 %d，请使用下方地址；若旧窗口还开着，也可以直接用旧窗口。" % actual_port)
    print("地址：%s" % url)
    print("后端：%s" % (app.backend.channel if app.backend else "未连接（%s）" % app.backend_error))
    print("模型：%s" % (app.backend.model_label if app.backend else "未连接"))
    print("提示：%s" % app._prompt_sha()["prompts/结果卡.txt"][:16])
    print("回放示例：%s" % "、".join(item["id"] for item in app.examples))
    print("按 Ctrl+C 停止。")
    print("=" * 64)
    if args.open:
        def _open_browser():
            try:
                webbrowser.open(url)
            except Exception:
                print("浏览器未能自动打开，请手动访问：%s" % url)
        threading.Timer(0.8, _open_browser).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
