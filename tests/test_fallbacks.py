"""主备模型 fallbacks（v0.6.8）：配置解析 + LLM 客户端降级行为。"""
from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from miniagent.config import Config
from miniagent.llm import FallbackTarget, LLMClient, LLMError
from miniagent.loop import AgentLoop, Approver

CLEAN_ENV = {
    "MINIAGENT_API_KEY": "",
    "OPENAI_API_KEY": "",
    "TELEAI_API_KEY": "",
    "DEEPSEEK_API_KEY": "",
}


def _http_error(code: int, body: bytes = b'{"error": {"message": "boom"}}') -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://x/v1/chat/completions", code, "err", {}, io.BytesIO(body))


def _json_response(payload: dict) -> io.BytesIO:
    return io.BytesIO(json.dumps(payload).encode("utf-8"))


def _sse_response(chunks: list[dict]) -> io.BytesIO:
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return io.BytesIO(body.encode("utf-8"))


_OK_JSON = {"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}], "usage": {}}


class FallbackConfigTests(unittest.TestCase):
    """fallbacks 配置解析：字符串/跨厂商对象/自定义端点/去重/坏条目跳过。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve() / "ws"
        self.ws.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _cfg(self, fallbacks: list, providers: dict | None = None) -> Config:
        cfg = Config(workspace=self.ws)
        cfg.provider = "deepseek"
        cfg.base_url = "https://api.deepseek.com/v1"
        cfg.api_key = "sk-primary"
        cfg.model = "deepseek-chat"
        cfg.providers = providers or {}
        cfg.fallbacks = fallbacks
        return cfg

    def test_string_entry_same_provider(self):
        targets = self._cfg(["deepseek-reasoner"]).resolved_fallbacks()
        self.assertEqual(targets, [{
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-primary",
            "model": "deepseek-reasoner",
            "compatibility": "openai",
        }])

    def test_dict_entry_cross_provider(self):
        cfg = self._cfg(
            [{"provider": "teleai", "model": "Xing4.1-Preview"}],
            providers={"teleai": {"base_url": "https://api-maas.teleai.com.cn/v1", "api_key": "sk-t", "model": "Xing4.1-Preview"}},
        )
        with patch.dict("os.environ", CLEAN_ENV, clear=False):
            targets = cfg.resolved_fallbacks()
        self.assertEqual(targets, [{
            "base_url": "https://api-maas.teleai.com.cn/v1",
            "api_key": "sk-t",
            "model": "Xing4.1-Preview",
            "compatibility": "openai",
        }])

    def test_custom_endpoint_entry(self):
        targets = self._cfg([{"base_url": "https://gw.local/v1", "api_key": "sk-gw", "model": "glm-internal"}]).resolved_fallbacks()
        self.assertEqual(targets[0]["model"], "glm-internal")
        self.assertEqual(targets[0]["base_url"], "https://gw.local/v1")

    def test_invalid_entries_skipped_with_warning(self):
        with redirect_stdout(io.StringIO()) as out:
            targets = self._cfg([
                {"provider": "no-such-vendor", "model": "m"},  # 未知厂商
                {"model": "no-base"},  # 缺端点
                {"base_url": "https://x/v1"},  # 缺模型
                123,  # 类型不对
            ]).resolved_fallbacks()
        self.assertEqual(targets, [])
        self.assertIn("已跳过", out.getvalue())

    def test_dedupe_and_drop_same_as_primary(self):
        cfg = self._cfg([
            "deepseek-chat",  # 与主模型相同：不是备用
            "deepseek-reasoner",
            "deepseek-reasoner",  # 重复
        ])
        targets = cfg.resolved_fallbacks()
        self.assertEqual([t["model"] for t in targets], ["deepseek-reasoner"])

    def test_cli_targets_build(self):
        from miniagent import cli

        cfg = self._cfg(["deepseek-reasoner"])
        targets = cli._fallback_targets(cfg)
        self.assertEqual(len(targets), 1)
        self.assertIsInstance(targets[0], FallbackTarget)
        self.assertEqual(targets[0].model, "deepseek-reasoner")


class FallbackClientTests(unittest.TestCase):
    """LLM 客户端降级：主模型重试耗尽 → 按序切备用；401/400 不降级。"""

    def _client(self, fallbacks: list[FallbackTarget], **kw) -> LLMClient:
        return LLMClient(
            base_url="https://primary.example/v1",
            api_key="sk-p",
            model="main-model",
            max_retries=kw.pop("max_retries", 0),
            fallbacks=fallbacks,
            **kw,
        )

    def test_fallback_on_429(self):
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req)
            if len(calls) == 1:
                raise _http_error(429)
            return _json_response(_OK_JSON)

        fb = FallbackTarget(base_url="https://backup.example/v1", api_key="sk-b", model="backup-model")
        notes = []
        client = self._client([fb], on_fallback=lambda f, t, r: notes.append((f, t, r)))
        with patch("miniagent.llm.urllib.request.urlopen", side_effect=fake_urlopen), \
             patch("miniagent.llm.time.sleep"):
            resp = client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(resp.content, "hi")
        self.assertEqual(json.loads(calls[0].data)["model"], "main-model")
        self.assertEqual(json.loads(calls[1].data)["model"], "backup-model")
        self.assertEqual(calls[1].get_full_url(), "https://backup.example/v1/chat/completions")
        self.assertEqual(len(notes), 1)
        self.assertIn("main-model", notes[0][0])
        self.assertIn("backup-model", notes[0][1])

    def test_no_fallback_on_auth_error(self):
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req)
            raise _http_error(401)

        fb = FallbackTarget(base_url="https://backup.example/v1", api_key="sk-b", model="backup-model")
        client = self._client([fb])
        with patch("miniagent.llm.urllib.request.urlopen", side_effect=fake_urlopen), \
             patch("miniagent.llm.time.sleep"):
            with self.assertRaises(LLMError):
                client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(len(calls), 1)  # 鉴权失败不降级：备用一次都没试

    def test_fallback_on_network_error(self):
        import urllib.error as ue

        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req)
            if len(calls) == 1:
                raise ue.URLError("connection refused")
            return _json_response(_OK_JSON)

        fb = FallbackTarget(base_url="https://backup.example/v1", api_key="sk-b", model="backup-model")
        client = self._client([fb])
        with patch("miniagent.llm.urllib.request.urlopen", side_effect=fake_urlopen), \
             patch("miniagent.llm.time.sleep"):
            resp = client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(resp.content, "hi")

    def test_all_targets_exhausted_raises_last(self):
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req)
            raise _http_error(429)

        fb1 = FallbackTarget(base_url="https://b1.example/v1", api_key="sk-1", model="b1")
        fb2 = FallbackTarget(base_url="https://b2.example/v1", api_key="sk-2", model="b2")
        notes = []
        client = self._client([fb1, fb2], on_fallback=lambda f, t, r: notes.append((f, t)))
        with patch("miniagent.llm.urllib.request.urlopen", side_effect=fake_urlopen), \
             patch("miniagent.llm.time.sleep"):
            with self.assertRaises(LLMError):
                client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(len(calls), 3)  # 主 + 两个备用各一次（max_retries=0）
        self.assertEqual(len(notes), 2)

    def test_stream_fallback(self):
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req)
            if len(calls) == 1:
                raise _http_error(500)
            return _sse_response([
                {"choices": [{"delta": {"content": "hel"}}]},
                {"choices": [{"delta": {"content": "lo"}, "finish_reason": "stop"}]},
            ])

        fb = FallbackTarget(base_url="https://backup.example/v1", api_key="sk-b", model="backup-model")
        client = self._client([fb])
        with patch("miniagent.llm.urllib.request.urlopen", side_effect=fake_urlopen), \
             patch("miniagent.llm.time.sleep"):
            events = list(client.stream([{"role": "user", "content": "hi"}]))
        done = [e for e in events if e["type"] == "done"][0]
        self.assertEqual(done["response"].content, "hello")
        self.assertEqual(len(calls), 2)

    def test_fallback_label_and_notify_reason(self):
        notes = []
        fb = FallbackTarget(base_url="https://backup.example/v1", api_key="sk-b", model="backup-model")
        client = self._client([fb], on_fallback=lambda f, t, r: notes.append((f, t, r)))
        self.assertEqual(fb.label, "backup-model @ backup.example")

        def fake_urlopen(req, timeout=None):
            raise _http_error(429, body=b'{"error": {"message": "rate limited"}}')

        with patch("miniagent.llm.urllib.request.urlopen", side_effect=fake_urlopen), \
             patch("miniagent.llm.time.sleep"):
            with self.assertRaises(LLMError):
                client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(len(notes), 1)
        self.assertIn("rate limited", notes[0][2])  # 原因进通知，方便定位


if __name__ == "__main__":
    unittest.main()

class SummaryModelTests(unittest.TestCase):
    """辅助模型（压缩摘要）：配置解析 + loop 摘要降级（v0.6.8 ②）。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.ws = self.home / "ws"
        self.ws.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _cfg(self, summary_model, providers: dict | None = None) -> Config:
        cfg = Config(workspace=self.ws)
        cfg.provider = "deepseek"
        cfg.base_url = "https://api.deepseek.com/v1"
        cfg.api_key = "sk-primary"
        cfg.model = "deepseek-chat"
        cfg.providers = providers or {}
        cfg.summary_model = summary_model
        return cfg

    def test_resolved_string_entry_uses_primary_target(self):
        targets = self._cfg("deepseek-reasoner").resolved_summary_model()
        self.assertEqual(targets["model"], "deepseek-reasoner")
        self.assertEqual(targets["base_url"], "https://api.deepseek.com/v1")
        self.assertEqual(targets["api_key"], "sk-primary")

    def test_resolved_dict_entry_cross_provider(self):
        cfg = self._cfg(
            {"provider": "teleai", "model": "Xing4.1-Preview"},
            providers={"teleai": {"base_url": "https://api-maas.teleai.com.cn/v1", "api_key": "sk-t", "model": "Xing4.1-Preview"}},
        )
        with patch.dict("os.environ", CLEAN_ENV, clear=False):
            targets = cfg.resolved_summary_model()
        self.assertEqual(targets["base_url"], "https://api-maas.teleai.com.cn/v1")
        self.assertEqual(targets["api_key"], "sk-t")

    def test_unconfigured_returns_none(self):
        self.assertIsNone(self._cfg(None).resolved_summary_model())
        with redirect_stdout(io.StringIO()):
            self.assertIsNone(self._cfg({"model": "缺端点"}).resolved_summary_model())

    # ---------- 审查模型分工（v0.6.13）：与 summary_model 同一套条目写法 ----------

    def test_review_model_string_and_cross_provider(self):
        cfg = self._cfg(None)
        self.assertIsNone(cfg.resolved_review_model(), "未配置时 review 跟随主模型")
        cfg.review_model = "deepseek-reasoner"
        self.assertEqual(cfg.resolved_review_model()["model"], "deepseek-reasoner")
        cfg.review_model = {"provider": "teleai", "model": "Xing4.1-Preview"}
        cfg.providers = {"teleai": {"base_url": "https://api-maas.teleai.com.cn/v1",
                                    "api_key": "sk-t", "model": "Xing4.1-Preview"}}
        with patch.dict("os.environ", CLEAN_ENV, clear=False):
            target = cfg.resolved_review_model()
        self.assertEqual(target["base_url"], "https://api-maas.teleai.com.cn/v1")
        self.assertEqual(target["api_key"], "sk-t")

    def test_review_model_invalid_entry_returns_none(self):
        cfg = self._cfg(None)
        cfg.review_model = {"model": "缺端点"}
        with redirect_stdout(io.StringIO()):
            self.assertIsNone(cfg.resolved_review_model())

    def test_session_cache_hit_variants(self):
        from miniagent.session import Session

        session = Session(self.ws, self.ws / ".mini-agent" / "sessions")
        session.add_usage({"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12,
                           "prompt_cache_hit_tokens": 7})
        session.add_usage({"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12,
                           "prompt_tokens_details": {"cached_tokens": 4}})
        session.add_usage({"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12,
                           "cache_read_input_tokens": 3})
        self.assertEqual(session.usage["cache_hit_tokens"], 14)  # 7 + 4 + 3
        self.assertEqual(session.usage["prompt_tokens"], 30)

    def test_loop_compact_uses_summary_model_and_falls_back(self):
        """辅助模型正常时摘要用它；调用失败退回规则摘要，压缩不被堵死。"""
        from miniagent.llm import LLMError, LLMResponse
        from miniagent.session import Session

        class _Silent:
            def text(self, c): pass
            def reasoning(self, c): pass
            def tool_call(self, n, d): pass
            def tool_result(self, ok, s): pass
            def info(self, t): self.infos = getattr(self, "infos", []) + [t]
            def error(self, t): pass

        class _FakeLLM:
            api_key = "sk-primary"

        def make_loop(summary_model, chat_behavior):
            cfg = self._cfg(summary_model)
            cfg.context_budget_tokens = 100   # 强制触发压缩
            cfg.keep_recent_tokens = 10
            session = Session(self.ws, self.ws / ".mini-agent" / "sessions")
            loop = AgentLoop(cfg, _FakeLLM(), session, Approver(auto=True, console=_Silent()), _Silent())
            long_text = "这是很长的一行内容。" * 30
            loop.messages = [
                {"role": "system", "content": "sys"},
                *[m for i in range(6) for m in (
                    {"role": "user", "content": f"{long_text} {i}"},
                    {"role": "assistant", "content": f"回复 {i} {long_text}"},
                )],
            ]
            with patch("miniagent.llm.LLMClient.chat", side_effect=chat_behavior):
                loop._maybe_compact()
            return loop

        # 正常路径：摘要来自辅助模型
        loop = make_loop("deepseek-reasoner", lambda msgs: LLMResponse(content="要点摘要"))
        self.assertTrue(any("要点摘要" in (m.get("content") or "") for m in loop.messages))

        # 降级路径：辅助模型挂掉 → 规则摘要接住，不抛异常
        loop2 = make_loop("deepseek-reasoner", lambda msgs: (_ for _ in ()).throw(LLMError("HTTP 429")))
        self.assertTrue(any(m.get("role") == "assistant" and "已从上下文中移除" in (m.get("content") or "")
                            for m in loop2.messages))

    def test_loop_no_summary_model_uses_rules(self):
        """未配辅助模型：行为与旧版一致（规则摘要），不建客户端。"""
        from miniagent.session import Session

        class _Silent:
            def text(self, c): pass
            def reasoning(self, c): pass
            def tool_call(self, n, d): pass
            def tool_result(self, ok, s): pass
            def info(self, t): pass
            def error(self, t): pass

        class _FakeLLM:
            api_key = ""

        cfg = self._cfg(None)
        cfg.context_budget_tokens = 100
        cfg.keep_recent_tokens = 10
        session = Session(self.ws, self.ws / ".mini-agent" / "sessions")
        loop = AgentLoop(cfg, _FakeLLM(), session, Approver(auto=True, console=_Silent()), _Silent())
        long_text = "很长。" * 40
        loop.messages = [{"role": "system", "content": "sys"},
                         {"role": "user", "content": long_text},
                         {"role": "assistant", "content": long_text}]
        with patch("miniagent.llm.LLMClient.chat") as fake_chat:
            loop._maybe_compact()
        fake_chat.assert_not_called()  # 没配辅助模型就不发请求
