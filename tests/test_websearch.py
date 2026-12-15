"""web_search 工具与引擎层（miniagent/websearch.py）。

离线测试：引擎解析用真实结构的 HTML/JSON fixture；网络路径用本地
HTTPServer 模拟（127.0.0.1 仅是搜索端点——端点来自用户配置，与 web_fetch
的 SSRF 边界不同，这正是设计差异）。真实外网冒烟由发版前手工验证。
"""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

from miniagent import tools, websearch
from miniagent.config import Config


# 真实 cn.bing.com SERP 结构的最小合成（结构经真实页面校验，2026-12-15）：
# b_algo 块 + 无值属性 data-id + href 非 <a> 首属性 + b_lineclamp 变体 + &amp; 转义
BING_HTML = (
    '<html><body><ol id="b_results" class="">'
    '<li class="b_algo" data-id iid=SERP.5303>'
    '<link rel="stylesheet" href="https://x/y.css"/>'
    '<script>//<![CDATA[ var junk = "https://evil"; //]]></script>'
    '<h2><a target="_blank" h="ID=SERP,1" href="https://example.com/a?x=1&amp;y=2">Python &amp; 测试</a></h2>'
    '<div class="b_caption"><p class="b_lineclamp2" data-priority="">第一条<strong>摘要</strong> &amp; 细节</p></div></li>'
    '<li class="b_algo b_algoDefault" data-id iid=SERP.5304>'
    '<h2><a target="_blank" h="ID=SERP,2" href="https://example.org/b">第二条标题</a></h2>'
    '<div class="b_caption"><p class="b_lineclamp4 b_algoSlug" data-x="">第二条摘要</p></div></li>'
    '<li class="b_msg b_canvas">部分结果已移除</li>'
    '<li class="b_pag"><a href="/search?q=x&amp;first=11">2</a></li>'
    '</ol></body></html>'
)


class _Recorder:
    def __init__(self):
        self.requests: list[tuple[str, dict]] = []


def _make_server(handler_body: dict):
    """起一个本地假搜索端点。handler_body = {路径前缀: (状态码, 类型, body)}。"""

    rec = _Recorder()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            # 存原始 HTTPMessage：header 查询大小写不敏感
            # （urllib 会把 X-API-Key 重排成 X-api-key 发出，属正常行为）
            rec.requests.append((self.path, self.headers))
            for prefix, (code, ctype, body) in handler_body.items():
                if self.path.startswith(prefix):
                    if code != 200:
                        self.send_response(code)
                        self.end_headers()
                        return
                    data = body.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
            self.send_response(404)
            self.end_headers()

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1], rec


def _ctx(ws: dict | None):
    return tools.ToolContext(
        workspace=tools.Path("."),
        session=None,
        config=SimpleNamespace(websearch=ws if ws is not None else {}),
    )


class BingParserTests(unittest.TestCase):
    def test_parse_results_unescape_and_strip(self):
        items = websearch._parse_bing(BING_HTML.encode("utf-8"))
        self.assertEqual(len(items), 2)
        title, url, snippet = items[0]
        self.assertEqual(title, "Python & 测试")  # &amp; 解码
        self.assertEqual(url, "https://example.com/a?x=1&y=2")  # href 内 &amp; 解码
        self.assertEqual(snippet, "第一条摘要 & 细节")  # <strong> 剥掉、实体解码
        self.assertEqual(items[1][0], "第二条标题")  # class 变体 + b_algoSlug 不影响

    def test_no_results_returns_empty(self):
        items = websearch._parse_bing(b"<html><ol id='b_results'><li class='b_pag'></li></ol></html>")
        self.assertEqual(items, [])

    def test_script_noise_not_polluted(self):
        # 结果块前的 script 里有假 URL，绝不能被当结果（BING_HTML 已内嵌此场景）
        items = websearch._parse_bing(BING_HTML.encode("utf-8"))
        self.assertEqual(len(items), 2)
        self.assertNotIn("evil", " ".join(title for title, _, _ in items))


class EngineResolveTests(unittest.TestCase):
    def test_default_engine_bing(self):
        cfg = websearch.resolve({})
        self.assertEqual(cfg["engine"], "bing")
        self.assertEqual(cfg["base_url"], "https://cn.bing.com")
        self.assertEqual(cfg["max_results"], 5)

    def test_unknown_engine_rejected(self):
        with self.assertRaises(ValueError) as cm:
            websearch.resolve({"engine": "google"})
        self.assertIn("bing / searxng / custom", str(cm.exception))

    def test_searxng_requires_base_url(self):
        with self.assertRaises(ValueError):
            websearch.resolve({"engine": "searxng"})

    def test_custom_requires_url_template_with_q(self):
        with self.assertRaises(ValueError):
            websearch.resolve({"engine": "custom", "base_url": "https://x", "url_template": "https://x/s?keyword=1"})
        cfg = websearch.resolve(
            {"engine": "custom", "base_url": "https://x", "url_template": "https://x/s?q={q}"}
        )
        self.assertEqual(cfg["engine"], "custom")


