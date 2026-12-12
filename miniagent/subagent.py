"""子代理（Subagent）：只读探索型，独立上下文与轮数预算，只把摘要带回主对话。

设计要点（对齐 roadmap 二期的安全决策）：
- 权限收窄：默认只读 + 禁 shell + 禁网络（工具白名单里根本没有它们），
  防提示注入借道子代理绕过主代理审批链
- 上下文隔离：独立 messages / 独立 Session（落在主会话目录的 subagents/ 下，可审计），
  主上下文只收到摘要，token 消耗大幅下降
- 轮数预算独立于主循环（subagent_max_turns，默认 15）
- 子代理不能再派子代理；不触发用户钩子
"""
from __future__ import annotations

from dataclasses import replace

from . import tools
from .config import Config
from .loop import AgentLoop, Approver
from .policy import Policy
from .session import Session

# 子代理可用的工具：只有读类。web_fetch（网络）与 shell 刻意不在其中。
EXPLORE_TOOLS: set[str] = {"read_file", "list_files", "grep", "memory_read"}

SUBAGENT_SYSTEM = """你是 MiniAgent 的子代理，负责替主代理做只读探索。

# 你的边界
- 只能读：read_file / list_files / grep / memory_read。不能写文件、不能跑命令、不能联网。
- 你看不到主代理的对话历史，只拿到当前任务描述。工作区是 {workspace}。

# 你的输出（最重要）
- 先调查，再把发现压缩成可直接使用的结论：答案、证据（文件:行）、风险点。
- 不要复述文件内容，不要列举你走过的步骤，不要寒暄。控制在 ~{budget} 字以内。
- 如果任务无法完成，明确说清楚卡在哪、缺什么信息。
"""


class _NullConsole:
    """子代理不向主终端输出，避免污染主对话渲染。"""

    def text(self, chunk): pass
    def reasoning(self, chunk): pass
    def tool_call(self, name, desc): pass
    def tool_result(self, ok, summary): pass
    def info(self, text): pass
    def error(self, text): pass
    def hook_hint(self, text): pass


def run_subagent(
    parent: AgentLoop,
    description: str,
    agent_type: str = "explore",
    max_turns: int | None = None,
) -> tools.ToolResult:
    """在主循环内同步跑一个只读子代理，返回带统计信息的摘要 ToolResult。"""
    if agent_type and agent_type != "explore":
        return tools.ToolResult(False, f"[error] 未知子代理类型: {agent_type}（目前只有 explore）")

    cfg = parent.config
    budget = cfg.subagent_max_tokens_chars
    sub_cfg: Config = replace(
        cfg,
        read_only=True,
        auto_approve=True,
        max_turns=int(max_turns or cfg.subagent_max_turns),
    )
    sub_policy = Policy(
        workspace=cfg.workspace,
        read_only=True,
        auto_approve=True,
        allow_outside_workspace=False,  # 子代理不出工作区
        deny_globs=cfg.deny_globs,
    )
    # 子会话落在主会话目录下：审计时能看到子代理走过哪些路
    sub_session = Session(cfg.workspace, parent.session.dir / "subagents")
    sub_loop = AgentLoop(
        sub_cfg,
        parent.llm,
        sub_session,
        Approver(auto=True, console=_NullConsole()),
        _NullConsole(),
        policy=sub_policy,
        system_prompt=SUBAGENT_SYSTEM.format(workspace=cfg.workspace, budget=budget),
        tool_filter=EXPLORE_TOOLS,
        hooks_enabled=False,
    )
    summary = (sub_loop.run(description) or "").strip()
    turns = sub_session.turn
    tokens = sub_session.usage.get("total_tokens", 0)

    # 统计行 + 摘要：统计在前，主界面工具结果预览能直接看到开销
    head = f"[子代理 explore · {turns} 轮 · {tokens / 1000:.1f}k tokens]"
    body = summary[:budget] if summary else "（子代理没有产出结论）"
    return tools.ToolResult(
        True,
        f"{head}\n{body}",
        {"subagent": agent_type, "turns": turns, "tokens": tokens, "summary_chars": len(body)},
    )
