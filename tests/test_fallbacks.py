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
