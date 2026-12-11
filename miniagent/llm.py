"""OpenAI 兼容的 Chat Completions 客户端（标准库实现，支持 SSE 流式与工具调用）。

之所以不引 openai-sdk：这是一个"从零实现"的教学/工程骨架，
把协议层摊开写清楚，换任何 OpenAI 兼容网关只改 base_url 即可。
"""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Iterator


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResponse:
    content: str = ""
    reasoning: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    finish_reason: str = ""


class LLMClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.1,
        timeout: int = 120,
        max_retries: int = 2,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.timeout = timeout
        self.max_retries = max_retries

    # ---------- 对外接口 ----------

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMResponse:
        """非流式：一次性拿到完整结果。"""
        resp = self._post(messages, tools, stream=False)
        try:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        finally:
            resp.close()
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        return LLMResponse(
            content=msg.get("content") or "",
            reasoning=msg.get("reasoning_content") or "",
            tool_calls=msg.get("tool_calls") or [],
            usage=data.get("usage") or {},
            finish_reason=choice.get("finish_reason") or "",
        )

    def stream(self, messages: list[dict], tools: list[dict] | None = None) -> Iterator[dict]:
        """流式：逐事件产出，事件类型见下。

        {"type": "text", "text": "..."}        正文增量
        {"type": "reasoning", "text": "..."}   推理增量（推理模型才有）
        {"type": "tool_call_delta", "index": 0} 工具参数增量（仅用于 UI 进度）
        {"type": "done", "response": LLMResponse}
        """
        resp = self._post(messages, tools, stream=True)
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        calls: dict[int, dict] = {}
        usage: dict = {}
        finish_reason = ""

        for raw in self._iter_sse(resp):
            if raw == "[DONE]":
                break
            try:
                chunk = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if chunk.get("usage"):
                usage = chunk["usage"]
            choices = chunk.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            finish_reason = choice.get("finish_reason") or finish_reason
            delta = choice.get("delta") or {}

            reason = delta.get("reasoning_content") or delta.get("reasoning")
            if reason:
                reasoning_parts.append(reason)
                yield {"type": "reasoning", "text": reason}

            text = delta.get("content")
            if text:
                content_parts.append(text)
                yield {"type": "text", "text": text}

            for pos, tc in enumerate(delta.get("tool_calls") or []):
                index = tc.get("index", pos)
                slot = calls.setdefault(
                    index,
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]
                yield {"type": "tool_call_delta", "index": index}

        response = LLMResponse(
            content="".join(content_parts),
            reasoning="".join(reasoning_parts),
            tool_calls=[calls[i] for i in sorted(calls)],
            usage=usage,
            finish_reason=finish_reason,
        )
        yield {"type": "done", "response": response}

    # ---------- 传输层 ----------

    def _headers(self) -> dict:
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "text/event-stream",
            "User-Agent": "miniagent/0.1",
        }

    def _payload(self, messages: list[dict], tools: list[dict] | None, stream: bool) -> bytes:
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "stream": stream,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def _post(self, messages: list[dict], tools: list[dict] | None, stream: bool):
        url = f"{self.base_url}/chat/completions"
        body = self._payload(messages, tools, stream)
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(url, data=body, headers=self._headers(), method="POST")
            try:
                return urllib.request.urlopen(req, timeout=self.timeout)
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", "replace")[:1200]
                except Exception:  # noqa: BLE001
                    pass
                last_error = LLMError(f"HTTP {exc.code} {exc.reason}\n{detail}")
                if exc.code in (408, 429, 500, 502, 503, 504) and attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise last_error from exc
            except (urllib.error.URLError, socket.timeout) as exc:
                last_error = LLMError(f"网络错误: {exc}")
                if attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise last_error from exc
        raise last_error or LLMError("未知错误")

    @staticmethod
    def _iter_sse(resp) -> Iterator[str]:
        for raw_line in resp:
            line = raw_line.decode("utf-8", "replace").strip()
            if not line or line.startswith(":"):
                continue
            if line.startswith("data:"):
                yield line[5:].strip()
