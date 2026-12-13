"""一期三项测试：文件命令、会话管理（列表/序号解析/fork）、web_fetch。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from miniagent import filecommands, tools
from miniagent.commands import SlashCompleter
from miniagent.session import Session, fork_session, latest, list_sessions


class FileCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve()
        self.cmds_dir = self.ws / ".mini-agent" / "commands"
        self.cmds_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write(self, name: str, body: str) -> None:
        (self.cmds_dir / name).write_text(body, encoding="utf-8")

    def test_load_with_frontmatter(self):
        self._write("deploy.md", "---\ndescription: 部署到指定环境\n---\n\n请部署 {env} 环境，镜像 tag 用 {tag}。")
        commands = filecommands.load_file_commands(self.ws)
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0].name, "/deploy")
        self.assertEqual(commands[0].description, "部署到指定环境")

    def test_load_without_frontmatter(self):
        self._write("review.md", "请 review 当前改动。")
        commands = filecommands.load_file_commands(self.ws)
        self.assertEqual(commands[0].description, "review")

    def test_no_dir_returns_empty(self):
        other = Path(self.tmp.name) / "empty-ws"
        other.mkdir()
        self.assertEqual(filecommands.load_file_commands(other), [])

    def test_expand_positional_args(self):
        self._write("deploy.md", "部署 {env}，tag={tag}。")
        (fc,) = filecommands.load_file_commands(self.ws)
        out = filecommands.expand_template(fc, "staging v1.2.3")
        self.assertIn("staging", out)
        self.assertIn("v1.2.3", out)
        self.assertNotIn("{", out)

    def test_expand_missing_args_cleared(self):
        self._write("deploy.md", "部署 {env} + {tag}")
        (fc,) = filecommands.load_file_commands(self.ws)
        out = filecommands.expand_template(fc, "")
        self.assertNotIn("{", out)

    def test_completer_includes_file_command(self):
        self._write("deploy.md", "---\ndescription: 部署到指定环境\n---\n部署 {env}。")
        completer = SlashCompleter(self.ws)
        matches, _ = completer.complete("/de", 3)
        self.assertIn("/deploy", [m[0].strip() for m in matches])

    def test_builtin_wins_over_file_command(self):
        # 同名文件命令不会进补全（内置 /help 优先）
        self._write("help.md", "假装是帮助")
        completer = SlashCompleter(self.ws)
        matches, _ = completer.complete("/hel", 4)
        names = [m[0].strip() for m in matches]
        self.assertEqual(names.count("/help"), 1)


class SessionManageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "sessions"
        self.root.mkdir()
        self.ws = Path(self.tmp.name) / "ws"
        self.ws.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_session(self, first_user: str) -> str:
        session = Session(self.ws, self.root)
        session.save_messages([
            {"role": "system", "content": "s"},
            {"role": "user", "content": first_user},
        ])
        return session.id

    def test_list_sessions_with_summary(self):
        first = self._make_session("把超时改成 60")
        second = self._make_session("给编辑器加高亮")
        rows = list_sessions(self.root)
        self.assertEqual(rows[0]["id"], second)  # 新→旧
        self.assertEqual(rows[0]["summary"], "给编辑器加高亮")
        self.assertEqual(rows[1]["id"], first)
        self.assertEqual(rows[1]["summary"], "把超时改成 60")

    def test_latest(self):
        self._make_session("a")
        newest = self._make_session("b")
        self.assertEqual(latest(self.root), newest)

    def test_fork_copies_snapshot_and_resets_checkpoints(self):
        sid = self._make_session("原会话任务")
        (self.root / sid / "checkpoints.jsonl").write_text(
            json.dumps({"seq": 1, "path": "x", "existed": True, "backup": ""}) + "\n",
            encoding="utf-8",
        )
        new_id = fork_session(self.root, sid)

        self.assertNotEqual(new_id, sid)
        messages = json.loads((self.root / new_id / "messages.json").read_text(encoding="utf-8"))
        self.assertEqual(messages[1]["content"], "原会话任务")
        # 检查点日志已清空：fork 的会话从自己的序列号重新记账
        self.assertEqual((self.root / new_id / "checkpoints.jsonl").read_text(encoding="utf-8").strip(), "")
        # 原会话不受影响
        self.assertTrue((self.root / sid / "checkpoints.jsonl").is_file())

    def test_fork_missing_session(self):
        with self.assertRaises(FileNotFoundError):
            fork_session(self.root, "nope-1234")


class _Ctx(tools.ToolContext):
    def __init__(self, ws: Path):
        from miniagent.config import Config

        session = Session(ws, ws / ".mini-agent" / "sessions")
        session.policy = None
        super().__init__(workspace=ws, session=session, config=Config(workspace=ws))


class WebFetchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve()
        self.ctx = _Ctx(self.ws)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_rejects_non_http(self):
        for url in ("ftp://x/y", "file:///etc/passwd", "javascript:alert(1)"):
            result = tools.execute(self.ctx, "web_fetch", {"url": url})
            self.assertFalse(result.ok, url)

    def test_rejects_local_addresses(self):
        for url in ("http://127.0.0.1:8080/api", "http://localhost/x", "http://169.254.169.254/meta"):
            result = tools.execute(self.ctx, "web_fetch", {"url": url})
            self.assertFalse(result.ok, url)
            self.assertIn("本地", result.content)

    def test_fetch_local_test_server(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = "<html><head><title>T</title></head><body><p>你好文档</p><ul><li>a</li><li>b</li></ul></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body.encode("utf-8"))

        server = HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            # 127.0.0.1 一律拒绝（防 SSRF 探内网），这正是设计行为；
            # 真实外网抓取由冒烟脚本验证
            result = tools.execute(self.ctx, "web_fetch", {"url": f"http://127.0.0.1:{port}/docs"})
            self.assertFalse(result.ok)
            self.assertIn("本地", result.content)
        finally:
            server.shutdown()
            server.server_close()  # 不关监听 socket 会挂 ResourceWarning（CI 输出噪音）

    def test_html_to_text(self):
        html = "<html><script>var x=1;</script><style>.a{}</style><body><h1>标题</h1><p>第一段</p><ul><li>甲</li><li>乙</li></ul></body></html>"
        text = tools._html_to_text(html)
        self.assertIn("标题", text)
        self.assertIn("第一段", text)
        self.assertIn("甲", text)
        self.assertNotIn("var x", text)  # script 剥掉

    def test_registered_in_schema(self):
        self.assertIn("web_fetch", tools.names())
        schema = next(s for s in tools.schemas() if s["function"]["name"] == "web_fetch")
        self.assertEqual(schema["function"]["parameters"]["required"], ["url"])
        self.assertIn("offset", schema["function"]["parameters"]["properties"])
        self.assertIn("if_modified_since", schema["function"]["parameters"]["properties"])


class WebFetchRobustnessTests(unittest.TestCase):
    """web_fetch 健壮性：cf-mitigated 诊断 / mtime 条件请求 / 重定向换源 / Range 续传。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve()
        self.ctx = _Ctx(self.ws)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    @staticmethod
    def _resp(body: bytes = b"hello", headers: dict | None = None,
              final_url: str = "https://example.com/doc", status: int = 200):
        from unittest.mock import MagicMock

        hdrs = headers or {}
        resp = MagicMock()
        resp.headers.get = lambda key, default="": hdrs.get(key, default)
        resp.read = lambda n=-1: body
        resp.geturl.return_value = final_url
        resp.status = status
        cm = MagicMock()
        cm.__enter__.return_value = resp
        cm.__exit__.return_value = False
        return cm

    @staticmethod
    def _http_error(code: int, msg: str, headers: dict | None = None, body: bytes = b""):
        import io
        import urllib.error

        return urllib.error.HTTPError(
            "https://example.com/doc", code, msg, headers or {}, io.BytesIO(body)
        )

    def _fetch(self, opener_cm=None, opener_exc=None, **args):
        from unittest.mock import MagicMock, patch

        opener = MagicMock()
        if opener_exc is not None:
            opener.open.side_effect = opener_exc
        else:
            opener.open.return_value = opener_cm
        with patch("miniagent.tools._make_safe_opener", return_value=opener):
            result = tools.execute(self.ctx, "web_fetch", {"url": "https://example.com/doc", **args})
        return result, opener

    def test_cf_mitigated_challenge_diagnosed(self):
        result, _ = self._fetch(opener_exc=self._http_error(403, "Forbidden", {"cf-mitigated": "challenge"}))
        self.assertFalse(result.ok)
        self.assertIn("Cloudflare", result.content)
        self.assertIn("cf-mitigated", result.content)

    def test_generic_http_error_is_readable(self):
        result, _ = self._fetch(opener_exc=self._http_error(500, "Internal Server Error"))
        self.assertFalse(result.ok)
        self.assertIn("HTTP 500", result.content)

    def test_last_modified_passed_through(self):
        lm = "Sat, 13 Dec 2026 10:00:00 GMT"
        result, _ = self._fetch(opener_cm=self._resp(headers={"Content-Type": "text/plain", "Last-Modified": lm}))
        self.assertTrue(result.ok)
        self.assertIn(f"last-modified={lm}", result.content)

    def test_conditional_304_short_circuits(self):
        lm = "Sat, 13 Dec 2026 10:00:00 GMT"
        result, _ = self._fetch(opener_exc=self._http_error(304, "Not Modified"), if_modified_since=lm)
        self.assertTrue(result.ok)
        self.assertIn("304", result.content)
        self.assertIn("未变更", result.content)

    def test_redirect_source_reported(self):
        result, _ = self._fetch(opener_cm=self._resp(final_url="https://cdn.example.com/doc2"))
        self.assertTrue(result.ok)
        self.assertIn("源地址已重定向", result.content)
        self.assertIn("https://cdn.example.com/doc2", result.content)

    def test_redirect_to_local_blocked(self):
        import urllib.error
        import urllib.request

        opener = tools._make_safe_opener()
        handler = next(h for h in opener.handlers if type(h).__name__ == "SafeRedirect")
        req = urllib.request.Request("https://example.com/doc")
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1:8080/secret")

    def test_range_continuation(self):
        result, opener = self._fetch(
            opener_cm=self._resp(
                body=b"x" * 100,
                headers={"Content-Type": "text/plain", "Content-Range": "bytes 100-199/1000"},
                status=206,
            ),
            offset=100,
        )
        self.assertTrue(result.ok)
        sent = opener.open.call_args.args[0]
        self.assertEqual(sent.headers.get("Range"), "bytes=100-")
        self.assertIn("字节段 100-199 / 共 1000", result.content)
        self.assertIn("offset=200", result.content)

    def test_range_ignored_by_server(self):
        result, _ = self._fetch(opener_cm=self._resp(body=b"abc", status=200), offset=100)
        self.assertTrue(result.ok)
        self.assertIn("服务器不支持 Range", result.content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
