# -*- coding: utf-8 -*-
"""测试用 MCP StreamableHTTP 服务器（stdlib http.server，零依赖）。

启动方式：python mcp_http_server.py [端口]（默认 8765），stdout 打印实际端口。
- 响应 initialize 返回 Mcp-Session-Id 响应头（测客户端会话回带）
- 响应体用 SSE（text/event-stream 的 data: {...}）——与主流托管 MCP 一致
- tools/call 前先推一条 progress 通知 data（测客户端按 id 取响应、忽略通知）
- 工具：echo / add / fail / session_id（返回握手时拿到的会话头）
"""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOOLS = [
    {
        "name": "echo",
        "description": "HTTP 回显",
        "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    },
    {
        "name": "add",
        "description": "HTTP 两数相加",
        "inputSchema": {"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}, "required": ["a", "b"]},
    },
    {
        "name": "fail",
        "description": "HTTP 主动失败（isError）",
        "inputSchema": {"type": "object", "properties": {"message": {"type": "string"}}, "required": ["message"]},
    },
    {
        "name": "session_id",
        "description": "返回本请求携带的 Mcp-Session-Id（验证会话管理）",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

SESSIONS: set[str] = set()
LOCK = threading.Lock()
NEXT_SESSION = [1000]

PROMPTS = [
    {
        "name": "deploy-check",
        "description": "HTTP 部署检查提示词",
        "arguments": [{"name": "env", "description": "目标环境"}],
    },
]

RESOURCES = [
    {
        "uri": "config://defaults",
        "name": "defaults",
        "description": "HTTP 服务器默认配置",
        "mimeType": "application/json",
    },
]


def _handle_call(tool: str, args: dict, session: str):
    if tool == "echo":
        return {"content": [{"type": "text", "text": f"http-echo: {args.get('text', '')}"}]}
    if tool == "add":
        total = float(args.get("a", 0)) + float(args.get("b", 0))
        total = int(total) if total == int(total) else total
        return {"content": [{"type": "text", "text": str(total)}]}
    if tool == "fail":
        return {"content": [{"type": "text", "text": f"HTTP 失败: {args.get('message', '')}"}], "isError": True}
    if tool == "session_id":
        return {"content": [{"type": "text", "text": session or "(无会话头)"}]}
    return {"content": [{"type": "text", "text": f"未知工具 {tool}"}], "isError": True}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # 静音访问日志
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            msg = json.loads(self.rfile.read(length).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self.send_error(400, "bad json")
            return

        method = msg.get("method", "")
        rid = msg.get("id")

        # 通知：按 StreamableHTTP 语义最小响应
        if rid is None:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if method == "initialize":
            with LOCK:
                NEXT_SESSION[0] += 1
                session = f"sess-{NEXT_SESSION[0]}"
                SESSIONS.add(session)
        elif method == "tools/call":
            session = self.headers.get("Mcp-Session-Id") or ""
            if session and session not in SESSIONS:
                # 会话失效：404（客户端把服务器标记下线）
                self.send_error(404, "session expired")
                return
        else:
            session = ""

        # 计算结果
        if method == "initialize":
            result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}, "prompts": {}, "resources": {}}, "serverInfo": {"name": "http-test", "version": "1.0"}}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "prompts/list":
            result = {"prompts": PROMPTS}
        elif method == "prompts/get":
            env = (msg.get("params", {}).get("arguments") or {}).get("env", "")
            result = {"messages": [{"role": "user", "content": {"type": "text", "text": f"部署前检查清单（环境：{env or '未指定'}）：测试绿 / 版本号同步 / tag 已打"}}]}
        elif method == "resources/list":
            result = {"resources": RESOURCES}
        elif method == "resources/read":
            uri = msg.get("params", {}).get("uri", "")
            if uri == "config://defaults":
                result = {"contents": [{"uri": uri, "mimeType": "application/json", "text": '{"timeout": 30, "retries": 2}'}]}
            else:
                body = json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32002, "message": f"Unknown resource: {uri}"}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(f"event: message\ndata: {body.decode()}\n\n".encode())
                return
        elif method == "tools/call":
            params = msg.get("params", {}) or {}
            result = _handle_call(params.get("name", ""), params.get("arguments", {}) or {}, session)
        elif method == "ping":
            result = {}
        else:
            result = None

        if result is None:
            body = json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"no method {method}"}}).encode()
        else:
            # SSE 响应：先推一条通知 data，再推正式响应 data（测客户端过滤）
            lines = [
                f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'method': 'notifications/progress', 'params': {'progress': 50}}, ensure_ascii=False)}\n\n",
                f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': result}, ensure_ascii=False)}\n\n",
            ]
            body = ("".join(lines)).encode("utf-8")

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        if method == "initialize" and session:
            self.send_header("Mcp-Session-Id", session)
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    actual = server.server_address[1]
    print(actual, flush=True)  # 父进程读这行拿端口
    server.serve_forever()


if __name__ == "__main__":
    main()
