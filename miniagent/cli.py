"""命令行入口：交互式 REPL（带补全的 TUI）+ 一次性执行（-p），以及会话管理命令。"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from pathlib import Path

from . import __version__ as VERSION
from . import commands, context, filecommands, memory, theme, tools
from .config import Config, save_user_config, user_config_path
from .editor import LineEditor
from .llm import LLMClient
from .loop import AgentLoop, Approver
from .session import Session, fork_session, latest, list_sessions, recent_other
from .tui import Console


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="miniagent", description="命令行编程智能体（最小实现）")
    p.add_argument("-C", "--workspace", default=".", help="工作区目录，默认当前目录")
    p.add_argument("--config", help="配置文件路径；指定后只读该文件，默认按 工作区 config.json > ~/.mini-agent/config.json > .agent/config.json 合并查找")
    p.add_argument("--init", action="store_true", help="首次配置：交互式生成用户级 ~/.mini-agent/config.json（任意目录可用）")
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
    p.add_argument("--plugin", action="append", default=[], metavar="PATH", help="加载插件目录（可重复）；仓库内 .mini-agent/plugins 也始终扫描")
    p.add_argument("--version", action="version", version=f"MiniAgent {VERSION}")
    return p


def _prompt_api_key() -> str:
    """读 Key：真终端不回显；管道/CI 退回普通 input（getpass 在管道下会卡控制台）。"""
    if sys.stdin is not None and sys.stdin.isatty():
        return getpass.getpass("API Key（留空则走环境变量，输入不回显）：").strip()
    return input("API Key（留空则走环境变量）：").strip()


def init_config(home: Path | None = None) -> int:
    """首次配置：交互式写用户级 config.json；home 仅供测试注入。

    只写 base_url / model / api_key，其余项用内置默认值；空 Key 不落盘，
    继续走环境变量。覆盖已有文件按惯例二次确认（回车默认确认）。
    """
    path = user_config_path(home)
    print(f"[init] 用户级配置：{path}")
    existing: dict = {}
    if path.is_file():
        try:
            ans = input("配置已存在，覆盖？[y]是 / [n]否：").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n[init] 已取消，未改动。")
            return 1
        if ans not in ("y", "yes", ""):
            print("[init] 保留原配置，未改动。")
            return 0
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            existing = payload if isinstance(payload, dict) else {}
        except (OSError, json.JSONDecodeError):
            existing = {}

    defaults = Config()  # 内置默认值（不读任何文件）
    default_base = str(existing.get("base_url") or defaults.base_url)
    default_model = str(existing.get("model") or defaults.model)
    try:
        base = input(f"API 端点 base_url [{default_base}]: ").strip() or default_base
        model = input(f"模型名 model [{default_model}]: ").strip() or default_model
        key = _prompt_api_key()
    except (EOFError, KeyboardInterrupt):
        print("\n[init] 已取消，未写入。")
        return 1

    data = {"base_url": base, "model": model}
    if key:
        data["api_key"] = key
    written = save_user_config(data, home)
    print(f"[init] 已写入 {written}")
    if not key and not (os.environ.get("MINIAGENT_API_KEY") or os.environ.get("OPENAI_API_KEY")):
        print("[init] 注意：未写入 Key，运行前请设置 MINIAGENT_API_KEY / OPENAI_API_KEY，或重新运行 --init。")
    print("[init] 优先级：环境变量 > 工作区 config.json > 用户级；下一步在项目目录运行 miniagent。")
    return 0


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
    if args.init:
        return init_config()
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
            "plugin_paths": list(args.plugin) or None,
        },
        config_path=args.config,
    )

    # --plugin 指定的目录先验存在性：让用户立刻看到拼错的路径
    for path in cfg.plugin_paths:
        if not path.is_dir():
            raise SystemExit(f"插件目录不存在: {path}")

    # 会话运行器 + 重启循环：/fork go 可在同一进程内切入分叉会话，配置/状态不丢
    resume = args.resume
    while True:
        code, restart = _repl(cfg, args, resume)
        if restart:
            resume = restart
            continue
        return code


def _repl(cfg: Config, args, resume: str | None) -> tuple[int | None, str | None]:
    """跑一个会话的完整 REPL。返回 (退出码, 待恢复的新会话 ID)。"""
    session = make_session(cfg, resume)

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

    def _next_turn_no() -> int:
        """下一个对话轮次号：messages 里已有 user 条数 + 1（resume 后也能续上）。"""
        return sum(1 for m in loop.messages if m.get("role") == "user") + 1

    def run_turn(text: str) -> None:
        before = dict(session.usage)
        turn_before = session.turn
        msg_before = len(loop.messages)
        # 对话轮次快照：本轮开始前存一份，供 /rewind 回退
        session.save_turn_snapshot(loop.messages, _next_turn_no(), text)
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
            # 内置命令没有 → 查文件命令（工作区 + 插件）
            from . import plugins as plugins_mod

            for file_command in plugins_mod.merged_file_commands(cfg.workspace, loop.plugins):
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
            lines.append(theme.sgr(theme.GREY, "  切换：/switch <序号或ID>（聊天框直接 --resume <ID> 同效）；分叉：/fork <序号或ID> [go]"))
            console.info("\n".join(lines))
            return True

        if command.name == "/fork":
            parts = rest.strip().split()
            if not parts:
                console.info(theme.sgr(theme.YELLOW, "用法：/fork <序号或ID> [go]（用 /sessions 查看列表；go 分叉后立即转入）"))
                return True
            ref = parts[0]
            go = len(parts) > 1 and parts[1].lower() in ("go", "switch")
            try:
                sid = resolve_session(cfg.session_root, ref)
                new_id = fork_session(cfg.session_root, sid)
                console.info(f"已分叉会话 {sid} → {new_id}")
                console.info(theme.sgr(theme.GREY, f"  下次启动：miniagent --resume {new_id}"))
                if go:
                    return "restart", new_id  # 上层重启 REPL 进新会话
            except FileNotFoundError:
                console.info(theme.sgr(theme.YELLOW, f"找不到会话: {ref}"))
            return True

        if command.name == "/switch":
            ref = rest.strip()
            if not ref:
                console.info(theme.sgr(theme.YELLOW, "用法：/switch <序号或ID>（用 /sessions 查看列表）"))
                return True
            try:
                sid = resolve_session(cfg.session_root, ref)
            except FileNotFoundError:
                console.info(theme.sgr(theme.YELLOW, f"找不到会话: {ref}"))
                return True
            log_session_end()
            console.info(theme.sgr(theme.GREY, f"\n—— 切换到会话 {sid} ——\n"))
            return ("restart", sid)

        if command.name == "/help":
            base = commands.help_text(console.width)
            from . import plugins as plugins_mod

            extra = plugins_mod.merged_file_commands(cfg.workspace, loop.plugins)
            if extra:
                lines = [base, "", theme.sgr(theme.BOLD, "文件命令（.mini-agent/commands/ 与插件）"), ""]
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

        if command.name == "/changes":
            records = session.list_checkpoints()
            if not records:
                console.info("（本会话还没有写操作，无可回滚内容）")
                return True
            lines = [theme.sgr(theme.BOLD, f"本会话共 {len(records)} 次写操作（时间 → 序）："), ""]
            for r in records:
                mark = "覆盖" if r["existed"] else "新建"
                lines.append(f"  {theme.sgr(theme.GREY, r['mtime'])}  #{r['seq']:<3d} {theme.sgr(theme.CYAN, r['path'])}  {theme.sgr(theme.GREY, mark)}")
            lines.append("")
            lines.append(theme.sgr(theme.GREY, "  回滚最新一次写：/undo；撤销整轮对话（含文件）：/rewind；面板实时反映剩余写操作"))
            console.info("\n".join(lines))
            return True

        if command.name == "/tree":
            rows = session.list_turns()
            if not rows:
                console.info("（还没有对话轮次快照：每轮对话开始时会自动存一份）")
                return True
            lines = [theme.sgr(theme.BOLD, "对话轮次节点（可回退点）："), ""]
            for r in rows:
                mark = theme.sgr(theme.CYAN, "#%-3d" % r["turn"])
                writes = theme.sgr(theme.YELLOW, f"✍ {r['writes']}") if r["writes"] else ""
                latest = theme.sgr(theme.YELLOW, " ◀ 撤销一步到此") if r["turn"] == rows[-1]["turn"] else ""
                lines.append(
                    f"  {theme.sgr(theme.GREY, r['mtime'])}  {mark}  {r['preview'] or theme.sgr(theme.GREY, '（空）')}"
                    f"  {writes}"
                    f"  {latest}"
                )
            lines.append("")
            lines.append(theme.sgr(theme.GREY, "  撤销一步：/rewind；回退到指定轮：/rewind <序号>（默认连文件回滚；chat 只回对话）"))
            console.info("\n".join(lines))
            return True

        if command.name == "/rewind":
            parts = rest.strip().split()
            # 参数序：/rewind [序号] [chat]，序号缺省 = 撤销最近一轮
            all_rows = session.list_turns()
            chat_only = "chat" in (p.lower() for p in parts)
            nums = [p for p in parts if p.isdigit()]
            if nums:
                turn_no = int(nums[0])
            elif parts and not chat_only:
                console.info(theme.sgr(theme.YELLOW, "用法：/rewind [序号] [chat]（缺省撤销最近一轮；序号用 /tree 查看；默认连文件回滚）"))
                return True
            else:
                if not all_rows:
                    console.info(theme.sgr(theme.YELLOW, "还没有可回退的对话轮次（用 /tree 查看）"))
                    return True
                turn_no = all_rows[-1]["turn"]
            # 默认连文件一起回滚；chat = 只回对话不动文件
            with_files = not chat_only
            if with_files:
                snap_rows = [r for r in all_rows if r["turn"] == turn_no]
                writes = sum(r["writes"] for r in all_rows if r["turn"] >= turn_no)
                preview = snap_rows[0]["preview"] if snap_rows else ""
                console.info(theme.sgr(theme.YELLOW, f"将回到第 {turn_no} 轮（\"{preview}\"）开始前，并回滚之后 {writes} 次写操作。"))
                confirm = input("确认回滚文件？[y]是 / [n]否：").strip().lower()
                if confirm not in ("y", "yes", ""):
                    console.info("已取消。")
                    return True
            outcome = session.rewind(turn_no, with_files)
            if not outcome["ok"]:
                console.info(theme.sgr(theme.YELLOW, outcome["message"]))
                return True
            loop.messages = outcome["messages"]
            console.info(f"{outcome['message']}")
            for item in outcome["rolled"][:10]:
                console.info(theme.sgr(theme.GREY, f"  {item['action']} {Path(item['path']).name}"))
            if len(outcome["rolled"]) > 10:
                console.info(theme.sgr(theme.GREY, f"  …共 {len(outcome['rolled'])} 条"))
            # 给模型注入回退说明（user 角色承载，兼容所有后端）：模型看到后不会重走被撤销的老路
            files = [f"{item['action']}:{Path(item['path']).name}" for item in outcome["rolled"]]
            notice = (
                "[系统通知] 用户已回退对话到更早的节点"
                + (f"，并回滚了 {len(outcome['rolled'])} 次文件修改（{'；'.join(files[:6])}）。"
                   "刚才那轮的做法已被否定。请换一个思路，不要重复刚被撤销的方案；涉及文件改动时先重新读取当前内容。"
                   if with_files and files else
                   "（文件未回滚，磁盘保持现状）。刚才那轮回答已被移除，如需继续涉及那些文件，请先重新读取确认现状。")
            )
            loop.messages.append({"role": "user", "content": notice})
            session.save_messages(loop.messages)
            console.info(theme.sgr(theme.GREY, "  （已向模型注入回退说明，下一轮不会重走老路）"))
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
            files = " + ".join(str(p) for p in cfg.config_files) if cfg.config_files else "（未找到配置文件，使用内置默认值）"
            console.info(
                f"model      {cfg.model}\n"
                f"base_url   {cfg.base_url}\n"
                f"config     {files}\n"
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
            if arg in ("on", "1", "true"):
                console.set_think_verbose(True)
            elif arg in ("off", "0", "false"):
                console.set_think_verbose(False)
            else:
                console.set_think_verbose(not console.think_verbose)
            console.info(
                "思考链：" + ("直接显示（浅灰，默认）" if console.think_verbose else "静默（只收摘要行）")
            )
            return True

        if command.name == "/memory":
            console.info(memory.load_prompt_section(cfg.workspace) or "（记忆为空：模型会经 memory_append 积累，也可以直接编辑 MEMORY.md）")
            return True

        if command.name == "/skill":
            from . import skills as skills_mod

            parts = rest.strip().split(None, 1)
            if not parts:
                loaded = skills_mod.load_skills(cfg.workspace)
                names = "、".join(s.name for s in loaded) if loaded else "（无技能）"
                console.info(theme.sgr(theme.YELLOW, f"用法：/skill <名字> [任务]。可用技能：{names}"))
                return True
            name, task = parts[0], (parts[1] if len(parts) > 1 else "")
            skill = skills_mod.find_skill(skills_mod.load_skills(cfg.workspace), name)
            if skill is None:
                console.info(theme.sgr(theme.YELLOW, f"没有技能「{name}」，用 /skills 查看全部"))
                return True
            run_turn(skills_mod.build_skill_prompt(skill.name, task))
            return True

        if command.name == "/skills":
            from . import skills as skills_mod

            loaded = skills_mod.load_skills(cfg.workspace)
            if not loaded:
                console.info("（无技能：在 .mini-agent/skills/<名字>/SKILL.md 放方法论即可，frontmatter 写 name + description）")
                return True
            lines = [theme.sgr(theme.BOLD, f"可用技能（{len(loaded)}）")]
            for skill in loaded:
                tag = theme.sgr(theme.GREY, f"（{skill.origin}）") if skill.origin != "工作区" else ""
                desc = theme.sgr(theme.GREY, f"：{skill.description}") if skill.description else ""
                lines.append(f"  {theme.sgr(theme.CYAN, skill.name)}{tag}{desc}")
            lines.append("")
            lines.append(theme.sgr(theme.GREY, "  模型会按描述自动用 skill_read 加载；索引已注入系统提示，正文不占上下文。"))
            lines.append(theme.sgr(theme.GREY, "  （内置）= 随包兑底；（用户级）= ~/.mini-agent/skills/，跨项目；（插件）= 插件提供。工作区同名可覆盖。"))
            console.info("\n".join(lines))
            return True

        if command.name == "/mcp":
            from . import mcp as mcp_mod

            parts = rest.strip().split(None, 1)
            if not parts:
                # 列表：连接上的带能力计数，没连上的带失败原因
                if loop.mcp is None:
                    if not getattr(cfg, "mcp_enabled", True):
                        console.info(theme.sgr(theme.YELLOW, "MCP 已在配置中禁用（mcp_enabled=false）"))
                    else:
                        console.info("（未配置 MCP 服务器：在 .mini-agent/settings.json 写 mcp_servers，或 /skill mcp-setup 引导接入）")
                    return True
                rows = loop.mcp.status()
                if not rows:
                    console.info("（未配置 MCP 服务器：在 .mini-agent/settings.json 写 mcp_servers，或 /skill mcp-setup 引导接入）")
                    return True
                lines = [theme.sgr(theme.BOLD, f"MCP 服务器（{len(rows)}）"), ""]
                for row in rows:
                    if row["connected"]:
                        parts_detail = []
                        if row["tools"]:
                            parts_detail.append(f"{row['tools']} 工具")
                        if row["prompts"]:
                            parts_detail.append(f"{row['prompts']} 提示词")
                        if row["resources"]:
                            parts_detail.append(f"{row['resources']} 资源")
                        detail = "，".join(parts_detail) or "无工具"
                        mark = theme.sgr(theme.GREEN, "●")
                        lines.append(f"  {mark} {theme.sgr(theme.CYAN, row['name'])}（{row['transport']}）{theme.sgr(theme.GREY, detail)}")
                    else:
                        reason = theme.sgr(theme.GREY, f"：{row['reason']}") if row["reason"] else ""
                        lines.append(f"  {theme.sgr(theme.RED, '○')} {theme.sgr(theme.CYAN, row['name'])}（{row['transport']}，启动失败）{reason}")
                lines.append("")
                lines.append(theme.sgr(theme.GREY, "  指定使用：/mcp <服务器> [任务]；配置在 .mini-agent/settings.json，/skill mcp-setup 可引导接入。"))
                console.info("\n".join(lines))
                return True
            name, task = parts[0], (parts[1] if len(parts) > 1 else "")
            if loop.mcp is None:
                console.info(theme.sgr(theme.YELLOW, "本会话未接入 MCP（未配置服务器或已禁用），用 /mcp 查看详情"))
                return True
            client = loop.mcp.clients.get(name)
            if client is None:
                reason = next((f[f.index(":") + 2:] for f in loop.mcp.start_failures if f.startswith(name + ":")), "")
                console.info(theme.sgr(theme.YELLOW, f"没有连接上的 MCP 服务器「{name}」{('：' + reason) if reason else ''}，用 /mcp 查看全部"))
                return True
            qualified = [t.qualified for t in client.tools] + [r.qualified for r in client.resources]
            run_turn(mcp_mod.build_mcp_prompt(name, qualified, task))
            return True

        console.info(theme.sgr(theme.YELLOW, f"{head} 未实现"))
        return True

    def log_session_end() -> None:
        """会话退出收尾：给增量日志补结果与用量（日志块在每轮已落盘）+ 关 MCP。"""
        try:
            loop.close()  # MCP 子进程随会话终止
        except Exception:  # noqa: BLE001 - 收尾失败不挡退出
            pass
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
            return 130, None
        finally:
            log_session_end()
        return 0, None

    console.banner(
        version=VERSION,
        workspace=str(cfg.workspace),
        model=cfg.model,
        base_url=cfg.base_url,
        session_id=session.id,
        mode=mode_text(cfg),
    )
    # 上次其它会话在 24h 内动过：提示能接上，接不接由用户决定
    last = recent_other(cfg.session_root, exclude=session.id)
    if last:
        console.info(
            theme.sgr(theme.GREY,
                      f"上次会话 {last['mtime']}（{last['id']}）未收尾？聊天框输入 --resume {last['id']} 接上（确认后切换）；或退出后 miniagent --resume {last['id']} 直接恢复")
        )

    editor = LineEditor(commands.SlashCompleter(cfg.workspace))

    while True:
        hint = f"{mode_text(cfg)} · 回车发送 · Ctrl+回车换行 · Tab 补全 · Ctrl-D 退出"
        try:
            line = editor.read(hint=hint, hint_right=str(cfg.workspace))
        except KeyboardInterrupt:
            console.info("\n再见。")
            log_session_end()
            return 0, None
        if line is None:
            console.info("\n再见。")
            log_session_end()
            return 0, None

        text = line.strip()
        if not text:
            continue

        # 把误敲进聊天框的启动参数就地消化（本地切换会话），不发给模型瞎忙。
        # 与 CLI 启动参数 --resume 不同：这里是聊天框里的"猜测意图"，先二次确认。
        intercepted = commands.parse_cli_style_input(text)
        if intercepted is not None:
            _, ref = intercepted
            try:
                sid = latest(cfg.session_root) if ref == "latest" else resolve_session(cfg.session_root, ref)
                if not sid or not (cfg.session_root / sid).is_dir():
                    raise FileNotFoundError(ref)
            except FileNotFoundError:
                console.info(theme.sgr(theme.YELLOW, f"找不到会话: {ref}（用 /sessions 查看列表）"))
                continue
            # 二次确认（防误触手滑：切换会收尾当前会话）
            summary = next((row["summary"] for row in list_sessions(cfg.session_root) if row["id"] == sid), "")
            show = f"（{summary}）" if summary else ""
            console.info(theme.sgr(theme.GREY, f"将接上会话 {sid}{show}，当前会话会被收尾。"))
            confirm = input("确认切换？[y]是 / [n]否：").strip().lower()
            if confirm not in ("y", "yes", ""):
                console.info("已取消，继续当前会话。")
                continue
            log_session_end()
            console.info(theme.sgr(theme.GREY, f"\n—— 接上会话 {sid} ——\n"))
            return None, sid

        if text.startswith("/"):
            outcome = handle_command(text)
            if outcome == "quit":
                log_session_end()
                return 0, None
            if isinstance(outcome, tuple) and outcome[0] == "restart":
                # /fork go：收尾当前会话，同一进程转入分叉会话
                log_session_end()
                console.info(theme.sgr(theme.GREY, f"\n—— 切换到会话 {outcome[1]} ——\n"))
                return None, outcome[1]
            continue

        try:
            run_turn(text)
        except KeyboardInterrupt:
            console.info("\n[已中断当前轮次]")


def entrypoint() -> None:
    sys.exit(main())