class GatingTests(unittest.TestCase):
    """注册门控：默认可用，显式 enabled=false 才不下发（模型视角未注册）。"""

    def test_default_enabled(self):
        self.assertIn("web_search", [n for n in tools.names()])
        names = [s["function"]["name"] for s in tools.schemas(config=SimpleNamespace(websearch={}))]
        self.assertIn("web_search", names)

    def test_disabled_not_in_schemas(self):
        off = SimpleNamespace(websearch={"enabled": False})
        names = [s["function"]["name"] for s in tools.schemas(config=off)]
        self.assertNotIn("web_search", names)

    def test_disabled_execute_blocked(self):
        ctx = _ctx({"enabled": False})
        result = tools.execute(ctx, "web_search", {"query": "x"})
        self.assertFalse(result.ok)
        self.assertIn("未启用", result.content)

    def test_subagent_whitelist_excludes_web_search(self):
        from miniagent.subagent import EXPLORE_TOOLS

        self.assertNotIn("web_search", EXPLORE_TOOLS)


class LiveEngineTests(unittest.TestCase):
    """本地假端点走完整 HTTP 路径（工具入口 → 引擎 → 解析）。"""

    def test_bing_via_tool(self):
        server, port, rec = _make_server({"/search": (200, "text/html", BING_HTML)})
        try:
            result = tools.execute(_ctx({"engine": "bing", "base_url": f"http://127.0.0.1:{port}"}),
                                   "web_search", {"query": "python 测试"})
            self.assertTrue(result.ok, result.content)
            self.assertIn("Python & 测试", result.content)
            self.assertIn("https://example.com/a?x=1&y=2", result.content)
            self.assertIn("engine=bing", result.content)
            self.assertIn("web_fetch", result.content)  # 引导深读
            self.assertTrue(rec.requests and "q=" in rec.requests[0][0])
        finally:
            server.shutdown()
            server.server_close()

    def test_bing_max_results_truncates(self):
        server, port, _ = _make_server({"/search": (200, "text/html", BING_HTML)})
        try:
            result = tools.execute(_ctx({"engine": "bing", "base_url": f"http://127.0.0.1:{port}"}),
                                   "web_search", {"query": "x", "max_results": 1})
            self.assertTrue(result.ok)
            self.assertIn("1. ", result.content)
            self.assertNotIn("2. ", result.content)
        finally:
            server.shutdown()
            server.server_close()

    def test_searxng_json_and_api_key_header(self):
        payload = json.dumps({
            "results": [
                {"title": "SearXNG 结果", "url": "https://sx.example/1", "content": "聚合搜索"},
            ]
        })
        server, port, rec = _make_server({"/search": (200, "application/json", payload)})
        try:
            result = tools.execute(
                _ctx({"engine": "searxng", "base_url": f"http://127.0.0.1:{port}", "api_key": "sk-test"}),
                "web_search", {"query": "搜索"},
            )
            self.assertTrue(result.ok, result.content)
            self.assertIn("SearXNG 结果", result.content)
            self.assertIn("format=json", rec.requests[0][0])  # JSON 输出参数带上
            self.assertEqual(rec.requests[0][1].get("X-API-Key"), "sk-test")  # 密钥头透传
        finally:
            server.shutdown()
            server.server_close()

    def test_searxng_403_readable_diagnosis(self):
        server, port, _ = _make_server({"/search": (403, "text/html", "")})
        try:
            result = tools.execute(
                _ctx({"engine": "searxng", "base_url": f"http://127.0.0.1:{port}"}),
                "web_search", {"query": "搜索"},
            )
            self.assertFalse(result.ok)
            self.assertIn("403", result.content)
            self.assertIn("JSON", result.content)  # 指向 settings.json formats 配置
        finally:
            server.shutdown()
            server.server_close()

    def test_custom_template_and_field_mapping(self):
        payload = json.dumps({
            "data": {"items": [{"title": "私有端点", "link": "https://p.example/1", "desc": "映射摘要"}]}
        })
        server, port, rec = _make_server({"/s": (200, "application/json", payload)})
        ws = {
            "engine": "custom",
            "base_url": f"http://127.0.0.1:{port}",
            "url_template": f"http://127.0.0.1:{port}/s?q={{q}}",
            "results_path": "data.items",
            "url_key": "link",
            "snippet_key": "desc",
        }
        try:
            result = tools.execute(_ctx(ws), "web_search", {"query": "关键词 配对"})
            self.assertTrue(result.ok, result.content)
            self.assertIn("私有端点", result.content)
            self.assertIn("映射摘要", result.content)
            self.assertTrue(rec.requests and "q=" in rec.requests[0][0])  # {q} 已替换
        finally:
            server.shutdown()
            server.server_close()

    def test_custom_bad_results_path_readable(self):
        payload = json.dumps({"other": []})
        server, port, _ = _make_server({"/s": (200, "application/json", payload)})
        ws = {"engine": "custom", "base_url": f"http://127.0.0.1:{port}",
              "url_template": f"http://127.0.0.1:{port}/s?q={{q}}", "results_path": "data.items"}
        try:
            result = tools.execute(_ctx(ws), "web_search", {"query": "x"})
            self.assertFalse(result.ok)
            self.assertIn("results_path", result.content)
        finally:
            server.shutdown()
            server.server_close()


