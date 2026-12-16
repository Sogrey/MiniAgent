"""终端输出层：把 Agent 的事件变成可读、有层次的终端画面。

和 loop.PlainConsole 的接口一致（text / reasoning / tool_call / tool_result / info / error），
多出来的 text_end / footer / banner 是可选钩子，loop 用 getattr 调用，测试里的
SilentConsole 不受影响。
"""
from __future__ import annotations

import os
import sys
import threading
import time

from . import theme
from .markdown import MarkdownRenderer

TOOL_LABELS = {
    "read_file": "Read",
    "write_file": "Write",
    "edit_file": "Edit",
    "list_files": "List",
    "grep": "Grep",
    "run_shell": "Bash",
    "todo_write": "Todo",
    "todo_read": "Todo",
}

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
THINK_SHOW_LIMIT = 2_000  # 思考正文直显上限（字符），超出部分省略并提示
STATUS_MIN_ROWS = 10  # 终端太矮（<10 行）不启用固定状态栏，避免挤压正文


def compose_status(left: str, right: str, width: int) -> str:
    """状态栏文本：左操作提示 + 右工作区路径（与原 editor 提示行同款布局）。"""
    total = max(20, width - 2)
    budget = total - 3
    right = (right or "").strip()
    rw = 0
    if right:
        cap = max(8, min(budget - 14, max(24, total // 2)))
        right = theme.shorten(right, cap)
        rw = theme.display_width(right)
    left_room = max(0, budget - rw) if right else total - 2
    left = theme.truncate(left or "", left_room)
    line = "  " + left
    if right:
        pad = max(1, total - 2 - theme.display_width(left) - rw)
        line += " " * pad + right
    return line


class StatusBar:
    """固定底部状态栏（v0.6.12 真机反馈：提示行不该随对话滚走）。

    原理：ANSI 滚动区（DECSTBM）把最后一行划出来，所有输出（对话、思考计时、
    转圈）都在滚动区内；状态栏独立画在最后一行，被 \x1b[J/2J 擦掉时由调用方
    重绘（editor 的 write_hook）。非 TTY 全程 no-op。
    """

    def __init__(self) -> None:
        self.active = False
        self.text = ""

    def _rows(self) -> int:
        return theme.terminal_height()

    def _cursor_row(self) -> int | None:
        """光标所在可见行（1 起）。Windows 用控制台 API 直查；无法查询返回 None。

        不用 DSR（\x1b[6n）：光标位置回包走 stdin，会与用户按键竞争，得不偿失
        （editor 的按键循环已经在从 stdin 读键）。非 Windows / 非 TTY / 调用失败
        一律 None，调用方按“查不到就原位恢复”的老路径走。
        """
        try:
            if os.name != "nt" or not sys.stdout.isatty():
                return None
            import ctypes

            # 不用 ctypes.wintypes：部分 Python 版本把 COORD/SMALL_RECT 收成私有名
            # （_COORD），自带结构体定义才稳
            class _COORD(ctypes.Structure):
                _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

            class _SMALL_RECT(ctypes.Structure):
                _fields_ = [
                    ("Left", ctypes.c_short),
                    ("Top", ctypes.c_short),
                    ("Right", ctypes.c_short),
                    ("Bottom", ctypes.c_short),
                ]

            class _CONSOLE_SCREEN_BUFFER_INFO(ctypes.Structure):
                _fields_ = [
                    ("dwSize", _COORD),
                    ("dwCursorPosition", _COORD),
                    ("wAttributes", ctypes.c_ushort),
                    ("srWindow", _SMALL_RECT),
                    ("dwMaximumWindowSize", _COORD),
                ]

            kernel32 = ctypes.windll.kernel32
            info = _CONSOLE_SCREEN_BUFFER_INFO()
            handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
            if not kernel32.GetConsoleScreenBufferInfo(handle, ctypes.byref(info)):
                return None
            # 缓冲区坐标 → 可见区行号：大回滚缓冲下 srWindow 只覆盖可见部分
            return info.dwCursorPosition.Y - info.srWindow.Top + 1
        except Exception:  # noqa: BLE001 - 查询失败退原位恢复，不影响主流程
            return None

    def enable(self, left: str, right: str, width: int) -> None:
        rows = self._rows()
        if rows < STATUS_MIN_ROWS:
            self.active = False
            return
        self.active = True
        self.text = compose_status(left, right, width)
        # 设滚动区为 1..H-1。注意：部分终端（conhost/WT）在 DECSTBM 后把光标归位
        # 到 (1,1)，不包住的话后续输出会从屏幕顶部重画、把 banner 擦掉
        # （真机踩坑 2026-12-16）。
        # DECSC/DECRC 是单槽位：这里必须内联画栏，不能再调 redraw()（它的内层
        # save 会覆盖外层槽位，导致光标回不到原位、输入框画到屏幕顶部）。
        cur_row = self._cursor_row()  # 必须在设滚动区前查：DECSTBM 会把光标归位
        sys.stdout.write(
            "\x1b7"
            + f"\x1b[1;{rows - 1}r"
            + f"\x1b[{rows};1H\x1b[2K"
            + theme.sgr(theme.GREY, self.text)
        )
        if cur_row is not None and cur_row >= rows:
            # 光标停在状态行（滚动区外，常见于屏幕已满时启动：上次退出残留+
            # 启动 banner 把光标顶到最底行）：原位恢复会让输入框画到状态栏上，
            # 且区外的换行不滚屏、框体被屏幕底缘压扁（2026-12-17 真机：Ctrl-D
            # 退出后同窗口二次启动复现）。拉回区内最后一行行首再滚一行：底部
            # 内容上移一行，输入框有完整落点，状态栏不被覆盖。
            sys.stdout.write(f"\x1b[{rows - 1};1H\n")
        else:
            sys.stdout.write("\x1b8")
        sys.stdout.flush()

    def redraw(self) -> None:
        """重画最后一行并保持光标位置（editor 每次重绘后都会调用）。"""
        if not self.active:
            return
        rows = self._rows()
        sys.stdout.write(
            "\x1b7"                                  # 存光标（DECSC）
            + f"\x1b[{rows};1H\x1b[2K"               # 到最后一行清行
            + theme.sgr(theme.GREY, self.text)       # 状态栏内容
            + "\x1b8"                                # 还原光标（DECRC）
        )
        sys.stdout.flush()

    def disable(self) -> None:
        if not self.active:
            return
        self.active = False
        rows = self._rows()
        # 退出语义（用户定）：输入框与驻底状态栏都要移除，光标停在「再见」下一行。
        # 先抹掉状态栏行再复位滚动区，否则栏文字残留在屏底；
        # \x1b[r 复位滚动区时光标会被终端归位到 (1,1)（与 enable 同坑），
        # 用单槽位 DECSC/DECRC 包住，光标原位不动。
        sys.stdout.write(
            "\x1b7"
            + f"\x1b[{rows};1H\x1b[2K"
            + "\x1b[r"
            + "\x1b8"
        )
        sys.stdout.flush()


class Console:
    def __init__(self, color: bool = True, width: int | None = None, footer: bool = True) -> None:
        theme.configure(color)
        self.width = width or theme.terminal_width()
        self.footer_enabled = footer
        self._md = MarkdownRenderer(self._emit, width=self.width)
        self._reasoning = False
        self._reason_len = 0
        self._reason_cut = False
        self._reason_start = 0.0
        self._spin = 0
        self._think_verbose = True  # 默认：思考正文浅灰直接显示；/think off 静默
        self._last_kind = ""
        # 执行期转圈：TTY 下耗时工具原地显示“执行中… X.Xs”（真机反馈：不能长时间无输出）
        self._exec_thread: threading.Thread | None = None
        self._exec_stop: threading.Event | None = None
        # 连续同工具调用折叠缓冲：[(name, desc, ok, summary|None)]，summary=None 表示结果未回填
        self._pending: list[tuple[str, str, bool, str | None]] = []
        self._pending_kind = ""  # 缓冲里的工具名（空 = 无缓冲）
        try:
            self._tty = bool(sys.stdout.isatty())
        except (AttributeError, ValueError):
            self._tty = False
        self._sb = StatusBar()

    # ---------- 底层 ----------

    def _emit(self, line: str) -> None:
        print(line, flush=True)

    def _close_reasoning(self) -> None:
        if not self._reasoning:
            return
        self._flush_pending()  # 思考在工具之后：先打缓冲的工具树，再收思考
        elapsed = time.time() - self._reason_start
        line = f"  ✻ 思考 {elapsed:.1f}s · {self._reason_len} 字"
        if self._think_verbose:
            # 直接显示模式：正文已流式写过，收尾打摘要行，与回答正文空一行隔开
            print()
            print(theme.sgr(theme.GREY, line), flush=True)
        elif self._tty:
            # 静默模式（TTY）：用 \r 覆盖 spinner，摘要行后空一行
            sys.stdout.write("\r\x1b[K" + theme.sgr(theme.GREY, line) + "\n\n")
            sys.stdout.flush()
        else:
            print(theme.sgr(theme.GREY, line), flush=True)
        self._reasoning = False

    def set_think_verbose(self, value: bool) -> None:
        """True = 思考正文浅灰直接显示（默认），False = 静默，只收摘要行。"""
        self._think_verbose = bool(value)

    @property
    def think_verbose(self) -> bool:
        return self._think_verbose

    # ---------- loop 调用的接口 ----------

    def text(self, chunk: str) -> None:
        self._stop_exec()  # 先停执行期转圈，别和正文抢行
        self._flush_pending()  # 模型开始说话：先把攒的工具块打出去
        self._close_reasoning()
        if self._last_kind == "tool":
            print()
        self._last_kind = "text"
        self._md.feed(chunk)

    def reasoning(self, chunk: str) -> None:
        self._stop_exec()
        if not self._reasoning:
            self._reasoning = True
            self._reason_len = 0
            self._reason_cut = False
            self._spin = 0
            self._reason_start = time.time()
        self._reason_len += len(chunk)
        if self._think_verbose:
            # 直接显示：思考正文浅灰流式打出，引导符 “  ⋯ ” 开头，续行缩进
            if not self._reason_cut:
                if self._reason_len == len(chunk):  # 第一段：空行起一段，打引导符
                    print()
                    sys.stdout.write(theme.sgr(theme.GREY, "  ⋯ "))
                shown_total = self._reason_len
                over = shown_total - THINK_SHOW_LIMIT
                shown = chunk[: len(chunk) - over] if over > 0 else chunk
                if len(shown) < len(chunk):
                    self._reason_cut = True
                sys.stdout.write(theme.sgr(theme.GREY, shown.replace("\n", "\n    ")))
                if self._reason_cut:
                    sys.stdout.write(theme.sgr(theme.GREY, "\n  ⋯ …思考过长，后续省略"))
                sys.stdout.flush()
            return

        # 静默模式：spinner 一行原地刷新，不占正文空间
        if not self._tty:
            return
        elapsed = time.time() - self._reason_start
        frame = SPINNER[self._spin % len(SPINNER)]
        self._spin += 1
        line = (
            "  "
            + theme.sgr(theme.YELLOW, frame)
            + " "
            + theme.sgr(theme.GREY, f"思考中… {elapsed:.1f}s · {self._reason_len} 字")
        )
        sys.stdout.write("\r\x1b[K" + line)
        sys.stdout.flush()

    def tool_call(self, name: str, desc: str) -> None:
        self._stop_exec()
        self._close_reasoning()
        self._md.flush()
        # 连续同工具：先进缓冲，序列结束时整块输出（树形合并）
        if self._pending_kind and name != self._pending_kind:
            self._flush_pending()
        self._pending_kind = name
        rest = desc[len(name):].strip() if desc.startswith(name) else desc.strip()
        self._pending.append((name, rest, True, None))
        self._last_kind = "tool"

    def tool_result(self, ok: bool, summary: str) -> None:
        self._stop_exec()
        text = summary.strip()
        if text.startswith("#"):
            text = text.lstrip("#").strip()  # read_file 的标题行，去掉 "# " 更好读
        # 按 FIFO 回填最早一条未回填项：并行调用是“全部 tool_call 先到、结果后到”，
        # 逐条对号入座，之前只回填末条导致前面的记录只剩一个勾（真机踩坑）
        if self._pending and self._pending_kind:
            for i, (name, rest, _ok, res) in enumerate(self._pending):
                if res is None:
                    self._pending[i] = (name, rest, ok, text)
                    return
        body = theme.sgr(theme.DIM if ok else theme.RED, text)
        print("  " + theme.sgr(theme.GREY, "└") + " " + body)
        self._last_kind = "tool"

    def _flush_pending(self) -> None:
        """把连续同工具调用打成树形：单次保持两行，多次合并。"""
        batch = self._pending
        self._pending = []
        kind = self._pending_kind
        self._pending_kind = ""
        if not batch:
            return

        label = TOOL_LABELS.get(kind, kind)
        head = theme.sgr(theme.GREEN, "●") + " " + theme.sgr(theme.BOLD, label)
        total = len(batch)
        suffix = theme.sgr(theme.GREY, f"  × {total}") if total > 1 else ""
        lead = "" if self._last_kind in ("", "banner") else "\n"
        print(lead + "  " + head + ("  " + theme.sgr(theme.GREY, batch[0][1]) if total == 1 and batch[0][1] else "") + suffix, flush=True)

        for i, (name, rest, ok, summary) in enumerate(batch):
            summary = summary or ""  # 未回填（流被中断）按空处理，别把 None 印出来
            last = i == total - 1
            branch = theme.sgr(theme.GREY, "└" if last else "├")
            ok_mark = theme.sgr(theme.GREEN if ok else theme.RED, "✓" if ok else "✗")
            body = theme.sgr(theme.DIM if ok else theme.RED, summary)
            if total == 1:
                # 单次：保持原两行样式
                print("  " + theme.sgr(theme.GREY, "└") + " " + body, flush=True)
            else:
                print("  " + branch + " " + ok_mark + " " + body, flush=True)

    def info(self, text: str) -> None:
        self._stop_exec()
        self._flush_pending()
        self._md.flush()
        print(theme.sgr(theme.GREY, text), flush=True)

    def hook_hint(self, text: str) -> None:
        """钩子反馈的可见化：不打断工具树合并缓冲，不碰 Markdown 半行。"""
        self._stop_exec()
        print(theme.sgr(theme.YELLOW, text), flush=True)

    def error(self, text: str) -> None:
        self._stop_exec()
        self._flush_pending()
        self._md.flush()
        print(theme.sgr(theme.RED, text), file=sys.stderr)

    # ---------- 执行期可见性（真机反馈：耗时操作长时间无输出像卡死） ----------

    def tool_exec(self, name: str) -> None:
        """工具开始执行（审批之后、执行之前由 loop 调）：TTY 下原地转圈 + 计时。

        非 TTY（管道/测试/重定向）零输出；任何下一条输出都会先停掉它。
        """
        self._stop_exec()
        if not self._tty:
            return
        label = TOOL_LABELS.get(name, name)
        stop = threading.Event()
        start = time.time()

        def _spin() -> None:
            i = 0
            while not stop.wait(0.2):
                frame = SPINNER[i % len(SPINNER)]
                i += 1
                line = "  " + theme.sgr(theme.YELLOW, frame) + " " + theme.sgr(
                    theme.GREY, f"{label} 执行中… {time.time() - start:.1f}s"
                )
                sys.stdout.write("\r\x1b[K" + line)
                sys.stdout.flush()

        self._exec_stop = stop
        self._exec_thread = threading.Thread(target=_spin, daemon=True)
        self._exec_thread.start()

    def _stop_exec(self) -> None:
        thread = self._exec_thread
        if thread is None:
            return
        self._exec_stop.set()
        thread.join()
        self._exec_thread = None
        if self._tty:
            sys.stdout.write("\r\x1b[K")  # 清掉转圈行，给真正的输出让位
            sys.stdout.flush()

    # ---------- 固定状态栏 ----------

    def status_bar(self, left: str, right: str) -> None:
        """启用/刷新底部状态栏（每轮输入前调用，顺带处理终端尺寸变化）。"""
        if not self._tty:
            return
        self._sb.enable(left, right, self.width)

    def status_bar_touch(self, _text: str = "") -> None:
        """editor 写入后调用（带写入内容参数）：擦除序列会波及状态栏，按需重绘。"""
        if self._tty:
            self._sb.redraw()

    def status_bar_off(self) -> None:
        if self._tty:
            self._sb.disable()

    # ---------- 可选钩子 ----------

    def text_end(self) -> None:
        """一条 assistant 消息结束：先刷工具块，再刷 Markdown 半行。"""
        self._stop_exec()
        self._flush_pending()
        self._md.flush()
        self._close_reasoning()

    def footer(self, elapsed: float, tokens: int, turns: int) -> None:
        if not self.footer_enabled or (not tokens and not turns):
            return
        self._flush_pending()
        bits = [f"{elapsed:.1f}s"]
        if tokens:
            bits.append(f"{tokens / 1000:.1f}k tokens" if tokens >= 1000 else f"{tokens} tokens")
        if turns:
            bits.append(f"{turns} 轮")
        print()
        print(theme.sgr(theme.GREY, "  · " + " · ".join(bits)), flush=True)

    def banner(
        self,
        version: str,
        workspace: str,
        model: str,
        base_url: str,
        session_id: str,
        mode: str,
    ) -> None:
        title = f"miniagent {version}"
        subtitle = "零依赖命令行编程智能体 · Tab 补全 · Ctrl-C 中断"
        inner = min(self.width - 10, max(theme.display_width(subtitle), 46))
        total = inner + 6  # 行框：2 空格 + "│ " + inner + " │"

        def box_line(text: str, plain_width: int) -> str:
            return theme.sgr(theme.GREY, "  │ ") + text + " " * (inner - plain_width) + theme.sgr(theme.GREY, " │")

        print()
        head = "  ╭─ "
        dashes = total - theme.display_width(head) - theme.display_width(title) - 2
        print(
            theme.sgr(theme.GREY, head)
            + theme.sgr(theme.BOLD, title)
            + theme.sgr(theme.GREY, " " + "─" * max(0, dashes) + "╮")
        )
        print(box_line(theme.sgr(theme.GREY, subtitle), theme.display_width(subtitle)))
        print(theme.sgr(theme.GREY, "  ╰" + "─" * (total - 4) + "╯"))

        host = base_url.replace("https://", "").replace("http://", "").rstrip("/")
        rows = [
            ("工作区", workspace),
            ("模型", f"{model}  @ {host}"),
            ("会话", f"{session_id}  ·  {mode}"),
        ]
        for label, value in rows:
            print("  " + theme.sgr(theme.GREY, theme.pad(label, 8)) + theme.truncate(value, self.width - 10))
        print(theme.sgr(theme.GREY, "  /help 查看命令，输入 / 后按 Tab 补全"))
        print()
        self._last_kind = "banner"
