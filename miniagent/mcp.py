"""MCP 客户端（v0.5.0 stdio / v0.5.1 StreamableHTTP）：外部工具生态入口。

配置（.mini-agent/settings.json，workspace 根，团队共享）。两种传输：

    {
      "mcp_servers": {
        # stdio：本地子进程（v0.5.0）
        "fs": {
          "command": "npx",
          "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]
        },
        # StreamableHTTP：远程/托管服务器（v0.5.1）
        "memory": {
          "type": "http",
          "url": "https://mcp.example.com/mcp",
          "headers": {"Authorization": "Bearer xxx"}
        }
      }
    }

    没写 type 时：有 command 就是 stdio，有 url 就是 http，都没有忽略。

生命周期随会话：AgentLoop 创建时连接，close() 时终止。MCP 工具以
`mcp__<server>__<tool>` 名字注册进模型工具表（命名空间避免与内置工具撞名）。

协议（两种传输共用同一套 JSON-RPC 2.0 消息）：
  1. < initialize（protocolVersion / capabilities / clientInfo）
  2. > notifications/initialized
  3. < tools/list → 每个工具 {name, description, inputSchema} 转成 JSON Schema
  4. < tools/call {name, arguments} → content[].text 拼接回灌；isError 转 [error]

StreamableHTTP 细节：
  - 每条消息一个 POST（Accept: application/json, text/event-stream）；
    响应可能是 JSON，也可能是 SSE 流（data: {...} 逐行，event: message）——
    两种都解析，取 id 匹配的 response。
  - initialize 若响应头带 Mcp-Session-Id，后续请求都带上（服务器可用来路由会话）；
    服务器 404 会话失效时自动重新握手一次。
  - 超时与 stdio 同一套（握手 15s / 调用 60s）。

安全边界：服务器崩溃/超时不打断主循环（对应工具组整体下线并提示）；
调用结果走与内置工具相同的截断与审批管线；子代理不接入 MCP。
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

SETTINGS_FILE = ".mini-agent/settings.json"
MCP_PREFIX = "mcp__"
HANDSHAKE_TIMEOUT = 15.0
CALL_TIMEOUT = 60.0
PROTOCOL_VERSION = "2024-11-05"
CLIENT_INFO = {"name": "MiniAgent", "version": "0.6.11"}


@dataclass
class MCPTool:
    server: str
    name: str
    description: str = ""
    parameters: dict = field(default_factory=dict)

    @property
    def qualified(self) -> str:
        return f"{MCP_PREFIX}{self.server}__{self.name}"


@dataclass(frozen=True)
class MCPPrompt:
    """服务器提示词：当本地技能用（并入技能索引，skill_read 拉取）。"""

    server: str
    name: str
    description: str = ""
    arguments: tuple = ()  # 服务器声明的参数模板 [(name, description), ...]


@dataclass(frozen=True)
class MCPResource:
    """服务器资源：只读数据（模板、文档、配置），按需读取。"""

    server: str
    uri: str
    name: str = ""
    description: str = ""
    mime_type: str = ""

    @property
    def qualified(self) -> str:
        """资源读工具名：mcp__<server>__res_<uri 转下划线>。"""
        import re as _re

        safe = _re.sub(r"[^\w]+", "_", self.uri).strip("_")
        return f"{MCP_PREFIX}{self.server}__res_{safe}"


RES_TOOL_PREFIX = "res_"  # 资源读工具在限定名里的段前缀


class MCPServerError(Exception):
    pass


def load_mcp_config(workspace: Path) -> dict[str, dict]:
    """读 settings.json 的 mcp_servers。坏文件静默返回空（生态入口是增量能力）。

    每个条目归一为 {transport: "stdio"|"http", ...}：
    stdio → command/args/env；http → url/headers。
    """
    path = workspace / SETTINGS_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    # mcpServers（驼峰）兼容（v0.6.1）：用户从 Claude Code 等工具贴整段配置
    # 时键名就是驼峰；mcp_servers 优先，两者并存只认本项目的写法
    servers = data.get("mcp_servers")
    if not isinstance(servers, dict):
        servers = data.get("mcpServers")
    out: dict[str, dict] = {}
    if isinstance(servers, dict):
        for name, spec in servers.items():
            if not isinstance(spec, dict):
                continue
            declared = str(spec.get("type", "")).strip().lower()
            # "sse"/"streamable-http"（Claude Code 系写法）与 "http" 同归流式 HTTP
            is_http = declared in ("http", "sse", "streamable-http", "streamablehttp")
            if is_http or (not declared and str(spec.get("url", "")).strip()):
                url = str(spec.get("url", "")).strip()
                if not url.startswith(("http://", "https://")):
                    continue
                headers = {str(k): str(v) for k, v in spec.get("headers", {}).items()} if isinstance(spec.get("headers"), dict) else {}
                out[str(name)] = {"transport": "http", "url": url, "headers": headers}
                continue
            command = str(spec.get("command", "")).strip()
            if not command:
                continue
            out[str(name)] = {
                "transport": "stdio",
                "command": command,
                "args": [str(a) for a in spec.get("args", []) if isinstance(a, (str, int, float))],
                "env": {str(k): str(v) for k, v in spec.get("env", {}).items()} if isinstance(spec.get("env"), dict) else {},
            }
    return out


# ---------------------------------------------------------------- 基类：协议层共用


class MCPServerBase:
    """握手、工具表、call 解析全部共用；子类只实现传输（_request/_notify/stop）。"""

    def __init__(self, name: str) -> None:
        self.name = name
        self.lock = threading.Lock()  # JSON-RPC 串行化（stdio 进程流 / HTTP 会话都要求）
        self._next_id = 0
        self.tools: list[MCPTool] = []
        self.prompts: list[MCPPrompt] = []
        self.resources: list[MCPResource] = []
        self.dead_reason = ""  # 非空 = 服务器不可用

    # ---- 子类实现的传输原语 ----

    def _request(self, method: str, params: dict, timeout: float) -> dict:
        raise NotImplementedError

    def _notify(self, method: str) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        pass

    # ---- 共用的协议层 ----

    def start(self) -> None:
        """握手 + 按能力拉取 tools / prompts / resources。失败记 dead_reason 不抛。"""
        try:
            init = self._request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            }, timeout=HANDSHAKE_TIMEOUT)
            self._notify("notifications/initialized")
            caps = init.get("capabilities") or {}

            listing = self._request("tools/list", {}, timeout=HANDSHAKE_TIMEOUT)
            self.tools = [
                MCPTool(
                    server=self.name,
                    name=str(t.get("name", "")),
                    description=str(t.get("description", "")),
                    parameters=t.get("inputSchema") or {"type": "object", "properties": {}},
                )
                for t in (listing.get("tools") or []) if t.get("name")
            ]

            # prompts：服务器声明了才拉（当本地技能用）
            if isinstance(caps.get("prompts"), dict):
                try:
                    data = self._request("prompts/list", {}, timeout=HANDSHAKE_TIMEOUT)
                    self.prompts = [
                        MCPPrompt(
                            server=self.name,
                            name=str(p.get("name", "")),
                            description=str(p.get("description", "")),
                            arguments=tuple(
                                (str(a.get("name", "")), str(a.get("description", "")))
                                for a in (p.get("arguments") or []) if isinstance(a, dict)
                            ),
                        )
                        for p in (data.get("prompts") or []) if p.get("name")
                    ]
                except MCPServerError:
                    self.prompts = []  # 单一能力拉取失败不影响工具可用

            # resources：同上，声明了才拉
            if isinstance(caps.get("resources"), dict):
                try:
                    data = self._request("resources/list", {}, timeout=HANDSHAKE_TIMEOUT)
                    self.resources = [
                        MCPResource(
                            server=self.name,
                            uri=str(r.get("uri", "")),
                            name=str(r.get("name", "")),
                            description=str(r.get("description", "")),
                            mime_type=str(r.get("mimeType", "")),
                        )
                        for r in (data.get("resources") or []) if r.get("uri")
                    ]
                except MCPServerError:
                    self.resources = []
        except Exception as exc:  # noqa: BLE001 - 服务器问题不能拖垮主循环
            self.dead_reason = f"{type(exc).__name__}: {exc}"
            self.stop()

    @staticmethod
    def _check_response(msg: dict, name: str) -> dict:
        if "error" in msg:
            err = msg["error"]
            raise MCPServerError(f"MCP 错误[{err.get('code')}]: {err.get('message')}")
        return msg["result"]

    def schemas(self) -> list[dict]:
        out = [
            {
                "type": "function",
                "function": {"name": t.qualified, "description": t.description or f"MCP 工具 {t.name}（服务器 {self.name}）", "parameters": t.parameters},
            }
            for t in self.tools
        ]
        # 资源读工具：每个资源一个零参只读入口，description 带上 uri 与类型
        for r in self.resources:
            desc = f"读取 MCP 资源 {r.uri}"
            if r.description:
                desc += f"：{r.description}"
            if r.mime_type:
                desc += f"（{r.mime_type}）"
            out.append({
                "type": "function",
                "function": {"name": r.qualified, "description": desc, "parameters": {"type": "object", "properties": {}}},
            })
        return out

    def read_resource(self, uri: str) -> tuple[bool, str]:
        """resources/read：contents[].text 拼接；uri 不在清单时直接返回错误。"""
        known = {r.uri for r in self.resources}
        if known and uri not in known:
            return False, f"[error] 资源不在服务器清单里: {uri}"
        result = self._request("resources/read", {"uri": uri}, timeout=CALL_TIMEOUT)
        parts = [str(c.get("text", "")) for c in (result.get("contents") or []) if isinstance(c, dict)]
        text = "\n".join(p for p in parts if p)
        if not text:
            return False, f"[error] 资源 {uri} 返回空内容（可能是二进制，MCP blob 暂不支持）"
        return True, text

    def get_prompt(self, name: str, args: dict | None = None) -> tuple[bool, str]:
        """prompts/get：messages[].content.text 拼接为技能正文。"""
        prompt = next((p for p in self.prompts if p.name == name), None)
        if prompt is None:
            return False, f"[error] 服务器 {self.name} 没有提示词 {name}"
        result = self._request("prompts/get", {"name": name, "arguments": args or {}}, timeout=CALL_TIMEOUT)
        parts = [
            str(m.get("content", {}).get("text", ""))
            for m in (result.get("messages") or [])
            if isinstance(m, dict) and isinstance(m.get("content"), dict)
        ]
        text = "\n\n".join(p for p in parts if p)
        return (True, text) if text else (False, f"[error] 提示词 {name} 返回空内容")

    def call(self, tool: str, args: dict) -> tuple[bool, str]:
        """按裸工具名调用，返回 (ok, text)。content[].text 拼接；isError 转 [error]。"""
        result = self._request("tools/call", {"name": tool, "arguments": args}, timeout=CALL_TIMEOUT)
        parts = [str(item.get("text", "")) for item in (result.get("content") or []) if isinstance(item, dict)]
        text = "\n".join(p for p in parts if p) or json.dumps(result, ensure_ascii=False)[:2000]
        if result.get("isError"):
            return False, f"[error] {text}"
        return True, text


def _iter_sse_data(body: str):
    """SSE 响应解析：yield 每条 data: 行的 JSON（event 行忽略，MCP 的响应都走 message）。"""
    for line in body.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload and payload != "[DONE]":
                try:
                    yield json.loads(payload)
                except json.JSONDecodeError:
                    continue


# ---------------------------------------------------------------- stdio 传输


class MCPServerStdio(MCPServerBase):
    """stdio 传输：一个子进程 + `\\n` 分帧 JSON（v0.5.0 原实现搬迁）。"""

    def __init__(self, name: str, command: str, args: list[str] | None = None,
                 env: dict | None = None, cwd: Path | None = None) -> None:
        super().__init__(name)
        self.command = command
        self.args = args or []
        self.env = env or {}
        self.cwd = cwd
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        """spawn 子进程后再走基类握手。"""
        try:
            full_env = {**os.environ, **self.env, "PYTHONIOENCODING": "utf-8"}
            self.proc = subprocess.Popen(
                [self.command, *self.args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,  # 服务器自身日志不进协议流
                env=full_env,
                cwd=str(self.cwd) if self.cwd else None,
            )
        except Exception as exc:  # noqa: BLE001
            self.dead_reason = f"{type(exc).__name__}: {exc}"
            self.stop()
            return
        super().start()

    def _send(self, payload: dict) -> None:
        if not self.proc or not self.proc.stdin:
            raise MCPServerError(f"MCP 服务器 {self.name} 未运行")
        self.proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def _read_response(self, want_id: int, timeout: float) -> dict:
        """逐行读 stdout，取 id 匹配的 response；notification 行丢弃。"""
        if not self.proc or not self.proc.stdout:
            raise MCPServerError(f"MCP 服务器 {self.name} 未运行")
        # 按行读会阻塞——用线程 + 超时组合：读线程把结果放进队列
        import queue as _q

        out: "queue.Queue[dict | None]" = _q.Queue()

        def reader():
            try:
                for line in self.proc.stdout:  # type: ignore[union-attr]
                    line = line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if msg.get("id") == want_id and ("result" in msg or "error" in msg):
                        out.put(msg)
                        return
            except Exception:  # noqa: BLE001
                pass
            out.put(None)

        threading.Thread(target=reader, daemon=True).start()
        try:
            msg = out.get(timeout=timeout)
        except Exception as exc:  # queue.Empty
            raise MCPServerError(f"MCP 服务器 {self.name} 响应超时（{timeout}s）") from exc
        if msg is None:
            raise MCPServerError(f"MCP 服务器 {self.name} 已退出或未返回响应")
        return msg

    def _request(self, method: str, params: dict, timeout: float) -> dict:
        with self.lock:
            self._next_id += 1
            rid = self._next_id
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            return self._check_response(self._read_response(rid, timeout), self.name)

    def _notify(self, method: str) -> None:
        with self.lock:
            self._send({"jsonrpc": "2.0", "method": method})

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        finally:
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if pipe:
                        pipe.close()
                except Exception:  # noqa: BLE001
                    pass


# 兼容旧名（v0.5.0 的对外名字）
MCPServerClient = MCPServerStdio


# ---------------------------------------------------------------- HTTP 传输


class MCPServerHTTP(MCPServerBase):
    """StreamableHTTP 传输：每条消息一个 POST，响应 JSON 或 SSE 都解析。"""

    def __init__(self, name: str, url: str, headers: dict | None = None) -> None:
        super().__init__(name)
        self.url = url
        self.headers = dict(headers or {})
        self.session_id = ""  # initialize 响应头的 Mcp-Session-Id

    def _post(self, payload: dict, timeout: float) -> tuple[dict | None, str]:
        """发一条消息。返回 (response 消息或 None（纯通知）, 原始响应体)。

        服务器返回 application/json → 单条消息；text/event-stream → SSE，
        取第一个 id 匹配的 response。
        """
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.headers,
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                session = resp.headers.get("Mcp-Session-Id")
                if session:
                    self.session_id = session
                ctype = (resp.headers.get("Content-Type") or "").lower()
                text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise MCPServerError(f"HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise MCPServerError(f"连接失败: {exc.reason}") from exc

        if "text/event-stream" in ctype:
            for msg in _iter_sse_data(text):
                if msg.get("id") == payload.get("id") and ("result" in msg or "error" in msg):
                    return msg, text
            return None, text  # 流里没有匹配响应（如只有通知）
        try:
            return json.loads(text), text
        except json.JSONDecodeError:
            return None, text

    def _request(self, method: str, params: dict, timeout: float) -> dict:
        with self.lock:
            self._next_id += 1
            rid = self._next_id
            payload = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
            msg, _ = self._post(payload, timeout)
            if msg is None:
                raise MCPServerError(f"MCP 服务器 {self.name} 响应中没有 id={rid} 的结果")
            return self._check_response(msg, self.name)

    def _notify(self, method: str) -> None:
        try:
            with self.lock:
                self._post({"jsonrpc": "2.0", "method": method}, timeout=HANDSHAKE_TIMEOUT)
        except MCPServerError:
            pass  # 通知是尽力而为：有些服务器对 notifications 返回 202/空体，不影响后续


# ---------------------------------------------------------------- 管理器


class MCPManager:
    """全部配置的 MCP 服务器：启动、聚合 schema、按限定名分发、统一关闭。

    config（v0.5.3 插件合并后的配置）不为 None 时优先使用；否则读 settings.json。
    """

    def __init__(self, workspace: Path, config: dict[str, dict] | None = None) -> None:
        self.workspace = workspace
        self.clients: dict[str, MCPServerBase] = {}
        self._config_override = config
        self.started_config: dict[str, dict] = {}  # start_all 时快照，/mcp 列表用
        self.start_failures: list[str] = []  # “名字: 原因” 条目，连接失败的服务器不进 clients

    def start_all(self, workspace: Path | None = None) -> list[str]:
        """按配置连接全部服务器（stdio=spawn，http=握手），返回启动失败列表。"""
        config = self._config_override if self._config_override is not None else load_mcp_config(workspace or self.workspace)
        self.started_config = dict(config)
        self.start_failures = []
        failures: list[str] = []
        for name, spec in config.items():
            if spec["transport"] == "http":
                client: MCPServerBase = MCPServerHTTP(name, spec["url"], spec.get("headers"))
            else:
                client = MCPServerStdio(name, spec["command"], spec["args"], spec.get("env"), cwd=self.workspace)
            client.start()
            if client.dead_reason:
                failures.append(f"{name}: {client.dead_reason}")
            else:
                self.clients[name] = client
        self.start_failures = failures
        return failures

    def schemas(self) -> list[dict]:
        out: list[dict] = []
        for client in self.clients.values():
            out.extend(client.schemas())
        return out

    def tool_names(self) -> set[str]:
        return {t.qualified for c in self.clients.values() for t in c.tools}

    def all_prompt_specs(self) -> list[dict]:
        """全部服务器的提示词，换算成本地技能同构的规格（供技能索引并入）。"""
        return [
            {"name": f"{p.server}/{p.name}", "description": p.description, "mcp_prompt": True}
            for c in self.clients.values() for p in c.prompts
        ]

    def all_resource_specs(self) -> list[dict]:
        """全部服务器的资源（供系统提示索引行）。"""
        return [
            {"qualified": r.qualified, "uri": r.uri, "name": r.name, "description": r.description, "mime": r.mime_type}
            for c in self.clients.values() for r in c.resources
        ]

    def get_prompt(self, indexed_name: str) -> tuple[bool, str]:
        """技能索引名 "<server>/<prompt>" → prompts/get。供 skill_read 分流。"""
        server, sep, prompt = indexed_name.partition("/")
        if not sep:
            return False, f"[error] MCP 提示词名应为 <服务器>/<名字>: {indexed_name}"
        client = self.clients.get(server)
        if client is None:
            return False, f"[error] MCP 服务器 {server} 未连接"
        try:
            return client.get_prompt(prompt, {})
        except Exception as exc:  # noqa: BLE001
            return False, f"[error] 提示词拉取失败: {exc}"

    def call(self, qualified: str, args: dict) -> tuple[bool, str]:
        """按限定名 mcp__<server>__<tool|res_xxx> 分发。未知名/死服务器返回 [error]。"""
        if not qualified.startswith(MCP_PREFIX):
            return False, f"[error] 不是 MCP 工具名: {qualified}"
        rest = qualified[len(MCP_PREFIX):]
        server, sep, tool = rest.partition("__")
        if not sep:
            return False, f"[error] MCP 工具名格式应为 mcp__<server>__<tool>: {qualified}"
        client = self.clients.get(server)
        if client is None:
            available = "、".join(sorted(self.clients)) or "（无已连接服务器）"
            return False, f"[error] MCP 服务器 {server} 未连接。已连接：{available}"
        if client.dead_reason:
            return False, f"[error] MCP 服务器 {server} 已不可用: {client.dead_reason}"
        try:
            if tool.startswith(RES_TOOL_PREFIX):
                # 资源读工具：限定名后半是资源 uri 的转写；拿清单里匹配的那个资源读
                wanted = tool[len(RES_TOOL_PREFIX):]
                for resource in client.resources:
                    import re as _re

                    if _re.sub(r"[^\w]+", "_", resource.uri).strip("_") == wanted:
                        return client.read_resource(resource.uri)
                return False, f"[error] 资源不在清单里: {tool}"
            return client.call(tool, args)
        except Exception as exc:  # noqa: BLE001 - 服务器异常不能打断主循环
            return False, f"[error] MCP 调用失败: {exc}"

    def close(self) -> None:
        for client in self.clients.values():
            client.stop()
        self.clients.clear()

    def summary(self) -> str:
        if not self.clients:
            return "（未配置或未连接 MCP 服务器）"
        parts = []
        for name, client in sorted(self.clients.items()):
            kind = "http" if isinstance(client, MCPServerHTTP) else "stdio"
            parts.append(f"{name}（{kind}，{len(client.tools)} 工具）")
        return "、".join(parts)

    def status(self) -> list[dict]:
        """全部已配置服务器一行一条（/mcp 列表用）：连接上的带数量，没连上的带原因。"""
        rows: list[dict] = []
        for name, spec in self.started_config.items():
            client = self.clients.get(name)
            reason = client.dead_reason if client and client.dead_reason else ""
            if not client:
                reason = next((f[f.index(":") + 2:] for f in self.start_failures if f.startswith(name + ":")), "")
            rows.append({
                "name": name,
                "transport": spec.get("transport", "stdio"),
                "connected": client is not None,
                "tools": len(client.tools) if client else 0,
                "prompts": len(client.prompts) if client else 0,
                "resources": len(client.resources) if client else 0,
                "reason": reason,
            })
        return rows


def build_mcp_prompt(server: str, tool_names: "list[str] | tuple[str, ...]", task: str) -> str:
    """/mcp <服务器> 命令的提示词：指定该服务器的工具为主力（纯函数，便于单测）。"""
    task = task.strip()
    names = list(tool_names)
    preview = "、".join(names[:12]) or "（握手成功但没暴露工具）"
    more = f" 等 {len(names)} 个" if len(names) > 12 else ""
    mission = f"任务：{task}" if task else "当前没有附带具体任务：先查看这些工具的用途，若上下文里已有待办就按它处理；没有则向我确认要做什么"
    return (
        f"请优先使用 MCP 服务器「{server}」的工具完成本次任务：{preview}{more}\u3002"
        "这步以它的能力为主，需要补位时才用内置工具；参数拿不准就先说明意图再调用。\n"
        f"{mission}")