class FetchMemoTests(unittest.TestCase):
    """子代理抓取去重（真机：404 死磕 + 同 URL 反复抓烧轮数）。"""

    def _ctx(self):
        return tools.ToolContext(
            workspace=tools.Path("."),
            session=None,
            config=SimpleNamespace(websearch={}),
            webfetch_memo={},
        )

    def _patch_opener(self, behavior):
        from unittest import mock

        class _FakeOpen:
            def __init__(self, resp):
                self.resp = resp

            def __enter__(self):
                return self.resp

            def __exit__(self, *args):
                return False

        class _FakeOpener:
            def open(self, req, timeout=None):
                return _FakeOpen(behavior(req))

        return mock.patch.object(tools, "_make_safe_opener", lambda: _FakeOpener())

    class _Resp:
        def __init__(self):
            self.headers = {"Content-Type": "text/plain"}
            self.status = 200

        def read(self, n):
            return b"page content"

        def geturl(self):
            return "https://example.com/a"

    def test_success_then_repeat_returns_hint(self):
        ctx = self._ctx()
        with self._patch_opener(lambda req: self._Resp()):
            first = tools.execute(ctx, "web_fetch", {"url": "https://example.com/a"})
            self.assertTrue(first.ok, first.content)
            self.assertEqual(ctx.webfetch_memo["https://example.com/a"], (True, ""))
            second = tools.execute(ctx, "web_fetch", {"url": "https://example.com/a"})
        self.assertTrue(second.ok)
        self.assertIn("已抓取过", second.content)  # 不再真抓，省 token
        self.assertIn("见上文", second.content)

    def test_failure_then_repeat_blocked(self):
        import urllib.error

        ctx = self._ctx()

        def _boom(req):
            raise urllib.error.HTTPError("https://example.com/a", 404, "Not Found", None, None)

        with self._patch_opener(_boom):
            first = tools.execute(ctx, "web_fetch", {"url": "https://example.com/a"})
            self.assertFalse(first.ok)
            self.assertEqual(ctx.webfetch_memo["https://example.com/a"][0], False)
            second = tools.execute(ctx, "web_fetch", {"url": "https://example.com/a"})
        self.assertFalse(second.ok)
        self.assertIn("别再抓", second.content)  # 404 死磕在编排层被拦下

    def test_offset_resume_bypasses_memo(self):
        ctx = self._ctx()
        ctx.webfetch_memo["https://example.com/a"] = (True, "")
        with self._patch_opener(lambda req: self._Resp()):
            result = tools.execute(ctx, "web_fetch", {"url": "https://example.com/a", "offset": 100})
        self.assertTrue(result.ok, result.content)
        self.assertNotIn("已抓取过", result.content)  # 续传是不同语义，不拦


class EmptyAndQueryTests(unittest.TestCase):
    def test_empty_query_rejected(self):
        result = tools.execute(_ctx({}), "web_search", {"query": "  "})
        self.assertFalse(result.ok)
        self.assertIn("query", result.content)

    def test_bing_no_results_message(self):
        empty = '<ol id="b_results"><li class="b_pag"></li></ol>'
        server, port, _ = _make_server({"/search": (200, "text/html", empty)})
        try:
            result = tools.execute(_ctx({"engine": "bing", "base_url": f"http://127.0.0.1:{port}"}),
                                   "web_search", {"query": "不存在的词"})
            self.assertTrue(result.ok)
            self.assertIn("无结果", result.content)
        finally:
            server.shutdown()
            server.server_close()


class ConfigMergeTests(unittest.TestCase):
    """websearch 块按子键合并：用户级引擎配置不会被工作区的半块配置顶掉。"""

    def test_subkey_merge_user_base_workspace_override(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            (home / ".mini-agent").mkdir()
            (home / ".mini-agent" / "config.json").write_text(
                json.dumps({"websearch": {"engine": "searxng", "base_url": "http://u.example", "api_key": "k1"}}),
                encoding="utf-8",
            )
            ws_dir = Path(tmp) / "workspace"
            ws_dir.mkdir()
            (ws_dir / "config.json").write_text(
                json.dumps({"websearch": {"max_results": 8}}), encoding="utf-8"
            )
            cfg = Config.load(ws_dir, user_home=home)
            self.assertEqual(cfg.websearch["engine"], "searxng")  # 用户级打底
            self.assertEqual(cfg.websearch["base_url"], "http://u.example")
            self.assertEqual(cfg.websearch["api_key"], "k1")
            self.assertEqual(cfg.websearch["max_results"], 8)  # 工作区覆盖
        # 单例注入临时 home 的纪律：本用例全程 TemporaryDirectory，不碰真机用户级


if __name__ == "__main__":
    unittest.main()
