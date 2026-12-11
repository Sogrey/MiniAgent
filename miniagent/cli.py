"""命令行入口：交互式 REPL（带补全的 TUI）+ 一次性执行（-p），以及会话管理命令。"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import __version__ as VERSION
from . import commands, context, filecommands, memory, theme, tools
from .config import Config
from .editor import LineEditor
from .llm import LLMClient
from .loop import AgentLoop, Approver
from .session import Session, fork_session, latest, list_sessions
from .tui import Console


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="miniagent", description="命令行编程智能体（最小实现）")
    p.add_argument("-C", "--workspace", default=".", help="工作区目录，默认当前目录")
    p.add_argument("--config", help="配置文件路径，默认 <workspace>/config.json")
    p.add_argument("-m", "--model", help="模型名，覆盖配置")
    p.add_argument("--base-url", help="OpenAI 兼容端点，如 https://api.example.com/v1")
    p.add_argument("-p", "--print", dest="prompt", help="一次性执行后退出")
    p.add_argument("--resume", nargs="?", const="latest", help="恢复会话（默认最近一个；可传序号如 3 或完整 ID）")
    p.add_argument("--max-turns", type=int, help="最大工具轮数")
    p.add_argument("--yes", action="store_true", help="自动批准写文件与普通命令（高风险命令仍需确认）")
    p.add_argument("--plan", action="store_true", help="只读/计划模式，禁止写入与修改命令")
    p.add_argument("--outside", action="store_true", help="允许访问工作区外路径（每次仍需确认）")
    p.add_argument("--no-stream", action="store_true", help="关闭流式输出")
    p.add_argument("--no-color", action="store_true", help="关闭终端颜色")
    p.add_argument("--version", action="version", version=f"MiniAgent {VERSION}")
    return p


def make_session(cfg: Config, resume: str | None) -> Session:
    if resume:
        sid = latest(cfg.session_root) if resume == "latest" else resolve_session(cfg.session_root, resume)
        if not sid or not (cfg.session_root / sid).is_dir():
            raise SystemExit(f"找不到会话: {resume}")
        return Session(cfg.workspace, cfg.session_root, sid)
    return Session(cfg.workspace, cfg.session_root)


def resolve_session(root: Path, ref: str) -> str:
    """会话引用解析：完整 ID 原样返回；纯数字按 /sessions 列表序号解析。"""
    if ref.isdigit():
        rows = list_sessions(root, limit=50)
        idx = int(ref) - 1
        if 0 <= idx < len(rows):
            return rows[idx]["id"]
    return ref


def mode_text(cfg: Config) -> str:
    if cfg.read_only:
        return "只读/计划"
    return "自动批准" if cfg.auto_approve else "写入需确认"


def main(argv: list[str] | None = None) -> int:
    # Windows 控制台默认按本地代码页输出，统一成 UTF-8，避免中文乱码
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    args = build_parser().parse_args(argv)
    workspace = Path(args.workspace).expanduser().resolve()
    if not workspace.is_dir():
        raise SystemExit(f"工作区不存在: {workspace}")

    cfg = Config.load(
        workspace,
        {
            "model": args.model,
            "base_url": args.base_url,
            "max_turns": args.max_turns,
            "auto_approve": True if args.yes else None,
            "read_only": True if args.plan else None,
            "allow_outside_workspace": True if args.outside else None,
            "stream": False if args.no_stream else None,
        },
        config_path=args.config,
    )
    session = make_session(cfg, args.resume)

    llm = LLMClient(
        base_url=cfg.base_url,
        api_key=cfg.require_api_key(),
        model=cfg.model,
        temperature=cfg.temperature,
        timeout=cfg.timeout,
    )

    theme.enable_vt()
    color = not args.no_color and theme.supports_color()
    console = Console(color=color)
    approver = Approver(auto=cfg.auto_approve, console=console)
    loop = AgentLoop(cfg, llm, session, approver, console)
    session_log = memory.SessionLog(cfg.workspace, session.id)

    def run_turn(text: str) -> None:
        before = dict(session.usage)
        turn_before = session.turn
        msg_before = len(loop.messages)
        started = time.time()
        try:
            loop.run(text)
        except KeyboardInterrupt:
            console.info("\n[已中断当前轮次]")
        console.text_end()
        console.footer(
            time.time() - started,
            session.usage["total_tokens"] - before.get("total_tokens", 0),
            session.turn - turn_before,
        )
        # 每轮结束立即把动作迫盘到每日日志：强杀/断电最多丢当前轮
        try:
            session_log.log_turn(loop.messages[msg_before:])
        except OSError as exc:
            console.error(f"[会话日志写入失败] {exc}")

    def handle_command(line: str):
        """返回 "quit" 表示退出；其余情况返回 True（已处理）。"""
        head, _, rest = line.partition(" ")
        command = commands.find(head)
        if command is None:
            # 内置命令没有 → 查文件命令（.mini-agent/commands/*.md）
            for file_command in filecommands.load_file_commands(cfg.workspace):
                if head == file_command.name:
                    run_turn(filecommands.expand_template(file_command, rest.strip()))
                    return True
            console.info(theme.sgr(theme.YELLOW, f"未知命令 {head}，输入 /help 查看全部"))
            return True

        if command.name == "/exit":
            return "quit"

        if command.name == "/sessions":
            rows = list_sessions(cfg.session_root)
            if not rows:
                console.info("（暂无历史会话）")
                return True
            lines = [theme.sgr(theme.BOLD, f"共 {len(rows)} 个会话（新→旧）"), ""]
            for i, row in enumerate(rows, 1):
                mark = theme.sgr(theme.CYAN, f"{i:>3}")
                summary = row["summary"] or theme.sgr(theme.GREY, "（无消息）")
                lines.append(f"  {mark}  {theme.sgr(theme.GREY, row['mtime'])}  {theme.sgr(theme.GREY, row['id'])}")
                lines.append(f"        {summary}")
            lines.append("")
            lines.append(theme.sgr(theme.GREY, "  恢复：miniagent --resume <序号或ID>；分叉：/fork <序号或ID>"))
            console.info("\n".join(lines))
            return True

        if command.name == "/fork":
            ref = rest.strip()
            if not ref:
                console.info(theme.sgr(theme.YELLOW, "用法：/fork <序号或ID>（用 /sessions 查看列表）"))
                return True
            try:
                sid = resolve_session(cfg.session_root, ref)
                new_id = fork_session(cfg.session_root, sid)
                console.info(f"已分叉会话 {sid} → {new_id}")
                console.info(theme.sgr(theme.GREY, f"  下次启动：miniagent --resume {new_id}"))
            except FileNotFoundError as exc:
                console.info(theme.sgr(theme.YELLOW, f"找不到会话: {ref}"))
            return True

        if command.name == "/help":
            base = commands.help_text(console.width)
            extra = filecommands.load_file_commands(cfg.workspace)
            if extra:
                lines = [base, "", theme.sgr(theme.BOLD, "文件命令（.mini-agent/commands/）"), ""]
                for fc in extra:
                    lines.append("  " + theme.sgr(theme.CYAN, fc.name) + "  " + theme.sgr(theme.GREY, fc.description))
                console.info("\n".join(lines))
            else:
                console.info(base)
            return True

        if command.name == "/clear":
            loop.messages = [{"role": "system", "content": loop.build_system_prompt()}]
            session.save_messages(loop.messages)
            console.info("上下文已清空，开始新话题。")
            return True

        if command.name == "/compact":
            loop.messages, info = context.compact(loop.messages, cfg.keep_recent_tokens)
            if info.get("compacted"):
                console.info(
                    f"已压缩：{info['before_tokens']} → {info['after_tokens']} tokens，"
                    f"移除 {info['dropped_messages']} 条消息"
                )
            else:
                console.info("当前消息太少，不需要压缩。")
            session.save_messages(loop.messages)
            return True

        if command.name == "/undo":
            console.info(session.undo_last())
            return True

        if command.name == "/cost":
            console.info(
                f"prompt={session.usage['prompt_tokens']}  "
                f"completion={session.usage['completion_tokens']}  "
                f"total={session.usage['total_tokens']}  轮次={session.turn}"
            )
            return True

        if command.name == "/todo":
            console.info(tools.todo_read(loop.tool_ctx).content)
            return True

        if command.name == "/config":
            console.info(
                f"model      {cfg.model}\n"
                f"base_url   {cfg.base_url}\n"
                f"workspace  {cfg.workspace}\n"
                f"shell      {cfg.effective_shell}\n"
                f"max_turns  {cfg.max_turns}\n"
                f"mode       {mode_text(cfg)}\n"
                f"context    budget={cfg.context_budget_tokens}  keep_recent={cfg.keep_recent_tokens}"
            )
            return True

        if command.name == "/model":
            name = rest.strip()
            if not name:
                console.info(f"当前模型：{cfg.model}  @ {cfg.base_url}")
                return True
            cfg.model = name
            llm.model = name
            console.info(f"模型已切换为 {name}（本会话生效）")
            return True

        if command.name == "/plan":
            cfg.read_only = not cfg.read_only
            loop.policy.read_only = cfg.read_only
            console.info(f"只读/计划模式：{'开' if cfg.read_only else '关'}")
            return True

        if command.name == "/auto":
            cfg.auto_approve = not cfg.auto_approve
            approver.auto = cfg.auto_approve
            loop.policy.auto_approve = cfg.auto_approve
            console.info(f"自动批准：{'开' if cfg.auto_approve else '关'}（高风险命令始终逐次确认）")
            return True

        if command.name == "/think":
            arg = rest.strip().lower()
            if arg == "show":
                console.show_last_reasoning()
                return True
            if arg in ("on", "1", "true"):
                console.set_think_verbose(True)
            elif arg in ("off", "0", "false"):
                console.set_think_verbose(False)
            else:
                console.set_think_verbose(not console.think_verbose)
            console.info(
                "思考链：" + ("完整显示（灰色）" if console.think_verbose else "折叠（只显示耗时与字数）"))
                + theme.sgr(theme.GREY, "；/think show 展开最近一次思考")
            )
            return True

        if command.name == "/memory":
            console.info(memory.load_prompt_section(cfg.workspace) or "（记忆为空：模型会经 memory_append 积累，也可以直接编辑 MEMORY.md）")
            return True

        console.info(theme.sgr(theme.YELLOW, f"{head} 未实现"))
        return True

    def log_session_end() -> None:
        """会话退出收尾：给增量日志补结果与用量（日志块在每轮已落盘）。"""
        if len([m for m in loop.messages if m.get("role") == "user"]) == 0:
            return  # 本会话没真正聊过，不写日志占文件
        try:
            session_log.close(loop.messages, session.usage)
        except OSError as exc:
            console.error(f"[会话日志写入失败] {exc}")

    if args.prompt:
        try:
            run_turn(args.prompt)
        except KeyboardInterrupt:
            return 130
        finally:
            log_session_end()
        return 0

    console.banner(
        version=VERSION,
        workspace=str(cfg.workspace),
        model=cfg.model,
        base_url=cfg.base_url,
        session_id=session.id,
        mode=mode_text(cfg),
    )

    editor = LineEditor(commands.SlashCompleter(cfg.workspace))

    while True:
        hint = f"{mode_text(cfg)} · 回车发送 · Ctrl+回车换行 · Tab 补全 · Ctrl-D 退出"
        try:
            line = editor.read(hint=hint)
        except KeyboardInterrupt:
            console.info("\n再见。")
            log_session_end()
            return 0
        if line is None:
            console.info("\n再见。")
            log_session_end()
            return 0

        text = line.strip()
        if not text:
            continue
        if text.startswith("/"):
            outcome = handle_command(text)
            if outcome == "quit":
                log_session_end()
                return 0
            continue

        try:
            run_turn(text)
        except KeyboardInterrupt:
            console.info("\n[已中断当前轮次]")


def entrypoint() -> None:
    sys.exit(main())
