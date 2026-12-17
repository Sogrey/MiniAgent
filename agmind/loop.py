"""Agent Loop：整个系统的心脏。

一次 run() 的生命周期：
  用户输入 → [压缩检查] → 模型流式输出 → 有工具调用则执行并回灌 → 循环
  → 模型不再调用工具 → 返回最终答复

所有副作用都经过 Policy；所有消息都落到 Session；所有工具结果都做截断。
"""
from __future__ import annotations

import json
import os
import platform
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import context, memory, tools
from .config import Config
from .hooks import HookRunner
from .llm import LLMClient, LLMError, LLMResponse
from .policy import Decision, Policy
from .session import Session

SYSTEM_TEMPLATE = """你是 agmind，一个在用户本地终端中工作的编程智能体。

# 工作方式
- 先调查后动手：先读相关文件、搜索符号、确认现状，再修改。不要凭想象猜代码。
- 一次只推进一个明确目标。多步骤任务的第一件事是用 todo_write 列出清单，之后每完成一步就更新。
- 改动最小化：只改与任务相关的代码，不顺手重构、不批量格式化无关文件。
- 能用工具验证就验证：改完运行测试 / 类型检查 / lint，并在总结里给出命令与结果。
- 无法验证时明确写"未验证"，不要假装跑过。

# 工具使用
- 读文件用 read_file（编辑前必须先读）；不要用 shell 的 cat/type 读源码。
- 找符号、报错、配置用 grep；看目录结构用 list_files。避免把整个仓库读进上下文。
- 改文件用 edit_file 做精确替换；只有新建文件或整体重写才用 write_file。
- 执行命令用 run_shell，命令要短小、可重复执行；跑测试优先只跑相关文件。
- 读网页、文档、API 响应用 web_fetch；本地文件不要用 web_fetch。
- 规模判断优先：动手前先估要读几份文件——需要 read_file 读内容的文件超过 5 个、且要在它们之间
  归纳或比对时，第一条工具调用就用 task 派 explore 子代理（它替你读、只回摘要），不要自己一个个读。
  文件不超过 5 个，或只需 grep 关键词定位、读单个文件时，自己直接做，不要派。
  task 的 description 要自包含：查哪个目录、按什么标准判断、输出什么格式。
- 重要改动交差前，用 task(agent_type="review") 请审查子代理复核（它会拿到你本会话改过的
  文件清单，独立检查逻辑/边界/回归）。多文件改动、并发与安全敏感、修复型任务都建议审；
  返回 REQUEST_CHANGES 时先修 P0/P1 再交付，返回 APPROVE 才算稳。
- 能并行的独立开发任务，用 task 的 parallel 数组（每项一条自包含描述，最多 4 项）：每个任务
  在独立 git worktree 副本里派可写子代理并行执行（需 git 工作区，非 git 自动降级串行只读）。
  任务之间不能改同一批文件；完成后逐个审查返回的 diff，用 merge_worktree(id=…, action=apply/discard)
  合并或丢弃——合并需用户确认，冲突文件不会自动合并、由你手工处理。单项可写任务也可
  task(agent_type="write")（同样是隔离副本）。
- 工具返回 [error] 时，先读懂错误再决定下一步，不要原样重试。

# 记忆
- 值得跨对话记住的结论（关键决策、踩坑、用户偏好）用 memory_append 追加，新对话会自动带上；闲聊、临时状态、代码里能直接看到的事实不要记。
- 不确定之前是否约定过什么时，先 memory_read 查长期记忆与近期会话记录。
- 中间产物（草稿、临时脚本、下载物）放 .agmind/tmp/，不要散落在项目里。

# 输出
- 用中文回答；代码、路径、命令、标识符保持原文。
- 结束时给一段简短总结：改了什么、如何验证、还剩什么没做。
- 不要编造文件内容、命令输出或测试结果。

# 环境
- 工作区: {workspace}
- 操作系统: {os_name}
- 默认 shell: {shell}
- 当前时间: {now}
"""


