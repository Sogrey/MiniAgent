# MiniAgent 当前执行流程与架构

> 基准版本：v0.6.4。本文按代码实测描述，非设计意图——每个环节都标注了所在模块。

## 一、总体架构：六个平面 + 生态面

```
┌──────────────────────────────────────────────────────────┐
│  TUI 平面   editor / tui / markdown / theme / highlight  │  输入框、渲染、键位
│             / commands                                   │
├──────────────────────────────────────────────────────────┤
│  编排平面   loop.py（AgentLoop）                          │  心脏，见下节流程
├──────────────────────────────────────────────────────────┤
│  工具平面   tools.py（13 内置）+ mcp.py 动态注册           │  唯一的副作用出口
├──────────────────────────────────────────────────────────┤
│  控制平面   policy.py + Approver                         │  deny > ask > allow
│  数据平面   session.py + context.py + memory.py          │  事件日志 / 压缩 / 长期记忆
├──────────────────────────────────────────────────────────┤
│  接入平面   llm.py + config.py                           │  OpenAI 兼容端点
├──────────────────────────────────────────────────────────┤
│  生态面     hooks / skills / plugins / filecommands /    │  验证回路、方法论、
│             subagent                                     │  打包分发、上下文隔离
└──────────────────────────────────────────────────────────┘
```

数据流是单向的：用户输入进 `messages` → 模型决策 → 工具执行结果回灌 `messages` → 循环。
TUI 是纯观察者（console 回调），不参与决策，所以可以整体替换成 SilentConsole 进测试；
子代理复用同一套 AgentLoop，只把 console、工具白名单、钩子与 MCP 关掉。

## 二、单轮执行流程

```markmap
# 一轮 run() 的生命周期
## 前置
UserPromptSubmit 钩子
会话事件落盘
## 回合循环
压缩检查 → 模型流式调用
工具调用 → 审批 → 执行 → 回灌
## 收尾
Stop 钩子 → 审查门禁
最终答复
```

```
用户输入
  │
  ├─ run() 入口：UserPromptSubmit 钩子（exit 2 可拦截）
  ├─ messages.append(user)  ──────────────── session.jsonl 记事件
  │
  ▼ 每个 turn（1..max_turns，默认 40）循环：
  │
  ├─ ① 压缩检查（context.should_compact）
  │     估算 token > 96k → compact()：
  │     保系统提示 + 首条任务 + 最近 24k 窗口，中间压成单行摘要
  │     （assistant(tool_calls)+tool 绑成不可切分单元，压后 sanitize 补协议）
  │
  ├─ ② 模型调用（llm.stream，SSE）
  │     text / reasoning / tool_call_delta 事件实时进 TUI
  │     拼装成 LLMResponse(content, reasoning, tool_calls, usage)
  │     调用失败 → 回滚本轮 user 消息，不污染上下文
  │
  ├─ ③ 分流
  │     ├─ 无 tool_calls → ④ 收尾（Stop 钩子 + 审查门禁），返回最终答复
  │     └─ 有 tool_calls → 逐个进入 ⑤
  │
  ├─ ④ 收尾闸门
  │     ├─ Stop 钩子：默认测试钩子跑全量测试，失败 exit 2 → 回灌 [hook] 继续修
  │     ├─ auto-review 门禁（loop._review_gate）：本会话改动 ≥3 文件且未派过
  │     │   task(review) → 拦一次提醒复核，拦后放行防死循环
  │     └─ 都放行 → 保存快照，返回最终答复
  │
  └─ ⑤ 工具调用处理（_handle_tool_call）
        ├─ JSON 参数解析（坏 JSON → [error] 回灌，不打断循环）
        ├─ Policy.check(name, args)：项目级规则 → 三层决策
        │    ├─ 硬拒绝：rm -rf /、format、密钥文件、越出工作区 → [denied]
        │    ├─ 高风险：git push -f、git reset --hard、curl|bash、发布类 → 逐次确认
        │    └─ 常规：写文件 / shell → ask（--yes 或 /auto 可放行）
        ├─ Approver.ask：交互审批（a = 本会话总是允许，高风险除外）
        ├─ PreToolUse 钩子（exit 2 拦截本次调用）
        ├─ 重复熔断：同一 (tool, args) 连续 3 次 → [error] 提示换策略
        ├─ tools.execute / MCP tools/call（同一审批与截断管线）
        │    写文件前 session.checkpoint() 快照到 .mini-agent/sessions/<id>/backup/
        │    read_file 追踪已读（edit_file 强制先读）
        │    write/edit .py 后内置 compile 快检，失败回灌 [verify]
        │    task 工具派只读子代理（独立 messages/Session，摘要回灌）
        │
        ├─ ⑥ 结果回灌（先 PostToolUse 钩子，再截断）
        │    PostToolUse 钩子反馈拼进工具结果（如 pytest / ruff / mypy 输出）
        │    truncate_text：超 12k 字符取头 60% + 尾 40%
        │    messages.append(tool result) → 回到 ① 进入下一 turn
        │
        └─ 循环出口：max_turns 到顶 → 提示任务可能未完成
```

## 三、关键设计决策与理由

