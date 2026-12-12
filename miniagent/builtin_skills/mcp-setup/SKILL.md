---
name: mcp-setup
description: 接入 MCP 服务器的方法论。当用户想接入外部 MCP 工具服务器时使用——触发词如"接一个 MCP""帮我配置 mcp server"，用户可能给自然语言（url/协议/key）或直接贴一段 JSON 配置。
---

# 接入 MCP 服务器

用户的诉求无非两种：口头描述（"帮我接个 xx 服务，地址 xxx，key 是 xxx"）
或贴一段现成 JSON。你的任务是把它归一成 MiniAgent 的 `mcp_servers`
配置，安全合入 settings.json，并说清验证方式。

## 配置位置与格式

`.mini-agent/settings.json`（工作区根，已在 .gitignore 内，key 不入库）：

```json
{
  "mcp_servers": {
    "语义化名字": {
      "type": "http",
      "url": "https://example.com/mcp",
      "headers": {"Authorization": "Bearer sk-xxxx"}
    },
    "另一个名字": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/data"],
      "env": {"OPTIONAL_VAR": "value"}
    }
  }
}
```

判断规则（一条就够）：

| 用户信息里有 | 归一结果 |
| --- | --- |
| url（http/https） | `{"type": "http", "url": ..., "headers": {...}}`；type 写死 `http`，不写 sse/streamablehttp |
| command / "跑个命令" / npx / uvx | `{"command": ..., "args": [...], "env": {...}}`（省略 type 默认 stdio） |
| key / token | http 放 `headers.Authorization: "Bearer <key>"`；stdio 放 `env` |
| 什么都没有 | 别猜，向用户要：地址或命令二选一 |

## 处理用户贴的 JSON

常见三种形态，逐一识别（**先判断整体结构再动手**）：

1. 本项目格式：顶层有 `mcp_servers`（下划线）——直接合入即可
2. Claude Code 等工具的格式：顶层有 `mcpServers`（驼峰）——键名不同，
   条目内 `type: "sse"` / `"streamable-http"` 都按 http 处理
   （本项目加载器 `mcp_servers` 与 `mcpServers` 都能读，
   但写入时统一用本项目的 `mcp_servers` 下划线格式）
3. 单条服务器：直接就是 `{"command": ..., "args": [...]}` 或 `{"url": ...}`
   ——需要你起一个语义化名字（用户提过名字就用用户的）

## 写入步骤（保留现场最重要）

1. `read_file .mini-agent/settings.json`——文件可能已存在且有 hooks /
   permissions 等其他配置，**绝不能丢**。不存在才新建。
2. 用 `edit_file` 精确插入/更新 `mcp_servers` 段（保留其余键原样；
   服务器已存在时问用户覆盖还是改名）。
3. 复查：read_file 确认 JSON 合法、原有键未被破坏、
   url 以 http(s) 开头、stdio 条目 command 非空。
4. 告知生效与验证：
   - MCP 在**会话启动时**连接，配置后需**新开会话**生效
   - 启动提示应出现 `MCP 已连接：...`；失败会列出服务器名
   - 验证方式：让用户在新会话里随手用一个该服务器的工具
     （工具名为 `mcp__<名字>__<工具>`），或 `/config` 查看

## 安全与边界

- key/token 属敏感信息：只进 settings.json（已 gitignore），
  **永远不要**写进技能、README、提交或日志
- 用户贴的 env 里若有 API key，原样写入 `env`，不回显完整值到终端输出
  （引用时打码中间段）
- 不确定协议细节时如实说明"按 http 流式端点接入，连不上再调"，
  不要编造能力
