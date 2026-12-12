# -*- coding: utf-8 -*-
"""测试用极简 MCP stdio 服务器：echo 与 calc 两个工具，外加 prompts / resources 能力。

独立进程运行（MiniAgent 通过 subprocess spawn），newline 分帧 JSON-RPC 2.0。
故意不依赖任何 SDK——它同时是「实现一个 MCP 服务器需要什么」的最小教学样例。
"""
import json
import sys

TOOLS = [
    {
        "name": "echo",
        "description": "原样返回输入文本",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string", "description": "要回显的文本"}},
            "required": ["text"],
        },
    },
    {
        "name": "calc",
        "description": "两数相加",
        "inputSchema": {
            "type": "object",
            "properties": {"a": {"type": "number"}, "b": {"type": "number"}},
            "required": ["a", "b"],
        },
    },
]


PROMPTS = [
    {
        "name": "code-review",
        "description": "代码审查提示词（逐项检查）",
        "arguments": [{"name": "focus", "description": "关注点，如并发/安全/性能"}],
    },
]

RESOURCES = [
    {
        "uri": "docs://readme",
        "name": "readme",
        "description": "服务器内置 README",
        "mimeType": "text/markdown",
    },
]


def send(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(tool: str, args: dict):
    if tool == "echo":
        return {"content": [{"type": "text", "text": f"echo: {args.get('text', '')}"}]}
    if tool == "calc":
        total = float(args.get("a", 0)) + float(args.get("b", 0))
        if total == int(total):
            total = int(total)
        return {"content": [{"type": "text", "text": str(total)}]}
    # 未知名：按 MCP 语义返回 isError
    return {"content": [{"type": "text", "text": f"未知工具 {tool}"}], "isError": True}


for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method", "")
    rid = msg.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}, "prompts": {}, "resources": {}},
            "serverInfo": {"name": "echo-server", "version": "1.0"},
        }})
    elif method == "notifications/initialized":
        pass  # 通知无响应
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
    elif method == "prompts/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"prompts": PROMPTS}})
    elif method == "prompts/get":
        focus = (msg.get("params", {}).get("arguments") or {}).get("focus", "")
        body = "请按以下维度逐项审查代码：正确性、边界、可读性、回归风险" + (f"；重点关注：{focus}" if focus else "")
        send({"jsonrpc": "2.0", "id": rid, "result": {"messages": [
            {"role": "user", "content": {"type": "text", "text": body}},
        ]}})
    elif method == "resources/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {"resources": RESOURCES}})
    elif method == "resources/read":
        uri = msg.get("params", {}).get("uri", "")
        if uri == "docs://readme":
            send({"jsonrpc": "2.0", "id": rid, "result": {"contents": [
                {"uri": uri, "mimeType": "text/markdown", "text": "# echo-server\n\n能力矩阵测试服务器，零依赖。"},
            ]}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32002, "message": f"Unknown resource: {uri}"}})
    elif method == "tools/call":
        send({"jsonrpc": "2.0", "id": rid, "result": handle(
            msg.get("params", {}).get("name", ""),
            msg.get("params", {}).get("arguments", {}) or {},
        )})
