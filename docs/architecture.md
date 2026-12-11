# MiniAgent 当前执行流程与架构

> 基准版本：v0.2.0。本文按代码实测描述，非设计意图——每个环节都标注了所在模块。

## 一、总体架构：五个平面

```
┌────────────────────────────────────────────────┐
│  TUI 平面   editor / tui / markdown / theme /  │  输入框、渲染、键位
│             highlight / commands               │
├────────────────────────────────────────────────┤
│  编排平面   loop.py（AgentLoop）               │  心脏，见下节流程
├────────────────────────────────────────────────┤
│  工具平面   tools.py（8 工具 + JSON Schema）   │  唯一的副作用出口
├────────────────────────────────────────────────┤
│  控制平面   policy.py + Approver               │  deny > ask > allow
│  数据平面   session.py + context.py            │  事件日志 / 压缩
├────────────────────────────────────────────────┤
│  接入平面   llm.py + config.py                 │  OpenAI 兼容端点
└────────────────────────────────────────────────┘
```

数据流是单向的：用户输入进 `messages` → 模型决策 → 工具执行结果回灌 `messages` → 循环。
TUI 是纯观察者（console 回调），不参与决策，所以可以整体替换成 SilentConsole 进测试。

## 二、单轮执行流程

```markmap
# 一轮 run() 的生命周期
```

```
用户输入
  │
  ├─ messages.append(user)  ──────────────── session.jsonl 记事件
  │
  ▼ 每个 turn（1..max_turns，默认 30/40）循环：
  │
  ├─ ① 压缩检查（context.should_compact）
  │     估算 token > 64k → compact()：
  │     保系统提示 + 首条任务 + 最近 16k 窗口，中间压成单行摘要
  │     （assistant(tool_calls)+tool 绑成不可切分单元，压后 sanitize 补协议）
  │
  ├─ ② 模型调用（llm.stream，SSE）
  │     text / reasoning / tool_call_delta 事件实时进 TUI
  │     拼装成 LLMResponse(content, reasoning, tool_calls, usage)
  │
  ├─ ③ 分流
  │     ├─ 无 tool_calls → 保存快照，返回最终答复，本轮结束
  │     └─ 有 tool_calls → 逐个进入 ④
  │
  ├─ ④ 工具调用处理（_handle_tool_call）
  │     ├─ JSON 参数解析（坏 JSON → [error] 回灌，不打断循环）
  │     ├─ Policy.check(name, args) 三层决策：
  │     │    硬拒绝：rm -rf /、format、密钥文件、越出工作区 → 直接 [denied]
  │     │    高风险：git push -f、git reset --hard、curl|bash、发布类 → 逐次确认
  │     │    常规：写文件 / shell → ask（--yes 或 /auto 可放行）
  │     ├─ Approver.ask：交互审批，a = 本会话总是允许（高风险除外）
  │     ├─ 重复熔断：同一 (tool, args) 连续 3 次 → [error] 提示换策略
  │     └─ tools.execute：
  │          写文件前 session.checkpoint() 快照到 .agent/sessions/<id>/backup/
  │          read_file 追踪已读（edit_file 强制先读）
  │
  ├─ ⑤ 结果回灌
  │     truncate_text：超 12k 字符取头 60% + 尾 40%
  │     messages.append(tool result) → 回到 ① 进入下一 turn
  │
  └─ 循环出口：max_turns 到顶 → 提示任务可能未完成
```

## 三、关键设计决策与理由

| 决策 | 理由 |
| --- | --- |
| 编排 = 模型自主决策，不是流程图 | 对齐 Anthropic「Agent 就是 LLM 在循环里用工具」；todo_write 是模型自我编排的手段（提示词要求多步任务先列清单） |
| 权限顺序 deny > ask > allow，硬拒绝先于一切 | 与 Claude Code 一致；deny 不可被任何模式软化，高风险即使 --yes 也要逐次确认 |
| 压缩用确定性摘要而非辅助模型 | 第一版刻意不调辅助 LLM：成本高、难调试。真实产品应在此接入（见 roadmap 二期后） |
| 三级记忆分别落位，长期记忆只追加 | 窗口内压缩（context）→ 会话快照（session）→ 跨对话 MEMORY.md + 每日日志（memory）；memory_append 只追加不覆盖，防模型重写搞坏整份记忆 |
| TUI 全自绘、零依赖 | 教学骨架的卖点；Windows 下用 ReadConsoleInputW 区分 Ctrl+回车（字符层终端会把两者都翻译成 `\r`） |
| 非归一化 events：session.jsonl 全事件落盘 | 可完整回放一次任务的每个决策（包括被拒绝的调用），是评测与审计的地基 |
| 失败不打断：模型调用失败回滚本轮 user 消息 | 避免污染上下文；工具异常以 [error] 回灌让模型自救 |

## 三点五、记忆系统（三级记忆怎么衔接）

```
新对话启动
  └─ loop.build_system_prompt
       ├─ memory.load_prompt_section
       │    ├─ .mini-agent/memory/MEMORY.md        ← 长期要点（模型 memory_append 攒的）
       │    └─ .mini-agent/memory/sessions/近2天   ← 自动会话日志（尾部注入）
       └─ AGENTS.md                                 ← 人工维护的项目约定
              ↓ 三者拼接为系统提示

会话进行中
  ├─ token 超预算 → context.compact（只影响本会话 messages，不动文件）
  └─ 模型可随时 memory_append / memory_read（跨对话读写长期记忆）

会话结束（/exit、Ctrl-D、-p 跑完）
  └─ memory.log_session_end
       └─ 把本次会话确定性摘录（任务/步骤/结果/tokens）追加到
          .mini-agent/memory/sessions/YYYY-MM-DD.md —— 下次新对话可见
```

设计要点：日志摘录复用 `context._summarize_unit`（谁调用了什么、结果如何），
不调模型、开销恒定；MEMORY.md 限 8k、日志注入限 4k 字符，超出取尾部保新。

## 四、时序：一次带审批的写入

```
用户: 把 config.py 里的超时改成 60
  │
  ├─ turn 1  assistant → read_file(config.py)          [只读+区内，直接放行]
  ├─ turn 2  assistant → edit_file(old→new)            [写文件，ask]
  │          └─ Approver: 允许执行？[y/n/a] → y
  │              └─ checkpoint 快照原文件 → 执行替换
  ├─ turn 3  assistant → run_shell(python -m unittest) [常规命令，ask → 会话内 a]
  │          └─ 55 tests OK
  └─ turn 4  assistant 总结（改了什么/如何验证/还剩什么）→ 返回，无工具调用，结束
```

## 五、当前边界（哪些事这套流程做不到）

- **无强制验证回路**：改完不跑测试没有任何机制拦截，只是提示词鼓励（roadmap：Hooks）
- **无任务隔离**：多任务要么排队，要么共上下文互相干扰（roadmap：Subagents）
- **无生态接入**：工具集硬编码 8 个，接不了外部能力（roadmap：MCP）
- **计划不结构化**：--plan 只是权限收窄，计划存不下来逐步执行
- **上下文估算是经验公式**（CJK 约 1.6 字/token），非精确 token 计数

> 对照 Claude Code 能力清单的完整差距分析与补齐排期见 [roadmap.md](roadmap.md)。

> AI生成
