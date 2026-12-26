"""M3 本地服务与模型后端的离线测试。

运行：
    python -B -m unittest m3.test_m3 -v

DeepSeek 客户端用本机 mock HTTP 服务验证请求与解析；真实 API 需要
DEEPSEEK_API_KEY，不在单元测试中调用。回放集成测试使用 gate-v2 原答。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import m3.server as srv
from m3.filelock import FileLock, LockBusy
from m2 import cards
from m2.flow import station_opinions
from m3.backends import (
    BackendError,
    DeepSeekBackend,
    LIVE_CARD_SUFFIX,
    ReplayBackend,
    load_env_file,
    replay_run_for_turns,
    sanitize_optional_refs,
)


class _MockAPIHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.last_request = json.loads(body.decode("utf-8"))
        if self.server.mode == "401":
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"invalid key"}}')
            return
        content = json.dumps({"state": "ok", "echo": "mock"}, ensure_ascii=False)
        payload = {
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        }
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class _MockServer(ThreadingHTTPServer):
    daemon_threads = True


class DeepSeekClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _MockServer(("127.0.0.1", 0), _MockAPIHandler)
        cls.server.mode = "ok"
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_ask_parses_json_and_records_prompt(self):
        self.server.mode = "ok"
        backend = DeepSeekBackend(api_key="test-key", base_url="http://127.0.0.1:%d" % self.port)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            result = backend.ask(folder, "facts", "只返回 JSON")
            self.assertEqual(result["state"], "ok")
            prompt = (folder / "facts.txt").read_text(encoding="utf-8")
            self.assertTrue(prompt.startswith("请直接完成以下只读文本判断"))
            self.assertEqual(json.loads((folder / "facts-raw.txt").read_text(encoding="utf-8"))["echo"], "mock")
        sent = self.server.last_request
        self.assertEqual(sent["model"], "deepseek-chat")
        self.assertEqual(sent["messages"][0]["role"], "user")

    def test_401_is_reported(self):
        self.server.mode = "401"
        backend = DeepSeekBackend(api_key="bad-key", base_url="http://127.0.0.1:%d" % self.port)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(BackendError) as ctx:
                backend.ask(Path(tmp), "facts", "只返回 JSON")
            self.assertIn("鉴权失败", str(ctx.exception))
        self.server.mode = "ok"

    def test_live_card_suffix_only_on_card_stage(self):
        self.server.mode = "ok"
        backend = DeepSeekBackend(api_key="test-key", base_url="http://127.0.0.1:%d" % self.port)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            backend.ask(folder, "facts", "只返回 JSON")
            self.assertNotIn(LIVE_CARD_SUFFIX, (folder / "facts.txt").read_text(encoding="utf-8"))
            backend.ask(folder, "card", "只返回 JSON")
            self.assertIn(LIVE_CARD_SUFFIX, (folder / "card.txt").read_text(encoding="utf-8"))


class EnvFileTests(unittest.TestCase):
    def test_load_env_file_and_do_not_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                "# comment\nDEEPSEEK_API_KEY=test-from-file\n"
                "DEEPSEEK_BASE_URL='http://example.test'\n",
                encoding="utf-8",
            )
            old_key = os.environ.get("DEEPSEEK_API_KEY")
            old_base = os.environ.get("DEEPSEEK_BASE_URL")
            try:
                os.environ.pop("DEEPSEEK_API_KEY", None)
                os.environ.pop("DEEPSEEK_BASE_URL", None)
                load_env_file(path)
                self.assertEqual(os.environ["DEEPSEEK_API_KEY"], "test-from-file")
                self.assertEqual(os.environ["DEEPSEEK_BASE_URL"], "http://example.test")
                os.environ["DEEPSEEK_API_KEY"] = "already-set"
                load_env_file(path)
                self.assertEqual(os.environ["DEEPSEEK_API_KEY"], "already-set")
            finally:
                if old_key is None:
                    os.environ.pop("DEEPSEEK_API_KEY", None)
                else:
                    os.environ["DEEPSEEK_API_KEY"] = old_key
                if old_base is None:
                    os.environ.pop("DEEPSEEK_BASE_URL", None)
                else:
                    os.environ["DEEPSEEK_BASE_URL"] = old_base


class ReplayTests(unittest.TestCase):
    def test_q02_and_q07_map_to_gate_v2(self):
        questions = json.loads((srv.ROOT / "验收/questions.json").read_text(encoding="utf-8-sig"))
        by_id = {q["id"]: q for q in questions}
        self.assertEqual(replay_run_for_turns(by_id["Q02"]["turns"]).name, "Q02-1")
        self.assertEqual(replay_run_for_turns(by_id["Q07"]["turns"]).name, "Q07-1")

    def test_replay_unknown_input_is_clear(self):
        with self.assertRaises(BackendError) as ctx:
            replay_run_for_turns(["这是一条不在题库里的争议"])
        self.assertIn("回放模式只支持", str(ctx.exception))


class LiveGuardTests(unittest.TestCase):
    def test_counter_object_is_reshaped_to_prose_and_source(self):
        prompt = (srv.ROOT / "runs/m2/gate-v2/Q02-1/card.txt").read_text(encoding="utf-8")
        visible = cards.visible_from_prompt(prompt)
        rank, text = next(iter(visible.items()))
        quote = station_opinions(text)[0]
        card = {
            "state": "matched",
            "counter": {"rank": rank, "quote": quote},
            "counter_source": None,
        }
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            fixed = sanitize_optional_refs(card, prompt, folder)
            repaired = json.loads((folder / "card-repaired.json").read_text(encoding="utf-8"))
        self.assertIsInstance(fixed["counter"], str)
        self.assertTrue(fixed["counter"].startswith("审核方可能反驳："))
        self.assertEqual(fixed["counter_source"]["rank"], rank)
        self.assertEqual(fixed["counter_source"]["quote"], quote)
        self.assertEqual(repaired["actions"][0]["field"], "counter")
        self.assertEqual(repaired["actions"][0]["action"], "reshape")


class ResolveSourceDirTests(unittest.TestCase):
    def test_falls_back_when_recorded_source_dir_inaccessible(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            default = root / cards.DEFAULT_HTML_SUBDIR
            default.mkdir(parents=True)
            retrieval = {"source_dir": "/nonexistent/other-machine/正文HTML"}
            real_is_dir = Path.is_dir

            def fake_is_dir(self):
                if str(self).startswith("/nonexistent"):
                    raise PermissionError("denied")
                return real_is_dir(self)

            with mock.patch.object(Path, "is_dir", fake_is_dir):
                got = cards.resolve_source_dir(root, retrieval)
            self.assertEqual(got, default)

    def test_missing_recorded_source_dir_uses_project_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            default = root / cards.DEFAULT_HTML_SUBDIR
            default.mkdir(parents=True)
            got = cards.resolve_source_dir(root, {"source_dir": "D:/旧电脑/正文HTML"})
            self.assertEqual(got, default)


class HelperTests(unittest.TestCase):
    def test_error_hint_mapping(self):
        auth = srv.App._with_error_hint("DeepSeek API 鉴权失败（HTTP 401）：invalid key")
        self.assertIn("提示：", auth)
        self.assertIn("DEEPSEEK_API_KEY", auth)
        self.assertIn("启动M3.bat", auth)
        network = srv.App._with_error_hint("DeepSeek API 调用失败：<urlopen error timed out>")
        self.assertIn("网络", network)
        self.assertEqual(srv.App._with_error_hint("普通错误"), "普通错误")
        missing = srv.App._with_error_hint("未设置 DEEPSEEK_API_KEY。请在本机设置环境变量后重启服务")
        self.assertIn("提示：", missing)

    def test_main_reports_port_failure_without_traceback(self):
        with mock.patch.object(srv, "Server", side_effect=OSError("Address already in use")):
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = srv.main(["--backend", "replay", "--port", "8765"])
        out = buffer.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("启动失败", out)
        self.assertIn("无法监听", out)
        self.assertNotIn("Traceback", out)

    def test_port_probe_and_bind_server_skips_occupied(self):
        dummy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        dummy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        dummy.bind(("127.0.0.1", 0))
        # 端口探测会建立多个短暂连接但不 accept；backlog=1 在 Windows 上会
        # 被第一次探测填满，使下一次探测超时并误判为空闲。与 HTTPServer
        # 默认 request_queue_size 保持一致，给这些探测连接留出队列空间。
        dummy.listen(5)
        busy_port = dummy.getsockname()[1]
        try:
            if busy_port > 65500:
                self.skipTest("ephemeral port too high for next-port test")
            self.assertTrue(srv.port_is_listening("127.0.0.1", busy_port))
            server, actual = srv.bind_server("127.0.0.1", busy_port, tries=20)
            try:
                self.assertGreater(actual, busy_port)
                self.assertEqual(server.server_address[1], actual)
            finally:
                server.server_close()
        finally:
            dummy.close()

    def test_bind_server_raises_when_all_bind_fail(self):
        with mock.patch.object(srv, "port_is_listening", return_value=False), \
                mock.patch.object(srv, "Server", side_effect=OSError("in use")):
            with self.assertRaises(OSError):
                srv.bind_server("127.0.0.1", 8765, tries=3)

    def test_main_prints_actual_port_when_switched(self):
        class FakeServer:
            def __init__(self):
                self.closed = False

            def serve_forever(self):
                raise KeyboardInterrupt()

            def server_close(self):
                self.closed = True

        fake = FakeServer()
        buffer = io.StringIO()
        with mock.patch.object(srv, "bind_server", return_value=(fake, 8767)):
            with contextlib.redirect_stdout(buffer):
                code = srv.main(["--backend", "replay", "--port", "8765"])
        out = buffer.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("已被占用", out)
        self.assertIn("8767", out)
        self.assertIn("http://127.0.0.1:8767/", out)
        self.assertTrue(fake.closed)


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.original_paths = (srv.SESSIONS_DIR, srv.SESSIONS_ARCHIVE_DIR, srv.FAVORITES_PATH, srv.FEEDBACK_PATH)
        srv.SESSIONS_DIR = Path(cls.tmp.name) / "sessions"
        srv.SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        srv.SESSIONS_ARCHIVE_DIR = Path(cls.tmp.name) / "sessions-archive"
        srv.FAVORITES_PATH = Path(cls.tmp.name) / "favorites.json"
        srv.FEEDBACK_PATH = Path(cls.tmp.name) / "feedback.jsonl"
        cls.app = srv.App("replay")
        cls.server = srv.Server(("127.0.0.1", 0), srv.Handler)
        cls.server.app = cls.app
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        srv.SESSIONS_DIR, srv.SESSIONS_ARCHIVE_DIR, srv.FAVORITES_PATH, srv.FEEDBACK_PATH = cls.original_paths
        cls.tmp.cleanup()

    def _url(self, path):
        return "http://127.0.0.1:%d%s" % (self.port, path)

    @staticmethod
    def _q(qid):
        questions = json.loads((srv.ROOT / "验收/questions.json").read_text(encoding="utf-8-sig"))
        return {q["id"]: q for q in questions}[qid]

    def _get_error(self, path):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self._url(path), timeout=30)
        return ctx.exception.code, json.loads(ctx.exception.read().decode("utf-8"))

    def _post_error(self, path, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(self._url(path), data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(request, timeout=60)
        return ctx.exception.code, json.loads(ctx.exception.read().decode("utf-8"))

    def _get(self, path):
        with urllib.request.urlopen(self._url(path), timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))

    def _post(self, path, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(self._url(path), data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.loads(response.read().decode("utf-8"))

    def _get_raw(self, path):
        with urllib.request.urlopen(self._url(path), timeout=30) as response:
            return response.read(), dict(response.headers)

    def _post_bytes(self, path, data, content_type="application/octet-stream"):
        request = urllib.request.Request(self._url(path), data=data, method="POST",
                                         headers={"Content-Type": content_type})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))

    def test_health_and_quality(self):
        health = self._get("/api/health")
        self.assertTrue(health["ok"])
        self.assertFalse(health["live"])
        self.assertEqual(health["quality"]["gate"]["batch"], "gate-v2")
        quality = self._get("/api/quality")
        self.assertEqual(quality["gate"]["criteria"][0]["passed"], 12)

    def test_q02_then_q07_and_source(self):
        questions = json.loads((srv.ROOT / "验收/questions.json").read_text(encoding="utf-8-sig"))
        by_id = {q["id"]: q for q in questions}
        first = self._post("/api/analyze", {"turns": by_id["Q02"]["turns"]})
        self.assertTrue(first["ok"], first.get("error"))
        self.assertEqual(first["card"]["state"], "matched")
        self.assertEqual(first["card"]["primary"]["rank"], 1)
        self.assertIn("为什么提出改用B场", first["card"]["question"])

        second = self._post("/api/analyze", {
            "session_id": first["session_id"],
            "turns": by_id["Q07"]["turns"],
        })
        self.assertTrue(second["ok"], second.get("error"))
        self.assertEqual(second["card"]["primary"]["rank"], 5)
        self.assertIn("6月12日", second["card"]["question"])
        self.assertEqual(second["previous"]["primary"]["rank"], 1)

        candidate = second["candidates"][4]
        quote = second["card"]["primary"]["quote"]
        source = self._get("/api/source?" + urllib.parse.urlencode({
            "file": candidate["file"], "section": candidate["section"], "quote": quote,
        }))
        self.assertTrue(source["ok"])
        self.assertIn(quote, source["text"])

    def test_source_traversal_is_rejected(self):
        with self.assertRaises(srv.ClientError) as ctx:
            self.app.source("../README.md")
        self.assertEqual(ctx.exception.status, 400)

    def test_session_prefix_must_be_preserved(self):
        first = self._post("/api/analyze", {
            "turns": ["原计划土方运到A场，实际运到更远的B场，我方申报增加的运费，审核以投标时运距综合考虑为由核减。会议纪要记载，施工单位提出使用B场，与会各方同意。"],
        })
        with self.assertRaises(srv.ClientError) as ctx:
            self.app.analyze(first["session_id"], ["被改写的旧轮次", "补充"])
        self.assertEqual(ctx.exception.status, 409)

    def test_library_stats_search_filters_and_bad_paging(self):
        stats = self._get("/api/library/stats")
        self.assertEqual(stats["total"], 1401)
        self.assertEqual(stats["files"], 1091)

        found = self._get("/api/library?" + urllib.parse.urlencode({"q": "土方运距", "limit": 5}))
        self.assertEqual(found["total"], 48)
        self.assertEqual(len(found["items"]), 5)
        self.assertTrue(found["has_more"])
        self.assertTrue(found["items"][0]["title"])

        filtered = self._get("/api/library?" + urllib.parse.urlencode({
            "kind": "复函", "year": "2025", "limit": 3,
        }))
        self.assertEqual(filtered["total"], 186)
        self.assertTrue(all(item["kind"] == "复函" for item in filtered["items"]))
        self.assertTrue(all(item["year"] == "2025" for item in filtered["items"]))

        bad = self._get("/api/library?limit=x&offset=-8")
        self.assertTrue(bad["ok"])
        self.assertEqual(bad["limit"], 20)
        self.assertEqual(bad["offset"], 0)

    def test_favorites_toggle_and_persist(self):
        item = self._get("/api/library?limit=1")["items"][0]
        payload = {"file": item["file"], "section": item["section"], "title": item["title"]}
        first = self._post("/api/favorites", payload)
        self.assertTrue(first["ok"])
        self.assertTrue(first["favorite"])
        self.assertEqual(len(first["items"]), 1)
        listed = self._get("/api/favorites")
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["items"][0]["title"], item["title"])

        second = self._post("/api/favorites", payload)
        self.assertFalse(second["favorite"])
        self.assertEqual(len(second["items"]), 0)
        self.assertEqual(self._get("/api/favorites")["count"], 0)

    def test_extract_txt_and_docx(self):
        text = "上传测试材料：原计划土方运至A场，实际运至B场。"
        got = self._post_bytes("/api/extract?name=case.txt", text.encode("utf-8"), "text/plain")
        self.assertTrue(got["ok"])
        self.assertEqual(got["text"], text)

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                "word/document.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>第一段</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>第二段</w:t></w:r></w:p></w:body></w:document>",
            )
        got = self._post_bytes("/api/extract?name=case.docx", buffer.getvalue(),
                               "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        self.assertTrue(got["ok"])
        self.assertEqual(got["text"], "第一段\n第二段")

    def test_export_markdown_and_docx(self):
        questions = json.loads((srv.ROOT / "验收/questions.json").read_text(encoding="utf-8-sig"))
        by_id = {q["id"]: q for q in questions}
        result = self._post("/api/analyze", {"turns": by_id["Q02"]["turns"], "name": "导出测试"})
        self.assertTrue(result["ok"], result.get("error"))
        session_id = result["session_id"]

        raw, headers = self._get_raw("/api/export?" + urllib.parse.urlencode({
            "session_id": session_id, "format": "md",
        }))
        markdown = raw.decode("utf-8")
        self.assertTrue(markdown.startswith("# 广东造价争议案例助手 · 结果卡"))
        self.assertIn("首选参照", markdown)
        self.assertIn("attachment", headers.get("Content-Disposition", ""))

        raw, _headers = self._get_raw("/api/export?" + urllib.parse.urlencode({
            "session_id": session_id, "format": "docx",
        }))
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
            self.assertIn("word/document.xml", names)
            document = archive.read("word/document.xml").decode("utf-8")
        self.assertIn("广东造价争议案例助手", document)
        self.assertIn("省站为什么这样判断", document)
        self.assertIn("<w:keepNext/>", document)
        cond_para = [chunk for chunk in document.split("<w:p>") if "成立条件：" in chunk][0]
        self.assertEqual(cond_para.count("<w:b/>"), 1)

    def test_feedback_appends_jsonl(self):
        result = self._post("/api/feedback", {
            "session_id": "test-session", "turn": 1, "rating": "useful", "note": "测试反馈",
        })
        self.assertTrue(result["ok"])
        lines = srv.FEEDBACK_PATH.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        saved = json.loads(lines[0])
        self.assertEqual(saved["session_id"], "test-session")
        self.assertEqual(saved["rating"], "useful")

    def test_session_rename_and_detail(self):
        by_id = {q["id"]: q for q in json.loads(
            (srv.ROOT / "验收/questions.json").read_text(encoding="utf-8-sig"))}
        result = self._post("/api/analyze", {"turns": by_id["Q02"]["turns"], "name": "改名前"})
        session_id = result["session_id"]
        renamed = self._post("/api/session/%s/rename" % session_id, {"name": "改名后"})
        self.assertEqual(renamed["session"]["name"], "改名后")
        detail = self._get("/api/session/%s" % session_id)
        self.assertEqual(detail["session"]["name"], "改名后")
        self.assertEqual(detail["session"]["turns"], by_id["Q02"]["turns"])
        self.assertEqual(detail["latest"]["card"]["primary"]["rank"], 1)

    def test_missing_backend_error_has_hint(self):
        original_backend, original_error = self.app.backend, self.app.backend_error
        self.app.backend = None
        self.app.backend_error = "未设置 DEEPSEEK_API_KEY。请在本机设置环境变量后重启服务"
        try:
            status, body = self._post_error("/api/analyze", {"turns": self._q("Q02")["turns"]})
        finally:
            self.app.backend, self.app.backend_error = original_backend, original_error
        self.assertEqual(status, 502)
        self.assertIn("未设置 DEEPSEEK_API_KEY", body["error"])
        self.assertIn("提示：", body["error"])
        self.assertIn("启动M3.bat", body["error"])

    def test_failed_update_keeps_previous_result(self):
        first = self._post("/api/analyze", {"turns": self._q("Q02")["turns"]})
        with mock.patch.object(srv, "replay_run_for_turns",
                               return_value=srv.ROOT / "runs/m2/gate-v2/Q02-1"), \
                mock.patch.object(srv, "generate", side_effect=ValueError("模拟模型失败")):
            bad = self._post("/api/analyze", {
                "session_id": first["session_id"],
                "turns": first["turns"] + ["补充一条新事实"],
            })
        self.assertFalse(bad["ok"])
        self.assertIn("模拟模型失败", bad["error"])
        detail = self._get("/api/session/%s" % first["session_id"])
        self.assertEqual(detail["latest"]["card"]["primary"]["rank"], 1)
        self.assertEqual(detail["session"]["turns"], first["turns"])
        row = [item for item in self._get("/api/sessions")["items"]
               if item["id"] == first["session_id"]][0]
        self.assertEqual(row["turn_count"], 1)

    def test_corrupt_session_is_reported_clearly(self):
        folder = srv.SESSIONS_DIR / "20260101-000000-corrupt"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "session.json").write_text("{not valid json", encoding="utf-8")
        try:
            listing = self._get("/api/sessions")
            self.assertTrue(listing["ok"])
            self.assertNotIn("20260101-000000-corrupt", [item["id"] for item in listing["items"]])
            status, body = self._get_error("/api/session/20260101-000000-corrupt")
            self.assertEqual(status, 500)
            self.assertIn("会话文件损坏", body["error"])
        finally:
            (folder / "session.json").unlink(missing_ok=True)
            folder.rmdir()


    def test_archive_hides_session_and_restore_brings_it_back(self):
        first = self._post("/api/analyze", {"turns": self._q("Q02")["turns"]})
        sid = first["session_id"]
        archived = self._post("/api/session/%s/archive" % sid, {})
        self.assertTrue(archived["ok"])
        self.assertTrue(archived.get("archived"))
        active_ids = [item["id"] for item in self._get("/api/sessions")["items"]]
        self.assertNotIn(sid, active_ids)
        archived_items = self._get("/api/sessions?archived=1")["items"]
        row = [item for item in archived_items if item["id"] == sid][0]
        self.assertEqual(row["turn_count"], 1)
        self.assertTrue(row.get("archived_at"))
        status, body = self._get_error("/api/session/%s" % sid)
        self.assertEqual(status, 404)
        status, body = self._get_error("/api/export?" + urllib.parse.urlencode(
            {"session_id": sid, "turn": 1, "format": "md"}))
        self.assertEqual(status, 404)
        self.assertFalse((srv.SESSIONS_DIR / sid).exists())
        self.assertTrue((srv.SESSIONS_ARCHIVE_DIR / sid / "session.json").is_file())
        log_lines = (srv.SESSIONS_ARCHIVE_DIR / "index.jsonl").read_text(encoding="utf-8").splitlines()
        record = json.loads(log_lines[-1])
        self.assertEqual(record["action"], "archive")
        self.assertEqual(record["id"], sid)
        self.assertEqual(record["turn_count"], 1)

        restored = self._post("/api/session/%s/restore" % sid, {})
        self.assertTrue(restored["ok"])
        self.assertTrue(restored.get("restored"))
        detail = self._get("/api/session/%s" % sid)
        self.assertEqual(detail["latest"]["card"]["primary"]["rank"], 1)
        raw, headers = self._get_raw("/api/export?" + urllib.parse.urlencode(
            {"session_id": sid, "turn": 1, "format": "md"}))
        self.assertIn("首选参照".encode("utf-8"), raw)
        self.assertIn(sid, [item["id"] for item in self._get("/api/sessions")["items"]])
        self.assertNotIn(sid, [item["id"] for item in self._get("/api/sessions?archived=1")["items"]])
        self.assertEqual(json.loads(
            (srv.SESSIONS_ARCHIVE_DIR / "index.jsonl").read_text(encoding="utf-8").splitlines()[-1]
        )["action"], "restore")
        status, body = self._post_error("/api/session/%s/restore" % sid, {})
        self.assertEqual(status, 404)

    def test_permanent_delete_requires_archived_and_double_confirm(self):
        first = self._post("/api/analyze", {"turns": self._q("Q02")["turns"]})
        sid = first["session_id"]
        status, body = self._post_error("/api/session/%s/delete" % sid, {"confirm": "永久删除"})
        self.assertEqual(status, 404)
        self.assertIn("只对已归档会话开放", body["error"])
        self._post("/api/session/%s/archive" % sid, {})
        status, body = self._post_error("/api/session/%s/delete" % sid, {"confirm": "删除"})
        self.assertEqual(status, 400)
        self.assertIn("二次确认", body["error"])
        self.assertTrue((srv.SESSIONS_ARCHIVE_DIR / sid).is_dir())
        deleted = self._post("/api/session/%s/delete" % sid, {"confirm": "永久删除"})
        self.assertTrue(deleted["ok"])
        self.assertTrue(deleted.get("deleted"))
        self.assertGreaterEqual(deleted.get("files", 0), 2)
        self.assertFalse((srv.SESSIONS_ARCHIVE_DIR / sid).exists())
        self.assertNotIn(sid, [item["id"] for item in self._get("/api/sessions?archived=1")["items"]])
        status, body = self._post_error("/api/session/%s/restore" % sid, {})
        self.assertEqual(status, 404)
        record = json.loads(
            (srv.SESSIONS_ARCHIVE_DIR / "index.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(record["action"], "delete")
        self.assertEqual(record["id"], sid)

    def test_archive_rejects_bad_id_and_busy_session(self):
        status, body = self._post_error("/api/session/abc/archive", {})
        self.assertEqual(status, 400)
        self.assertIn("格式不正确", body["error"])
        first = self._post("/api/analyze", {"turns": self._q("Q02")["turns"]})
        sid = first["session_id"]
        with self.app.lock:
            self.app.busy_sessions.add(sid)
        try:
            status, body = self._post_error("/api/session/%s/archive" % sid, {})
        finally:
            with self.app.lock:
                self.app.busy_sessions.discard(sid)
        self.assertEqual(status, 409)
        self.assertIn("正在分析中", body["error"])
        ok = self._post("/api/session/%s/archive" % sid, {})
        self.assertTrue(ok["ok"])
        health = self._get("/api/health")
        self.assertGreaterEqual(health.get("archived_count", 0), 1)
        self._post("/api/session/%s/restore" % sid, {})


class CrossInstanceConcurrencyTests(unittest.TestCase):
    """两个 App 实例共享同一数据目录时的并发安全（跨进程文件锁 + 原子写）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._saved = (srv.SESSIONS_DIR, srv.SESSIONS_ARCHIVE_DIR, srv.FAVORITES_PATH, srv.FEEDBACK_PATH)
        base = Path(self._tmp.name)
        srv.SESSIONS_DIR = base / "sessions"
        srv.SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        srv.SESSIONS_ARCHIVE_DIR = base / "sessions-archive"
        srv.FAVORITES_PATH = base / "favorites.json"
        srv.FEEDBACK_PATH = base / "feedback.jsonl"
        self.base = base
        self.app_a = srv.App("replay")
        self.app_b = srv.App("replay")

    def tearDown(self):
        srv.SESSIONS_DIR, srv.SESSIONS_ARCHIVE_DIR, srv.FAVORITES_PATH, srv.FEEDBACK_PATH = self._saved
        self._tmp.cleanup()

    def _make_session(self, sid, name="并发测试会话"):
        folder = srv.SESSIONS_DIR / sid
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "session.json").write_text(json.dumps({
            "id": sid, "name": name, "created_at": srv.now_iso(), "updated_at": srv.now_iso(),
            "turns": ["并发测试原话"], "history": [],
        }, ensure_ascii=False), encoding="utf-8")
        return sid

    @staticmethod
    def _run_both(fn_a, fn_b):
        barrier = threading.Barrier(2)
        results, errors = [None, None], [None, None]

        def run(idx, fn):
            try:
                barrier.wait(timeout=5)
                results[idx] = fn()
            except Exception as exc:  # noqa: BLE001 - 测试记录异常类型与状态
                errors[idx] = exc

        threads = [threading.Thread(target=run, args=(0, fn_a)), threading.Thread(target=run, args=(1, fn_b))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        return results, errors

    def test_file_lock_blocks_second_holder_and_releases(self):
        path = self.base / "probe.lock"
        first = FileLock(path, timeout=1.0)
        first.acquire()
        second = FileLock(path, timeout=0.1)
        with self.assertRaises(LockBusy):
            second.acquire()
        first.release()
        second.acquire()
        second.release()

    def test_two_instances_favorites_merge_without_lost_update(self):
        errors = []

        def worker(app, prefix, count, on):
            try:
                for i in range(count):
                    app.toggle_favorite("%s-%02d.html" % (prefix, i), "sec", "标题-%s-%02d" % (prefix, i))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        barrier = threading.Barrier(2)

        def run(app, prefix, count, on=True):
            barrier.wait(timeout=5)
            worker(app, prefix, count, on)

        threads = [threading.Thread(target=run, args=(self.app_a, "A", 15)),
                   threading.Thread(target=run, args=(self.app_b, "B", 15))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(errors, [])
        for app in (self.app_a, self.app_b):
            items = app.favorites_list()
            self.assertEqual(len(items), 30, "另一实例应能看到全部 30 条收藏")
            self.assertEqual(len({(x["file"], x["section"]) for x in items}), 30)
        saved = json.loads(srv.FAVORITES_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(saved["items"]), 30)
        self.assertEqual(list(srv.FAVORITES_PATH.parent.glob("favorites.json.*.tmp")), [])

        # 并发取消各自负责的 5 条：应从 30 条精确减到 20 条，无丢失更新
        barrier2 = threading.Barrier(2)
        errors2 = []

        def remove(app, prefix):
            try:
                barrier2.wait(timeout=5)
                for i in range(5):
                    app.toggle_favorite("%s-%02d.html" % (prefix, i), "sec", "")
            except Exception as exc:  # noqa: BLE001
                errors2.append(exc)

        threads = [threading.Thread(target=remove, args=(self.app_a, "A")),
                   threading.Thread(target=remove, args=(self.app_b, "B"))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(errors2, [])
        keys = {(x["file"], x["section"]) for x in self.app_a.favorites_list()}
        self.assertEqual(len(keys), 20)
        self.assertNotIn(("A-00.html", "sec"), keys)
        self.assertNotIn(("B-04.html", "sec"), keys)
        self.assertIn(("A-05.html", "sec"), keys)
        self.assertIn(("B-14.html", "sec"), keys)

    def test_two_instances_archive_restore_delete_and_feedback(self):
        sid = self._make_session("20260101-000000-conc01")
        index_path = srv.SESSIONS_ARCHIVE_DIR / "index.jsonl"

        results, errors = self._run_both(lambda: self.app_a.archive_session(sid),
                                         lambda: self.app_b.archive_session(sid))
        self.assertEqual(sum(1 for e in errors if e is None), 1, errors)
        failed = [e for e in errors if e is not None][0]
        self.assertIsInstance(failed, srv.ClientError)
        self.assertIn(failed.status, (404, 409))
        self.assertTrue((srv.SESSIONS_ARCHIVE_DIR / sid / "session.json").is_file())

        results, errors = self._run_both(lambda: self.app_a.restore_session(sid),
                                         lambda: self.app_b.restore_session(sid))
        self.assertEqual(sum(1 for e in errors if e is None), 1, errors)
        failed = [e for e in errors if e is not None][0]
        self.assertIn(failed.status, (404, 409))
        self.assertTrue((srv.SESSIONS_DIR / sid / "session.json").is_file())

        self.app_a.archive_session(sid)
        results, errors = self._run_both(lambda: self.app_a.delete_archived_session(sid, "永久删除"),
                                         lambda: self.app_b.delete_archived_session(sid, "永久删除"))
        self.assertEqual(sum(1 for e in errors if e is None), 1, errors)
        failed = [e for e in errors if e is not None][0]
        self.assertIn(failed.status, (404, 409))
        self.assertFalse((srv.SESSIONS_ARCHIVE_DIR / sid).exists())
        lines = index_path.read_text(encoding="utf-8").splitlines()
        records = [json.loads(line) for line in lines]
        self.assertEqual([r["action"] for r in records], ["archive", "restore", "archive", "delete"])
        self.assertTrue(all(r.get("id") == sid for r in records))

        # 跨进程“正在分析中”标记：外部持有该会话锁时，归档应立即 409
        sid2 = self._make_session("20260101-000000-conc02")
        lock = FileLock(self.app_a._session_lock_path(sid2), timeout=1.0)
        lock.acquire()
        try:
            with self.assertRaises(srv.ClientError) as ctx:
                self.app_b.archive_session(sid2)
            self.assertEqual(ctx.exception.status, 409)
            self.assertIn("正在分析中", ctx.exception.message)
        finally:
            lock.release()
        self.app_b.archive_session(sid2)
        self.app_a.restore_session(sid2)

        # 两实例并发追加反馈：30 行全部是合法 JSON，无丢失、无重复、无半行
        results, errors = self._run_both(
            lambda: [self.app_a.add_feedback("s", 1, "useful", "A-%02d" % i) for i in range(15)],
            lambda: [self.app_b.add_feedback("s", 1, "fix", "B-%02d" % i) for i in range(15)],
        )
        self.assertEqual(errors, [None, None])
        raw_lines = srv.FEEDBACK_PATH.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(raw_lines), 30)
        notes = [json.loads(line)["note"] for line in raw_lines]
        self.assertEqual(len(set(notes)), 30)
        self.assertEqual(self.app_a.feedback_count(), 30)


if __name__ == "__main__":
    unittest.main(verbosity=2)
