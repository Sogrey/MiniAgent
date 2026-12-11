# MiniAgent 开发状态

> 基准版本：**v0.3.2 + P0**（2026-12-12，含评测集/只读并行/快检扩展，合并于 74efbf2）
> 代码规模：实现 ~4,050 行 + 测试 ~1,570 行 + 评测 490 行，零第三方依赖，116 个离线用例全绿
> 本文记录"现在在哪"，当前执行流程见 [architecture.md](architecture.md)，
> 下一步去哪见 [roadmap.md](roadmap.md)，能力短板基准见 [radar.md](radar.md)。

## 总体定位

零依赖的命令行编程智能体骨架：把「Agent 编程」的内核（Loop、工具 ACI、上下文工程、
权限沙箱、会话检查点、生命周期钩子、长期记忆）摊开在约 5,400 行标准库代码里，
用来理解、教学与二次开发。不是产品；模型可随意换任意 OpenAI 兼容端点（天翼 MaaS / DeepSeek / Qwen / Ollama / vLLM）。

## 能力雷达（八维，2026-12-12 评估）

> 10 分制，对标 Claude Code 同维度能力（9-9.5 分档）。作为后续优化的基准参考：
> 每个大版本（0.x.0）发布后复评一次，雷达图更新在 `evals/README.md` 基线表配套记录。

```
维度          得分   对标   已达标                              失分点
─────────────────────────────────────────────────────────────────────────────
上下文路由     8.0    9.5   已读追踪/截断/单元压缩/记忆注入       prompt caching、辅助模型摘要、子代理分治
工具暴露       8.5    9.5   11 工具/三层权限/只读并行/熔断        无 MCP 外部工具、无 task 派发
验证回路       7.0    9.0   5 钩子/写后快检(py,json,toml)         无默认 lint/test 钩子、无多代理交叉审查
状态与隔离     7.0    9.5   检查点/undo/轮次快照/rewind/fork/switch 无子代理、无 worktree 并行、无中断续跑
记忆系统       8.0    8.0   三级记忆闭环/增量落盘/读写过滤         无自动归并去重、无遗忘机制
终端交互       8.5    9.0   自绘 TUI 全套/思考直显/工具树形合并    无图片展示、无 diff 着色视图
质量基建       8.0    9.0   116 单测 + 16 题评测集                评测题偏易无区分度、无轨迹回放
生态接入       2.0    9.5   仅 web_fetch                         无 MCP / Skills / Plugins / WebSearch
─────────────────────────────────────────────────────────────────────────────
```

**结论（优化优先级的依据）**：

1. **生态接入 2 分——断崖式最弱**。MCP / Skills / Plugins 整块缺失，工具只能是自己写的
   11 个。对应 roadmap 三期（v0.5.x）；MCP stdio 是生态维度的唯一入口。
2. **状态与隔离 / 验证回路并列第二梯（各 7 分）**，共同缺口是**子代理**：探索类任务不能
   派工（隔离缺失），也没有第二双眼睛审查（验证缺失）。Subagents 是唯一能同时抬两维的
   杠杆点，对应 roadmap 二期首项（约 300 行）。
3. 单代理内核（其余六维 8-8.5）已均衡且接近对标水平，后续维护性打磨优先级低于补短板。

### 评分方法（复评时沿用）

- 每维 10 分制，以 Claude Code 同维度公开能力为 9-9.5 分锚点
- 评分只认**已落地并验证**的能力（代码 + 测试 + docs + 真实任务用过）；
  roadmap 上的不算分
- 复评时机：每个 0.x.0 版本发布后；重大能力（Subagents / MCP）落地单独补评

## 能力盘点（按"任务编排四件事"框架）

