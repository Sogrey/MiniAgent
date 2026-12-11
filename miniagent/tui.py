"""终端输出层：把 Agent 的事件变成可读、有层次的终端画面。

和 loop.PlainConsole 的接口一致（text / reasoning / tool_call / tool_result / info / error），
多出来的 text_end / footer / banner 是可选钩子，loop 用 getattr 调用，测试里的
SilentConsole 不受影响。
"""
from __future__ import annotations

import sys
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
        self._think_verbose = False
        self._last_kind = ""
        try:
            self._tty = bool(sys.stdout.isatty())
        except (AttributeError, ValueError):
            self._tty = False

    # ---------- 底层 ----------

    def _emit(self, line: str) -> None:
        print(line, flush=True)

    def _close_reasoning(self) -> None:
        if not self._reasoning:
            return
        if self._think_verbose:
            print()
            self._reasoning = False
            return
        elapsed = time.time() - self._reason_start
        line = f"  ✻ 思考 {elapsed:.1f}s · {self._reason_len} 字"
        if self._tty:
            # 结束后空一行，思考摘要与回答正文不贴在一起
            sys.stdout.write("\r\x1b[K" + theme.sgr(theme.GREY, line) + "\n\n")
        else:
            print(theme.sgr(theme.GREY, line))
        sys.stdout.flush()
        self._reasoning = False

    def set_think_verbose(self, value: bool) -> None:
        """True = 完整展开思考链（灰色），False = 只显示耗时与字数。"""
        self._think_verbose = bool(value)

    @property
    def think_verbose(self) -> bool:
        return self._think_verbose

    # ---------- loop 调用的接口 ----------

    def text(self, chunk: str) -> None:
        self._close_reasoning()
        if self._last_kind == "tool":
            print()
        self._last_kind = "text"
        self._md.feed(chunk)

    def reasoning(self, chunk: str) -> None:
        if self._think_verbose:
            if not self._reasoning:
                print()
                sys.stdout.write(theme.sgr(theme.GREY, "  ⋯ "))
                self._reasoning = True
                self._reason_len = 0
                self._reason_cut = False
            if self._reason_cut:
                return
            room = 900 - self._reason_len
            if len(chunk) > room:
                chunk = chunk[:room]
                self._reason_cut = True
            self._reason_len += len(chunk)
            sys.stdout.write(theme.sgr(theme.GREY, chunk.replace("\n", "\n    ")))
            sys.stdout.flush()
            if self._reason_cut:
                sys.stdout.write(theme.sgr(theme.GREY, "\n  ⋯ 推理过长，后续已折叠"))
            sys.stdout.flush()
            return

        # 折叠模式：一行状态，用 \r 原地刷新，不占用正文空间
        if not self._reasoning:
            self._reasoning = True
            self._reason_start = time.time()
            self._reason_len = 0
            self._spin = 0
        self._reason_len += len(chunk)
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
        self._close_reasoning()
        self._md.flush()
        rest = desc[len(name) :].strip() if desc.startswith(name) else desc.strip()
        label = TOOL_LABELS.get(name, name)
        head = theme.sgr(theme.GREEN, "●") + " " + theme.sgr(theme.BOLD, label)
        tail = theme.sgr(theme.GREY, rest)
        lead = "" if self._last_kind in ("", "banner") else "\n"
        print(lead + "  " + head + ("  " + tail if rest else ""))
        self._last_kind = "tool"

    def tool_result(self, ok: bool, summary: str) -> None:
        text = summary.strip()
        if text.startswith("#"):
            text = text.lstrip("#").strip()  # read_file 的标题行，去掉 "# " 更好读
        body = theme.sgr(theme.DIM if ok else theme.RED, text)
        print("  " + theme.sgr(theme.GREY, "└") + " " + body)
        self._last_kind = "tool"

    def info(self, text: str) -> None:
        self._md.flush()
        print(theme.sgr(theme.GREY, text))

    def error(self, text: str) -> None:
        self._md.flush()
        print(theme.sgr(theme.RED, text), file=sys.stderr)

    # ---------- 可选钩子 ----------

    def text_end(self) -> None:
        """一条 assistant 消息结束：把缓冲里的半行刷出去。"""
        self._md.flush()
        self._close_reasoning()

    def footer(self, elapsed: float, tokens: int, turns: int) -> None:
        if not self.footer_enabled or (not tokens and not turns):
            return
        bits = [f"{elapsed:.1f}s"]
        if tokens:
            bits.append(f"{tokens / 1000:.1f}k tokens" if tokens >= 1000 else f"{tokens} tokens")
        if turns:
            bits.append(f"{turns} 轮")
        print()
        print(theme.sgr(theme.GREY, "  · " + " · ".join(bits)))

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
