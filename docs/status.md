# MiniAgent 开发状态

> 基准版本：**v0.2.0**（2026-12-11），对应提交 `1638ddb`
> 代码规模：实现 2,891 行 + 测试 708 行，零第三方依赖，55 个离线用例全绿
> 本文记录"现在在哪"，当前执行流程见 [architecture.md](architecture.md)，
> 下一步去哪见 [roadmap.md](roadmap.md)。

## 总体定位

零依赖的命令行编程智能体骨架：把「Agent 编程」的内核（Loop、工具 ACI、上下文工程、
权限沙箱、会话检查点）摊开在约 3,600 行标准库代码里，用来理解、教学与二次开发。
不是产品；模型随意换任意 OpenAI 兼容端点（天翼 MaaS / DeepSeek / Qwen / Ollama / vLLM）。

## 能力盘点（按"任务编排四件事"框架）

| 层级 | 强度 | 现状 |
| --- | --- | --- |
| 上下文路由 | **强** | read_file 已读追踪（edit 强制先读）、grep/list 防整仓读入、工具输出头尾截断（60%/40%，12k 上限）、按不可切分单元压缩（保任务头＋最近窗口）、AGENTS.md 项目约定注入、**跨对话记忆注入（MEMORY.md + 近 2 天会话日志）** |
| 工具暴露 | **强** | 10 工具 + JSON Schema（含跨对话记忆 memory_append / memory_read）；三层权限 deny > ask > allow，硬拒绝（rm -rf / 密钥文件）、高风险逐次确认（force push / curl 管道）、会话级"总是允许"、deny_globs 敏感路径、工作区路径沙箱、同一调用连续 3 次熔断 |
| 验证回路 | **弱** | 仅靠系统提示词要求"改完跑测试"，无强制钩子——模型不跑也不会被拦（这是 roadmap 一期第一项） |
| 状态与隔离 | **中** | 写前检查点 + `/undo`、`--resume` 会话恢复、`--plan` 只读模式、max_turns 与重复熔断兜底；无 worktree 并行、无子代理、无会话 fork |

## 记忆系统（三级）

| 级别 | 范围 | 实现 |
| --- | --- | --- |
| 短期 | 当前上下文窗口内 | `context.compact`：token 超预算自动压缩，保任务头 + 最近窗口 |
| 中期 | 单次会话跨轮次 | `session.py`：messages 快照 + `--resume` + 检查点 `/undo` |
| **长期** | **跨对话、跨进程** | `memory.py`（新增）：`.mini-agent/memory/MEMORY.md`（模型追加长期要点）+ 每日会话日志（会话结束自动确定性摘录）+ 新对话启动自动注入 |

**过滤策略（宁缺毋滥，防记忆膨胀）**：

- `memory_append` 有两道门：闲聊/寒暄直接拒收；重复内容跳过；工具描述明确告知"临时状态、闲聊、代码里一眼能看出的事实、敏感信息不要记"
- 会话日志只记有价值会话：无工具调用且无有效任务的纯闲聊会话整体舍弃
- 注入上限：MEMORY.md 8k、近期日志 4k 字符，超出取尾保新

目录约定（项目根，git 忽略）：`.mini-agent/memory/`（长期记忆与日志）、`sessions/`（会话数据）、`tmp/`（agent 临时产物）；旧 `.agent/sessions` 兼容回退。

## 模块与行数（v0.2.0 实测）

```
miniagent/
  loop.py      257 行  Agent Loop、系统提示词、审批        ← 编排心脏
  tools.py     408 行  8 个工具 + JSON Schema
  policy.py    182 行  权限决策、路径沙箱、危险命令分级
  context.py   192 行  token 估算、截断、压缩、协议清理
  session.py   103 行  JSONL 事件日志、快照、检查点、undo
  editor.py    546 行  输入框（边框、原始键事件、补全、历史、软折行）
  cli.py       217 行  命令行与 REPL、斜杠命令分发
  tui.py       185 行  终端输出层（banner、工具行、思考状态、footer）
  markdown.py  163 行  流式 Markdown 渲染
  theme.py     184 行  颜色、CJK 宽字符、折行
  highlight.py  96 行  代码块语法高亮（py/js/ts/json/bash）
  commands.py   60 行  斜杠命令表与补全
  config.py    120 行  配置加载（根目录定位 + 旧路径回退 + 未知键提示）
  llm.py       167 行  OpenAI 兼容客户端（SSE / tool_calls）
tests/
  test_core.py           277 行  22 用例（策略/工具/压缩/端到端循环）
  test_tui.py            269 行  28 用例（排版/高亮/思考/键码翻译/编辑器）
  test_editor_screen.py  162 行   5 用例（终端模拟器验证重绘与滚动）
```

## 已交付（按版本）

**v0.1.0（2026-12-11）**
- Agent Loop：流式输出 → tool_calls → 执行 → 回灌 → 循环
- 8 工具：read/write/edit/list/grep/shell/todo_write/todo_read
- 三层权限与路径沙箱；上下文估算与压缩；JSONL 会话与检查点 `/undo`

**v0.2.0（2026-12-11）**
- 自绘 TUI 全套：边框输入框、流式 Markdown、CJK 折行悬挂缩进、
  代码语法高亮、折叠式思考状态（`/think` 切换）、工具调用节点式渲染
- 键位语义：回车发送、Ctrl/Shift+回车换行（Windows 走 `ReadConsoleInputW`
  原始键事件区分修饰键）、Tab 补全菜单、↑↓ 历史
- 斜杠命令 11 条；配置迁移根目录 `config.json`（git 忽略），17 项配置与样例同步

**v0.2.1（2026-12-11，未发 tag）**

- 跨对话长期记忆（`memory.py`）：`memory_append` / `memory_read` 工具、`/memory` 命令、
  新对话自动注入 MEMORY.md 与近期会话日志、会话结束自动写每日日志
- 记忆过滤：闲聊/寒暄拒收、重复跳过、纯闲聊会话不写日志（宁缺毋滥）
- `.mini-agent/` 目录约定：memory / sessions / tmp 三类分目录；
  会话目录自 `.agent/sessions` 迁入并兼容回退

## 明确没有的（刻意不做，见 roadmap）

子代理、Hooks、Skills、MCP、自定义文件命令、worktree 并行、WebFetch/WebSearch、
项目级权限规则文件、会话列表与 fork、LSP/tree-sitter 索引、OS 级沙箱、prompt caching、
辅助模型摘要、评测集。

## 质量基线

- 55 个离线用例（`python -m unittest discover -s tests`），无需 API Key
- 端到端冒烟：本地假 SSE 服务驱动真实 CLI，验证流式解析 → 工具调用 → 落盘
- 排版审计脚本：模型风格输出逐行断言宽度 ≤ 80 列、无残留 Markdown 标记
- 密钥安全：`config.json` 被 `.gitignore` 排除，入库前有 `check-ignore` + `ls-files` 双验

## 仓库

- 远程：github.com/Sogrey/MiniAgent（main 与 dev 同步于 v0.2.0，tag `v0.2.0`）
- 分支约定：dev 为工作分支，main 保持稳定；提交遵循 Conventional Commits