| 决策 | 理由 |
| --- | --- |
| 编排 = 模型自主决策，不是流程图 | 对齐 Anthropic「Agent 就是 LLM 在循环里用工具」；todo_write 是模型自我编排的手段（提示词要求多步任务先列清单） |
| 权限顺序 deny > ask > allow，硬拒绝先于一切 | 与 Claude Code 一致；deny 不可被任何模式软化，项目级 deny 是终局拒绝；高风险即使 --yes 也要逐次确认 |
| 压缩用确定性摘要而非辅助模型 | 第一版刻意不调辅助 LLM：成本高、难调试；辅助模型摘要是后续可选项 |
| 三级记忆分别落位，长期记忆只追加 | 窗口内压缩（context）→ 会话快照（session）→ 跨对话 MEMORY.md + 每日日志（memory）；memory_append 只追加不覆盖，防模型重写搞坏整份记忆 |
| 验证回路机制化，不靠提示词自觉 | 默认钩子把「改完要跑测试」做成 Stop 拦截；类型检查钩子挂即时与全量两处；verifier 子代理站对立立场复核 |
| 子代理只读 + 禁 shell + 禁网络 + 禁套娃 | 定位是上下文保护阀而非执行器：防提示注入借道子代理绕过主代理审批链 |
| MCP 工具默认逐次确认 | 外部代码不可预审；项目权限规则可整组放行，但不得越过内置硬拒绝与只读模式 |
| TUI 全自绘、零依赖 | 教学骨架的卖点；Windows 下用 ReadConsoleInputW 区分 Ctrl+回车（字符层终端会把两者都翻译成 `\r`） |
| 本地能干的事不发模型猜 | CLI 形态输入（如 `--resume <id>`）在主循环就地拦截，不让模型去翻会话文件、连环申请 shell 权限 |
| 非归一化 events：session.jsonl 全事件落盘 | 可完整回放一次任务的每个决策（包括被拒绝的调用），是评测与审计的地基 |
| 失败不打断：模型调用失败回滚本轮 user 消息 | 避免污染上下文；工具异常以 [error] 回灌让模型自救 |

## 三点五、记忆系统（三级记忆怎么衔接）

```
新对话启动
  └─ loop.build_system_prompt
       ├─ memory.load_prompt_section
       │    ├─ .mini-agent/memory/MEMORY.md        ← 长期要点（模型 memory_append 攒的）
       │    └─ .mini-agent/memory/sessions/近2天   ← 自动会话日志（尾部注入）
       ├─ AGENTS.md                                 ← 人工维护的项目约定
       └─ skills 索引 / MCP 提示词与资源索引         ← 只注入一行描述，正文按需 skill_read
              ↓ 拼接为系统提示

会话进行中
  ├─ token 超预算 → context.compact（只影响本会话 messages，不动文件）
  ├─ 模型可随时 memory_append / memory_read（跨对话读写长期记忆）
  └─ 需隔离大量阅读时 → task 派子代理（独立上下文，只回摘要）

会话结束（/exit、Ctrl-D、-p 跑完）
  └─ memory.log_session_end
       └─ 把本次会话确定性摘录（任务/步骤/结果/tokens）追加到
          .mini-agent/memory/sessions/YYYY-MM-DD.md —— 下次新对话可见
```

设计要点：日志摘录复用 `context._summarize_unit`（谁调用了什么、结果如何），
不调模型、开销恒定；每轮结束即增量落盘（强杀最多丢当前轮）；MEMORY.md 限 8k、
日志注入限 4k 字符，超出取尾部保新。

## 四、时序：一次带审批的写入

```
用户: 把 config.py 里的超时改成 60
  │
  ├─ turn 1  assistant → read_file(config.py)          [只读+区内，直接放行]
  ├─ turn 2  assistant → edit_file(old→new)            [写文件，ask]
  │          └─ Approver: 允许执行？[y/n/a] → y
  │              └─ PreToolUse 钩子 → checkpoint 快照原文件 → 执行替换
  │              └─ 写后 compile 快检 → PostToolUse（ruff 配置时即时 lint）
  ├─ turn 3  assistant → run_shell(python -m unittest) [常规命令，ask → 会话内 a]
  │          └─ PostToolUse → 227 tests OK
  └─ turn 4  assistant 总结（改了什么/如何验证/还剩什么）→ 无工具调用
             └─ Stop 钩子跑全量测试 → 通过 → auto-review 门禁（改动 <3 文件放行）→ 返回
```

## 五、当前边界（哪些事这套流程做不到）

- **无 worktree 并行**：多条任务共享同一工作区，只能排队或分叉会话
- **无中断续跑**：进程退出后只能 `--resume` 接上下文，未完成的轮次不会自动继续
- **WebSearch 已落地（v0.6.12）**：三引擎 web_search（bing keyless 默认 / searxng / custom）
  + research 联网调研子代理；检索结果深验证仍靠提示词纪律与来源标注，无自动事实核查
- **计划不结构化**：--plan 只是权限收窄，计划存不下来逐步执行
- **无 LSP / tree-sitter**：代码导航靠 grep/list，没有符号级索引
- **无 OS 级沙箱**：权限是进程内策略，不是系统隔离
- **上下文估算是经验公式**（CJK 约 1.6 字/token），非精确 token 计数；无 prompt caching
- **无视觉能力**：工具结果与 TUI 都不支持图片

> 对照 Claude Code 能力清单的完整差距分析与补齐排期见 [roadmap.md](roadmap.md)。

> AI生成
