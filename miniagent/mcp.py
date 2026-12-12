"""MCP stdio 客户端（v0.5.0）：JSON-RPC 2.0 over subprocess，外部工具生态入口。

配置（.mini-agent/settings.json，workspace 根，团队共享）：

    {
      "mcp_servers": {
        "fs": {
          "command": "npx",
          "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]
        }
      }
    }

生命周期随会话：AgentLoop 创建时 spawn，close() 时终止。MCP 工具以
`mcp__<server>__<tool>` 名字注册进模型工具表（命名空间避免与内置工具撞名）。

协议（MCP stdio，newline 分帧的 UTF-8 JSON-RPC 2.0）：
  1. < initialize（protocolVersion / capabilities / clientInfo）
  2. > notifications/initialized
  3. < tools/list → 每个工具 {name, description, inputSchema} 转成 JSON Schema
  4. < tools/call {name, arguments} → content[].text 拼接回灌；isError 转 [error]

安全边界：服务器进程崩溃/超时不打断主循环（对应工具组整体下线并提示）；
调用结果走与内置工具相同的截断与审批管线；子代理不接入 MCP。
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

SETTINGS_FILE = ".mini-agent/settings.json"
MCP_PREFIX = "mcp__"
HANDSHAKE_TIMEOUT = 15.0
CALL_TIMEOUT = 60.0
PROTOCOL_VERSION = "2024-11-05"
CLIENT_INFO = {"name": "MiniAgent", "version": "0.5.0"}


@dataclass
class MCPTool:
    server: str
    name: str
    description: str = ""
    parameters: dict = field(default_factory=dict)

    @property
    def qualified(self) -> str:
        return f"{MCP_PREFIX}{self.server}__{self.name}"


class MCPServerError(Exception):
    pass


def load_mcp_config(workspace: Path) -> dict[str, dict]:
    """读 settings.json 的 mcp_servers。坏文件静默返回空（生态入口是增量能力）。"""
    path = workspace / SETTINGS_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    servers = data.get("mcp_servers") if isinstance(data, dict) else None
    out: dict[str, dict] = {}
    if isinstance(servers, dict):
        for name, spec in servers.items():
            if not isinstance(spec, dict) or not str(spec.get("command", "")).strip():
                continue
            out[str(name)] = {
                "command": str(spec["command"]),
                "args": [str(a) for a in spec.get("args", []) if isinstance(a, (str, int, float))],
                "env": {str(k): str(v) for k, v in spec.get("env", {}).items()} if isinstance(spec.get("env"), dict) else {},
            }
    return out


class MCPServerClient:
    """单个 MCP 服务器的 stdio 客户端：一个进程 + 一把读锁（JSON-RPC 串行化）。"""

    def __init__(self, name: str, command: str, args: list[str] | None = None,
                 env: dict | None = None, cwd: Path | None = None) -> None:
        self.name = name
        self.command = command
        self.args = args or []
        self.env = env or {}
        self.cwd = cwd
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self._next_id = 0
        self.tools: list[MCPTool] = []
        self.dead_reason = ""  # 非空 = 服务器不可用

    # ---------- 进程与协议 ----------

    def start(self) -> None:
        """spawn + 握手 + tools/list。任何失败都记 dead_reason 而不是抛异常。"""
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
            self._request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            }, timeout=HANDSHAKE_TIMEOUT)
            self._notify("notifications/initialized")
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
        except Exception as exc:  # noqa: BLE001 - 服务器问题不能拖垮主循环
            self.dead_reason = f"{type(exc).__name__}: {exc}"
            self.stop()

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
        if "error" in msg:
            err = msg["error"]
            raise MCPServerError(f"MCP 错误[{err.get('code')}]: {err.get('message')}")
        return msg["result"]

    def _request(self, method: str, params: dict, timeout: float) -> dict:
        with self.lock:
            self._next_id += 1
            rid = self._next_id
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            return self._read_response(rid, timeout)

    def _notify(self, method: str) -> None:
        with self.lock:
            self._send({"jsonrpc": "2.0", "method": method})

    # ---------- 对上层的能力 ----------

    def schemas(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {"name": t.qualified, "description": t.description or f"MCP 工具 {t.name}（服务器 {self.name}）", "parameters": t.parameters},
            }
            for t in self.tools
        ]

    def call(self, tool: str, args: dict) -> tuple[bool, str]:
        """按裸工具名调用，返回 (ok, text)。content[].text 拼接；isError 转 [error]。"""
        result = self._request("tools/call", {"name": tool, "arguments": args}, timeout=CALL_TIMEOUT)
        parts = [str(item.get("text", "")) for item in (result.get("content") or []) if isinstance(item, dict)]
        text = "\n".join(p for p in parts if p) or json.dumps(result, ensure_ascii=False)[:2000]
        if result.get("isError"):
            return False, f"[error] {text}"
        return True, text


class MCPManager:
    """全部配置的 MCP 服务器：启动、聚合 schema、按限定名分发、统一关闭。"""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.clients: dict[str, MCPServerClient] = {}

    def start_all(self, workspace: Path | None = None) -> list[str]:
        """按配置 spawn 全部服务器，返回“启动失败的 (名字, 原因)”列表。"""
        config = load_mcp_config(workspace or self.workspace)
        failures: list[str] = []
        for name, spec in config.items():
            client = MCPServerClient(name, spec["command"], spec["args"], spec["env"], cwd=self.workspace)
            client.start()
            if client.dead_reason:
                failures.append(f"{name}: {client.dead_reason}")
            else:
                self.clients[name] = client
        return failures

    def schemas(self) -> list[dict]:
        out: list[dict] = []
        for client in self.clients.values():
            out.extend(client.schemas())
        return out

    def tool_names(self) -> set[str]:
        return {t.qualified for c in self.clients.values() for t in c.tools}

    def call(self, qualified: str, args: dict) -> tuple[bool, str]:
        """按限定名 mcp__<server>__<tool> 分发。未知名/死亡服务器返回 [error]。"""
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
            parts.append(f"{name}（{len(client.tools)} 工具）")
        return "、".join(parts)