| 层级 | 强度 | 现状 |
| --- | --- | --- |
| 上下文路由 | **强** | read_file 已读追踪（edit 强制先读）、grep/list 防整仓读入、工具输出头尾截断（60%/40%，12k 上限）、按不可切分单元压缩（保任务头＋最近窗口）、AGENTS.md 项目约定注入、**跨对话记忆注入（MEMORY.md + 近 2 天会话日志）** |
| 工具暴露 | **强** | 11 工具 + JSON Schema（记忆 memory_append/memory_read + **web_fetch**）；三层权限 deny > ask > allow，硬拒绝（rm -rf / 密钥文件）、高风险逐次确认（force push / curl 管道）、会话级"总是允许"、deny_globs 敏感路径、工作区路径沙箱、同一调用连续 3 次熔断 |
| 验证回路 | **中+** | **Hooks 已落地**：5 生命周期钩子，PreToolUse 退出码 2 可拦截、PostToolUse 退出码 1 可回灌提示；无配置零开销；反馈终端黄色可见；**写后快检**（.py 语法检查失败立即回灌）；差默认 lint/test 钩子 |
| 状态与隔离 | **中+** | 写前检查点 + `/undo`、`--resume` 恢复、**`/sessions` 列表 + `/fork` 分叉**、**轮次快照 `/tree` `/rewind`（默认对话+文件回退，chat 仅对话）**、`/changes`、`--plan` 只读模式、max_turns 与重复熔断兜底；无 worktree 并行、无子代理 |

## 记忆系统（三级）

| 级别 | 范围 | 实现 |
| --- | --- | --- |
| 短期 | 当前上下文窗口内 | `context.compact`：token 超预算自动压缩，保任务头 + 最近窗口 |
| 中期 | 单次会话跨轮次 | `session.py`：messages 快照 + `--resume` + 检查点 `/undo` + **轮次快照 `/tree` `/rewind`（默认对话+文件回退，chat 仅对话）** |
| **长期** | **跨对话、跨进程** | `memory.py`：`.mini-agent/memory/MEMORY.md`（模型追加长期要点：决策、踩坑、用户习惯、收益）+ 每日会话日志 + 新对话启动自动注入 |

**过滤策略（宁缺吣滥，防记忆膨胀）**：

- `memory_append` 有两道门：闲聊/寒暄直接拒收；重复内容跳过；工具描述明确告知"临时状态、闲聊、代码里一眼能看出的事实、敏感信息不要记"
- 会话日志只记关键信息（任务 / 动作 / 结果 / tokens）：不搬工具结果预览，
  同工具相邻调用合并计数（`read_file × 2(a.py、b.py)`），失败调用标记 ✗，
  纯闲聊会话/轮次整体舍弃
- 写入时机：每轮结束立即迫盘（`SessionLog.log_turn`）——强杀、断电最多丢当前轮；
  退出时 `close()` 补结果与 tokens 行
- 注入上限：MEMORY.md 8k、近期日志 4k 字符，超出取尾保新

目录约定（项目根，git 忽略）：`.mini-agent/memory/`（长期记忆与日志）、`sessions/`（会话数据）、`tmp/`（agent 临时产物）；旧 `.agent/sessions` 兼容回退。

## 模块与行数（v0.3.0 实测）

```
miniagent/
  loop.py         335 行  Agent Loop、系统提示词、审批、钩子接入   ← 编排心脏
  tools.py        520 行  11 个工具 + JSON Schema
  policy.py       186 行  权限决策、路径沙箱、危险命令分级
  context.py      193 行  token 估算、截断、压缩、协议清理
  session.py      299 行  JSONL 事件日志、快照、检查点、列表/fork
  editor.py       546 行  输入框（边框、原始键事件、补全、历史、软折行）
  cli.py          358 行  命令行与 REPL、斜杠命令分发
  tui.py          224 行  终端输出层（banner、工具树形合并、思考直显、footer）
  markdown.py     163 行  流式 Markdown 渲染
  theme.py        184 行  颜色、CJK 宽字符、折行
  highlight.py     96 行  代码块语法高亮（py/js/ts/json/bash）
  commands.py      80 行  斜杠命令表与补全
  config.py       124 行  配置加载（根目录定位 + 旧路径回退 + 未知键提示）
  llm.py          167 行  OpenAI 兼容客户端（SSE / tool_calls）
  memory.py       239 行  跨对话长期记忆（MEMORY.md + 每日日志增量落盘）
  hooks.py        159 行  生命周期钩子（5 事件、退出码语义、零开销）
  filecommands.py  75 行  .mini-agent/commands 文件命令加载
```