class PlainConsole:
    def __init__(self) -> None:
        self._open = False

    def text(self, chunk: str) -> None:
        print(chunk, end="", flush=True)
        self._open = True

    def reasoning(self, chunk: str) -> None:
        print(chunk, end="", flush=True)
        self._open = True

    def tool_call(self, name: str, desc: str) -> None:
        print(f"\n>> {desc}")

    def tool_result(self, ok: bool, summary: str) -> None:
        print(("   ok  " if ok else "   err ") + summary)

    def info(self, text: str) -> None:
        print(text)

    def error(self, text: str) -> None:
        print(text)

    def text_end(self) -> None:
        """一条 assistant 消息输出结束。富终端用它刷缓冲，纯文本下补一个换行。"""
        if self._open:
            print()
            self._open = False


class Approver:
    """交互式审批。策略只负责"要不要问"，这里负责"怎么问、记不记住"。"""

    def __init__(self, auto: bool = False, input_fn: Callable[[str], str] = input, console=None) -> None:
        self.auto = auto
        self.input_fn = input_fn
        self.console = console or PlainConsole()
        self.always: set[str] = set()

    def ask(self, decision: Decision, tool: str, args: dict) -> bool:
        if decision.hard_deny:
            self.console.error(f"  拒绝: {decision.reason}")
            return False
        if not decision.requires_approval:
            return True
        if self.auto and not decision.high_risk:
            return True
        if tool in self.always and not decision.high_risk:
            return True

        self.console.info(f"\n需要确认: {Policy.describe(tool, args)}")
        if decision.reason:
            self.console.info(f"原因: {decision.reason}")
        # 光标守卫（2026-12-17 真机：审批提示偶发叠印/截断）：几何失步后光标
        # 可能停在滚动区外，input() 前拉回区内，保证提示与回显落在正文区
        guard = getattr(self.console, "guard_region", None)
        if guard is not None:
            guard()
        try:
            answer = self.input_fn("允许执行？[y]是 / [n]否 / [a]本次会话总是允许: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False
        if answer in ("a", "always"):
            self.always.add(tool)
            return True
        return answer in ("y", "yes", "是")


class InterruptedTurn(Exception):
    """一轮对话被 Ctrl-C 中断（v0.6.8 中断续跑）：

    messages 已回滚到用户消息入列前，会话里留了 interrupt 事件；
    prompt 交给 cli 存起来，/retry 可整轮重跑（文件已写部分可用 /undo 查看回退）。
    """

    def __init__(self, prompt: str, turn: int) -> None:
        super().__init__(f"第 {turn} 轮被中断")
        self.prompt = prompt
        self.turn = turn


class AgentLoop:
    def __init__(
        self,
        config: Config,
        llm: LLMClient,
        session: Session,
        approver: Approver,
        console=None,
        policy: Policy | None = None,
        system_prompt: str | None = None,
        tool_filter: set[str] | None = None,
        hooks_enabled: bool = True,
        fetch_memo: dict | None = None,
    ) -> None:
        self.config = config
        self.llm = llm
        self.session = session
        self.approver = approver
        self.console = console or PlainConsole()
        self.system_prompt_override = system_prompt
        self.tool_filter = tool_filter
        self.policy = policy or Policy(
            workspace=config.workspace,
            read_only=config.read_only,
            auto_approve=config.auto_approve,
            allow_outside_workspace=config.allow_outside_workspace,
            deny_globs=config.deny_globs,
        )
        self.session.policy = self.policy  # 供工具层复用
        # 插件（v0.5.3）：五积木聚合，仅主循环（子代理不继承插件生态面）
        from . import plugins as plugins_mod

        extra_plugins = list(getattr(config, "plugin_paths", None) or [])
        self.plugins: list = plugins_mod.load_all(config.workspace, extra_plugins) if hooks_enabled else []
        plugin_issues = [f"{p.name}: {p.errors[0]}" for p in self.plugins if p.errors]
        if plugin_issues:
            self._console_hint(f"插件装载失败（已跳过）：{plugin_issues}")
        plugin_hooks = [h for p in self.plugins for h in p.hooks]
        # 插件权限规则并入（deny 全生效；allow 可能免掉逐次确认，装载方自主决定信任）
        if any(p.allow_rules or p.deny_rules for p in self.plugins):
            from . import plugins as _pm

            _allow, _deny = _pm.merged_permissions(config.workspace, self.plugins)
            self.policy = Policy(
                workspace=config.workspace,
                read_only=config.read_only,
                auto_approve=config.auto_approve,
                allow_outside_workspace=config.allow_outside_workspace,
                deny_globs=config.deny_globs,
                allow_rules=_allow,
                deny_rules=_deny,
            )
            self.session.policy = self.policy
        self.hooks = HookRunner(
            config.workspace,
            default_hooks=getattr(config, "default_hooks", "auto"),
            plugin_hooks=plugin_hooks or None,
        )
        if not hooks_enabled:
            self.hooks.hooks = []  # 子代理不触发用户钩子（无配置零开销语义同样成立）
        elif self.hooks.enabled:
            self._fire_hooks("SessionStart")
        self.tool_ctx = tools.ToolContext(workspace=config.workspace, session=session, config=config)
        # 子代理抓取去重（v0.6.12 真机反馈：404 死磕 + 同 URL 反复抓浪费轮数）
        self.tool_ctx.webfetch_memo = fetch_memo
        # 技能渐进披露：工作区 + 插件合并（同名插件胜）；子代理同样能读
        from . import skills as skills_mod

        self.skills: list = skills_mod.load_skills(config.workspace)
        if self.plugins:
            self.skills = plugins_mod.merged_skills(config.workspace, self.plugins)
        self.tool_ctx.skills = self.skills
        # MCP：仅主循环接入；插件服务器并入配置（同名插件胜）
        self.mcp = None
        if tool_filter is None and getattr(config, "mcp_enabled", True):
            from . import mcp as mcp_mod

            merged_cfg = None
            if any(p.mcp_servers for p in self.plugins):
                merged_cfg = plugins_mod.merged_mcp_config(config.workspace, self.plugins)
            self.mcp = mcp_mod.MCPManager(config.workspace, config=merged_cfg)
            failures = self.mcp.start_all()
            if self.mcp.clients:
                self._console_hint(
                    f"MCP 已连接：{self.mcp.summary()}"
                    + (f"；连接失败 {failures}" if failures else "")
                )
            elif failures:
                self._console_hint(f"MCP 服务器启动失败：{failures}")
        # 子代理派工：主循环注入，子代理会话不注入（不能再套娃）
        if config.subagent_enabled and tool_filter is None:
            self.tool_ctx.spawn_subagent = self._spawn_subagent
            self.tool_ctx.merge_worktree_fn = self._merge_worktree
        # 可写子代理的 worktree 登记表：id -> {path, branch, changed, summary}（v0.9.0）
        self.parallel_worktrees: dict[str, dict] = {}
        self.worktree_seq = 0
        self.tool_ctx.mcp = self.mcp
        self.messages: list[dict] = session.load_messages() or [
            {"role": "system", "content": self.build_system_prompt()}
        ]
        self.last_repeat: tuple[str, str] | None = None
        self.repeat_count = 0
        # 自动审查门禁（v0.6.0）：本会话是否已派过 review；门禁是否已拦过一次（拦后不复拦，防死循环）
        self.reviewed_this_session = False
        self._review_gate_fired = False

    def _review_gate(self) -> str:
        """自动审查门禁（v0.6.0，loop 内置非 shell 钩子）：返回拦截提示或空。

        命中条件（auto 档）：主循环（非子代理）+ 本会话改动文件数达到阈值 +
        尚未派过 task(review) + 门禁未拦过（拦一次防死循环，模型执意不审也能停）。
        on 档阈值视为 1（改过任何文件就要求审查）；off 恒放行。
        """
        mode = getattr(self.config, "auto_review", "auto")
        if mode == "off":
            return ""
        if getattr(self.config, "read_only", False) or self.tool_filter is not None:
            return ""  # 子代理 / 只读会话不适用
        if self.reviewed_this_session or self._review_gate_fired:
            return ""
        changed = []
        seen = set()
        for rec in self.session.list_checkpoints():
            path = rec["path"]
            if path not in seen:
                seen.add(path)
                changed.append(path)
        threshold = int(getattr(self.config, "auto_review_files", 3))
        if mode == "on":
            threshold = 1  # on 档：改过任何文件就要求审查（0 文件拦一次无意义）
        if len(changed) < threshold:
            return ""
        files = "\n".join(f"- {p}" for p in changed[:8])
        suffix = f"等 {len(changed)} 个文件" if len(changed) > 8 else f"共 {len(changed)} 个文件"
        hint = (
            f"本次会话已改动 {len(changed)} 个文件（{suffix}）：\n{files}\n\n"
            "改动面较大，停止前请先用 task(agent_type=\"review\") 派审查子代理"
            "交叉复核上述改动（它会自动拿到改动清单，独立检查逻辑/边界/回归）；"
            "若确实无需审查，请直接说明理由后再结束。"
        )
        self._review_gate_fired = True
        return f"[auto-review] {hint}"

    # ---------- Hooks ----------

    def _fire_hooks(self, event: str, tool: str = "", args: dict | None = None) -> tuple[bool, str]:
        """执行钩子。返回 (是否拦截, 回灌文本)。钩子崩溃/超时不打断主循环。"""
        if not self.hooks.enabled:
            return False, ""
        blocked = False
        feedback: list[str] = []
        for hook, outcome in self.hooks.fire(
            event, tool=tool, args=args, session_id=self.session.id
        ):
            self.session.append({
                "type": "hook",
                "event": event,
                "tool": tool,
                "command": hook.command,
                "exit_code": outcome.exit_code,
                "stdout": outcome.stdout[:400],
                "stderr": outcome.stderr[:400],
            })
            if outcome.block:
                blocked = True
                feedback.append(f"[hook 拦截/{event}] {hook.command}\n{outcome.feedback}")
                self._console_hint(f"[hook 拦截/{event}] {outcome.feedback.splitlines()[0] if outcome.feedback else ''}")
            elif outcome.emit_feedback and outcome.feedback:
                feedback.append(f"[hook/{event}] {outcome.feedback}")
                self._console_hint(f"[hook/{event}] {outcome.feedback.splitlines()[0] if outcome.feedback else ''}")
        return blocked, "\n".join(feedback)

    def _console_hint(self, text: str) -> None:
        """验证回路可见化：钩子反馈同步到终端（黄色），不回灌也看得见。"""
        hint = getattr(self.console, "hook_hint", None)
        if hint:
            hint(text)

    # ---------- 提示词 ----------

    def build_system_prompt(self) -> str:
        if self.system_prompt_override:
            return self.system_prompt_override
        prompt = SYSTEM_TEMPLATE.format(
            workspace=self.config.workspace,
            os_name=f"{platform.system()} {platform.release()}",
            shell=self.config.effective_shell,
            now=datetime.now().strftime("%Y-%m-%d %H:%M"),
        )
        memory_section = memory.load_prompt_section(self.config.workspace)
        if memory_section:
            prompt += "\n\n" + memory_section
        # 技能渐进披露：索引一行一个（名字 + 一句话描述），正文等 skill_read 来拉
        from . import skills as skills_mod

        skills_section = skills_mod.prompt_index(self.skills)
        if skills_section:
            prompt += "\n\n" + skills_section
        # MCP 服务器提示词：与本地技能同一张索引、同一个 skill_read 入口
        if self.mcp is not None:
            prompt_mcp = skills_mod.mcp_prompt_index(self.mcp)
            if prompt_mcp:
                prompt += "\n\n" + prompt_mcp
        # MCP 外部工具与资源：连上才告知（工具 mcp__<server>__<tool>，资源 mcp__<server>__res_xxx）
        if self.mcp is not None and self.mcp.clients:
            lines = ["# 可用的 MCP 外部工具"]
            for client in sorted(self.mcp.clients.values(), key=lambda c: c.name):
                for tool in client.tools:
                    desc = f"：{tool.description[:120]}" if tool.description else ""
                    lines.append(f"- {tool.qualified}{desc}")
            resources = self.mcp.all_resource_specs()
            if resources:
                lines.append("# 可用的 MCP 资源（只读，调用其工具名即可读取）")
                for spec in resources:
                    label = spec["name"] or spec["uri"]
                    desc = f"：{spec['description']}" if spec["description"] else ""
                    mime = f"（{spec['mime']}）" if spec["mime"] else ""
                    lines.append(f"- {spec['qualified']} ← {label}{desc}{mime}")
            lines.append("这些是外部服务器提供的工具，按其 schema 传参使用；调用前会请求用户确认。")
            prompt += "\n\n" + "\n".join(lines)
        for name in ("AGENTS.md", ".agent/rules.md"):
            path = self.config.workspace / name
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
                if len(text) > 12_000:
                    text = text[:12_000] + "\n…（项目说明过长，已截断）"
                prompt += f"\n# 项目约定（来自 {name}）\n{text}\n"
        if self.config.read_only:
            prompt += "\n# 当前模式\n只读 / 计划模式：禁止修改文件，只输出计划与证据。\n"
        return prompt

    # ---------- 主循环 ----------

    def run(self, user_input: str) -> str:
        blocked, hint = self._fire_hooks("UserPromptSubmit", args={"prompt": user_input})
        if blocked:
            self.console.info("\n[输入被 SessionStart/UserPromptSubmit 钩子拦截]")
            self.console.info(hint)
            return ""
        if hint:
            # 放行但钩子有提示：附在用户消息后，让模型看到 lint 警告类反馈
            user_input = user_input + "\n\n" + hint

        start_len = len(self.messages)
        self.messages.append({"role": "user", "content": user_input})
        self.session.append({"type": "user", "content": user_input})

        try:
            return self._run_turns()
        except KeyboardInterrupt:
            # 中断续跑（v0.6.8）：整轮回滚到用户消息入列前（已写的文件用 /undo 查看回退），
            # prompt 记入会话并交给 /retry 重跑
            del self.messages[start_len:]
            self.session.append({"type": "interrupt", "turn": self.session.turn, "prompt": user_input})
            self.session.save_messages(self.messages)
            raise InterruptedTurn(user_input, self.session.turn) from None

    def _run_turns(self) -> str:
        for turn in range(1, self.config.max_turns + 1):
            self.session.turn += 1
            self._maybe_compact()

            try:
                response = self._call_model()
            except LLMError as exc:
                self.console.error(f"\n[模型调用失败] {exc}")
                # 回滚这一轮的用户消息，避免污染后续上下文
                self.messages.pop()
                return ""

            assistant_msg: dict = {"role": "assistant", "content": response.content or ""}
            if response.tool_calls:
                assistant_msg["tool_calls"] = response.tool_calls
            self.messages.append(assistant_msg)
            self.session.append(
                {
                    "type": "assistant",
                    "content": response.content,
                    "reasoning": response.reasoning,
                    "tool_calls": response.tool_calls,
                    "usage": response.usage,
                    "turn": turn,
                }
            )
            if response.usage:
                self.session.add_usage(response.usage)

            # 一条 assistant 消息结束：让富终端把 Markdown 渲染器的半行刷出去
            hook = getattr(self.console, "text_end", None)
            if hook:
                hook()

            if not response.tool_calls:
                blocked, hint = self._fire_hooks("Stop")
                gate_hint = ""
                if not blocked:
                    gate_hint = self._review_gate()
                if blocked or gate_hint:
                    # Stop 钩子/审查门禁拦截：把原因回灌，追加一轮让模型继续处理
                    reason = hint if blocked else gate_hint
                    self.messages.append({
                        "role": "user",
                        "content": f"[hook] Stop 钩子要求继续处理：\n{reason}",
                    })
                    self.session.append({"type": "hook_stop_continue", "hint": reason[:400]})
                    self.session.save_messages(self.messages)
                    continue
                if hint:
                    self.console.info(hint)
                self.session.save_messages(self.messages)
                return response.content

            # 工具执行：批量读类调用并行（read/grep/list 等），其余串行。
            # 解析、审批、钩子、结果回灌全部保持原顺序——并行只发生在 tools.execute。
            self._run_tool_calls(response.tool_calls)
            self.session.save_messages(self.messages)

        self.console.info(f"\n[已达到最大轮数 {self.config.max_turns}，任务可能未完成]")
        self.session.save_messages(self.messages)
        return ""

    def _call_model(self) -> LLMResponse:
        stream = self.config.stream
        schemas = tools.schemas(self.tool_filter, config=self.config)  # gated 工具按配置下发
        if self.mcp is not None and self.tool_filter is None:
            schemas = schemas + self.mcp.schemas()  # MCP 动态工具只在主循环出现
        if not stream:
            return self.llm.chat(self.messages, schemas)

        response: LLMResponse | None = None
        for event in self.llm.stream(self.messages, schemas):
            kind = event["type"]
            if kind == "text":
                self.console.text(event["text"])
            elif kind == "reasoning":
                self.console.reasoning(event["text"])
            elif kind == "done":
                response = event["response"]
        if response is None:
            raise LLMError("流式响应未返回完整结果")
        return response

    # ---------- 工具 ----------

    PARALLEL_TOOLS = Policy.READ_TOOLS - {"task"}  # 只读类才并行；task 要跑子循环，保持串行

    def _run_tool_calls(self, calls: list[dict]) -> None:
        """执行一批 tool_calls。

        纯读类（read/grep/list/memory_read）批量出现时并行执行（线程池），
        写/命令类一律串行。前置检查（解析/审批/钩子/熔断）与结果回灌（console、
        transcript、messages）全部保持在原顺序——并行只缩短"执行中"的墙钟时间。
        """
        # 第一段（串行）：前置检查，产出「待执行清单」
        runnable: list[dict] = []  # {call, call_id, name, args}
        for call in calls:
            prepared = self._prepare_tool_call(call)
            if prepared is not None:
                runnable.append(prepared)

        if not runnable:
            return
        parallel_ok = (
            len(runnable) > 1
            and all(item["name"] in self.PARALLEL_TOOLS for item in runnable)
            and getattr(self.config, "parallel_tools", True)
        )
        # 执行期可见性：Console 可选钩子（审批已过、真正开始执行时）；
        # 非交互控制台没有 tool_exec 属性，getattr 兜底零开销
        exec_hook = getattr(self.console, "tool_exec", None)
        if exec_hook is not None:
            exec_hook(runnable[0]["name"] if len(runnable) == 1 else f"{len(runnable)} 个工具")
        if parallel_ok:
            with ThreadPoolExecutor(max_workers=min(4, len(runnable))) as pool:
                results = list(pool.map(lambda item: self._execute_raw(item["name"], item["args"]), runnable))
        else:
            results = [self._execute_raw(item["name"], item["args"]) for item in runnable]

        # 第二段（串行，按原顺序）：钩子回灌、截断、console、transcript、messages
        for item, (ok, content, meta) in zip(runnable, results):
            self._finish_tool_call(item, ok, content, meta)

    def _prepare_tool_call(self, call: dict) -> dict | None:
        """解析参数 + 审批 + PreToolUse 钩子 + 熔断检查。

        返回待执行项（dict）或 None（已把拒绝结果直接回灌）。
        """
        name = call.get("function", {}).get("name", "")
        raw_args = call.get("function", {}).get("arguments") or "{}"
        call_id = call.get("id") or f"call_{name}"

        try:
            args = json.loads(raw_args) if raw_args.strip() else {}
            if not isinstance(args, dict):
                raise ValueError("arguments 必须是 JSON 对象")
        except (json.JSONDecodeError, ValueError) as exc:
            self._push_tool_result(call_id, name, f"[error] 工具参数不是合法 JSON: {exc}")
            return None

        # 子代理工具白名单：白名单外直接拒绝（双保险，schema 层面也不下发）
        if self.tool_filter is not None and name not in self.tool_filter:
            self._push_tool_result(call_id, name, f"[error] 当前会话无权使用工具 {name}")
            return None

        decision = self.policy.check(name, args)
        self.console.tool_call(name, Policy.describe(name, args))
        if not self.approver.ask(decision, name, args):
            self._push_tool_result(call_id, name, f"[denied] {decision.reason or '用户拒绝'}")
            return None

        # PreToolUse 钩子：退出码 2 拦截本次调用
        blocked, hint = self._fire_hooks("PreToolUse", tool=name, args=args)
        if blocked:
            self._push_tool_result(call_id, name, f"[blocked] PreToolUse 钩子拦截了本次调用\n{hint}")
            return None

        # 简单死循环保护：同一调用连续 3 次，提示模型换策略
        signature = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        if signature == self.last_repeat:
            self.repeat_count += 1
        else:
            self.last_repeat, self.repeat_count = signature, 1
        if self.repeat_count >= 3:
            self._push_tool_result(
                call_id,
                name,
                "[error] 同样的工具调用已连续出现 3 次，结果不会变化。请换一种策略，或直接说明卡在哪里。",
            )
            return None
        return {"call": call, "call_id": call_id, "name": name, "args": args}

    def _execute_raw(self, name: str, args: dict) -> tuple[bool, str, dict]:
        """只跑 tools.execute，不做任何共享状态变更（可并行调用的部分）。

        返回 (ok, content, meta)：meta 是展示层专用通道（如 edit/write 的 diff），
        不进模型上下文，由 _finish_tool_call 递给终端可选钩子。
        """
        try:
            result = tools.execute(self.tool_ctx, name, args)
            return result.ok, result.content, result.meta or {}
        except Exception as exc:  # 防御：工具层异常不该炸线程池
            return False, f"[error] {exc}", {}

    def _finish_tool_call(self, item: dict, result_ok: bool, raw_content: str, meta: dict | None = None) -> None:
        """执行后处理（串行，原顺序）：PostToolUse、截断、提示、回灌。"""
        name, args, call_id = item["name"], item["args"], item["call_id"]
        content = raw_content
        if not result_ok:
            content = content if content.startswith("[") else f"[error] {content}"
        content = context.truncate_text(content, self.config.max_output_chars, label="工具输出")
        if result_ok and "[verify] " in content:
            # 写后快检失败：终端同步黄色提示，用户不用等模型修复才看到
            self._console_hint(content.split("[verify] ", 1)[1].splitlines()[0])

        # PostToolUse 钩子：验证回路（如 pytest）；反馈拼进工具结果让模型看到
        blocked, hint = self._fire_hooks("PostToolUse", tool=name, args=args)
        if hint:
            content += "\n" + hint

        self._push_tool_result(call_id, name, content)
        preview = (content.splitlines() or [""])[0][:120]
        if name == "run_shell":
            # shell 结果的前两行是命令与 exit code，预览直接给真正的输出更有用
            body = [ln for ln in content.splitlines()[2:] if ln.strip()]
            if body:
                preview = body[0][:120]
        self.console.tool_result(result_ok, preview)
        # 彩色 diff 视图（v0.9.0）：edit/write 的统一 diff 经可选钩子递给富终端；
        # 与 tool_exec 同款 getattr 模式，PlainConsole/测试 SilentConsole 无此方法则零动作
        diff = ((meta or {}).get("diff") or "").strip("\n")
        if diff:
            diff_hook = getattr(self.console, "tool_diff", None)
            if callable(diff_hook):
                diff_hook(diff)
        self.session.append(
            {"type": "tool_result", "name": name, "ok": result_ok, "args": args, "preview": content[:400]}
        )

    def _handle_tool_call(self, call: dict) -> None:
        """单个调用（兼容旧路径）：前置 → 执行 → 收尾。"""
        prepared = self._prepare_tool_call(call)
        if prepared is None:
            return
        ok, content, meta = self._execute_raw(prepared["name"], prepared["args"])
        self._finish_tool_call(prepared, ok, content, meta)

    def close(self) -> None:
        """会话收尾：关掉 MCP 子进程。"""
        if self.mcp is not None:
            self.mcp.close()
            self.mcp = None

    def _spawn_subagent(
        self,
        description: str,
        agent_type: str = "explore",
        parallel: list | None = None,
    ) -> tools.ToolResult:
        """派子代理（只读三类 / 可写 worktree / parallel 并行），摘要带回主上下文（见 subagent.py）。"""
        from . import subagent

        result = subagent.run_subagent(self, description, agent_type, parallel=parallel)
        meta = result.meta or {}
        if result.ok:
            if agent_type == "review" and parallel is None:
                self.reviewed_this_session = True  # 门禁放行依据：本会话已交叉审查过
            if meta.get("worktrees"):
                self._console_hint(
                    f"↳ 并行 {len(meta['worktrees'])} 个可写子代理完成（副本 {', '.join(meta['worktrees'])}，"
                    f"主上下文只收摘要与 diff；合并走 merge_worktree）"
                )
            elif meta.get("worktree"):
                self._console_hint(
                    f"↳ 可写子代理 {meta['worktree']} 完成 · {meta.get('turns', '?')} 轮 · "
                    f"主工作区未动，审查后用 merge_worktree 合并或 discard"
                )
            else:
                self._console_hint(
                    f"↳ 子代理 {meta.get('subagent', 'explore')} · {meta.get('turns', '?')} 轮 · "
                    f"{meta.get('tokens', 0) / 1000:.1f}k tokens（主上下文只收摘要）"
                )
        return result

    def _merge_worktree(self, id: str, action: str = "apply") -> tools.ToolResult:
        """合并/丢弃一个可写子代理副本（实现见 worktree.py，检查点记入主会话）。"""
        from . import worktree

        entry = self.parallel_worktrees.get(str(id or "").strip())
        if entry is None:
            available = ", ".join(sorted(self.parallel_worktrees)) or "（无）"
            return tools.ToolResult(
                False,
                f"[error] 未知副本编号: {id}。当前已登记：{available}。"
                "无副本时先派 task(agent_type='write') 或 task(parallel=[...])。",
            )
        path, branch = entry["path"], entry["branch"]
        if action == "discard":
            self.parallel_worktrees.pop(str(id).strip(), None)
            report = worktree.remove_worktree(self.config.workspace, path, branch)
            return tools.ToolResult(True, f"已丢弃副本改动。{report}", {"worktree": id, "action": "discard"})
        if action != "apply":
            return tools.ToolResult(False, f"[error] 未知 action: {action}（可选 apply / discard）")
        try:
            changes = worktree.collect_changes(path)
            outcome = worktree.merge_changes(changes, self.config.workspace, self.session)
        except worktree.WorktreeError as exc:
            return tools.ToolResult(False, f"[error] {exc}")
        if outcome["conflicts"]:
            # 有冲突保留副本：冲突内容还在里面，主代理可继续处理后再试合并
            report = outcome["report"] + (
                f"\n冲突 {len(outcome['conflicts'])} 项未应用；副本 {id} 已保留"
                f"（冲突文件内容可从 task 返回的 diff 审查材料中查看，处理后可重新 apply）。"
            )
        else:
            report = outcome["report"]
            report += "\n" + worktree.remove_worktree(self.config.workspace, path, branch)
            self.parallel_worktrees.pop(str(id), None)
        return tools.ToolResult(True, report, {"worktree": id, "action": "apply",
                                              "applied": len(outcome["applied"]),
                                              "conflicts": len(outcome["conflicts"])})

    def _push_tool_result(self, call_id: str, name: str, content: str) -> None:
        self.messages.append({"role": "tool", "tool_call_id": call_id, "content": content})

    def _maybe_compact(self) -> None:
        if not context.should_compact(self.messages, self.config.context_budget_tokens):
            return
        before = len(self.messages)
        summarizer = self._summarizer()
        try:
            self.messages, info = context.compact(self.messages, self.config.keep_recent_tokens, summarizer)
        except LLMError as exc:
            # 辅助模型摘要失败（限流/网络/Key）：退回规则摘要，压缩不能被备用模型堵死
            self.console.info(f"[compact] 辅助模型摘要失败（{str(exc).splitlines()[0][:80]}），改用规则摘要")
            self.messages, info = context.compact(self.messages, self.config.keep_recent_tokens)
        if info.get("compacted"):
            used = f" · 摘要：{info['summarizer']}" if info.get("summarizer") else " · 规则摘要"
            self.console.info(
                f"\n[上下文压缩] {before} → {len(self.messages)} 条消息，"
                f"约 {info['before_tokens']} → {info['after_tokens']} tokens{used}"
            )
            self.session.append({"type": "compact", **info})
            self.session.save_messages(self.messages)

    # ---------- 辅助模型摘要（v0.6.8） ----------

    SUMMARY_SYSTEM_PROMPT = (
        "你是会话压缩助手。把给定对话摘要成要点，必须保留：任务目标、已完成步骤与结果、"
        "关键决定、未完成事项、重要文件路径与命令。中文输出，500 字以内，纯文本。"
    )

    def _summary_client(self):
        """辅助模型客户端（cfg.summary_model）；未配置返回 None（规则摘要兑底）。"""
        target = self.config.resolved_summary_model()
        if not target:
            return None
        return LLMClient(
            base_url=target["base_url"],
            api_key=target["api_key"] or self.llm.api_key,
            model=target["model"],
            temperature=self.config.temperature,
            timeout=self.config.timeout,
            compatibility=target.get("compatibility") or "openai",
        )

    def _summarizer(self):
        """构造 compact() 的 summarizer 回调；未配置辅助模型返回 None（走规则摘要）。"""
        client = self._summary_client()
        if client is None:
            return None

        def summarize(middle_messages: list[dict]) -> str:
            digest = context.digest_messages(middle_messages)
            resp = client.chat([
                {"role": "system", "content": self.SUMMARY_SYSTEM_PROMPT},
                {"role": "user", "content": digest},
            ])
            text = (resp.content or "").strip()
            if not text:
                raise LLMError("辅助模型返回空摘要")
            return text

        return summarize