测试：`test_core.py` 31 / `test_tui.py` 34 / `test_hooks.py` 14 / `test_phase1.py` 16 /
`test_editor_screen.py` 5，共 108 用例。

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

**v0.3.0（2026-12-11）**

- Hooks：5 生命周期钩子（PreToolUse/PostToolUse/Stop/UserPromptSubmit/SessionStart），
  退出码 2 拦截、1 提示回灌、0 静默；崩溃/超时不打断主循环，无配置零开销；
  钩子子进程强制 UTF-8 输出（Windows 下中文不再乱码）
- 文件命令：`.mini-agent/commands/*.md` → 斜杠命令，frontmatter + 位置参数模板
- 会话管理：`/sessions` 列表、`--resume <序号或ID>`、`/fork` 分叉快照
- web_fetch 工具（防 SSRF）；TUI 工具调用树形合并；测试 61 → 94

**v0.3.2（2026-12-12）**

- 写后快检：write/edit .py 后 compile 语法检查，失败立即回灌 [verify] 行 + 终端黄色提示
- 对话轮次快照：/tree 节点列表（时间/摘要/该轮写操作数，最新标 ◀ 撤销一步到此）、
  /rewind 序号可省（缺省撤销最近一轮，连按逐步往回）默认连文件回滚（有确认）、
  chat 只回对话；快照保留 30 份
- 钩子反馈终端可见化（hook_hint）；/changes 写操作面板；启动提示未收尾会话
- 修复：新建文件不记检查点（/undo 漏删、/rewind 漏滚）；测试 100 → 108

**v0.3.1（2026-12-11）**

- 思考链直显：推理正文浅灰流式直接显示（默认），结束收摘要行；/think off 静默
- 会话日志每轮增量落盘，强杀不丢；去流水账（任务/动作/结果，去掉结果预览，同工具去重计数，失败标 ✗）
- 修复压缩摘要批量调用预览错位（按 tool_call_id 配对）；修复 REPL 启动语法错误
  与管道下输出滞留（统一 flush）；测试 94 → 100

**v0.2.1（2026-12-11）**

- 跨对话长期记忆（`memory.py`）：`memory_append` / `memory_read` 工具、`/memory` 命令、
  新对话自动注入 MEMORY.md 与近期会话日志、会话结束自动写每日日志
- 记忆过滤：闲聊/寒暄拒收、重复跳过、纯闲聊会话不写日志（宁缺毋滥）
- `.mini-agent/` 目录约定：memory / sessions / tmp 三类分目录；
  会话目录自 `.agent/sessions` 迁入并兼容回退

## 明确没有的（刻意不做，见 roadmap）

子代理、Skills、MCP、worktree 并行、WebSearch、项目级权限规则文件、
LSP/tree-sitter 索引、OS 级沙箱、prompt caching、辅助模型摘要、评测集。

## 质量基线

- 108 个离线用例（`python -m unittest discover -s tests`），无需 API Key
- 端到端冒烟：本地假 SSE 服务驱动真实 CLI，验证流式解析 → 工具调用 → 落盘
- 排版审计脚本：模型风格输出逐行断言宽度 ≤ 80 列、无残留 Markdown 标记
- 密钥安全：`config.json` 被 `.gitignore` 排除，入库前有 `check-ignore` + `ls-files` 双验

## 仓库

- 远程：github.com/Sogrey/MiniAgent（main 与 dev 同步于 v0.3.1（8e62592），
  tag 记录至 `v0.3.1`）
- 分支约定：dev 为工作分支，main 保持稳定；提交遵循 Conventional Commits
