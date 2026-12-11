"""流式 Markdown 渲染：把模型吐出的 `**`、```、`###` 变成终端里能读的排版。

设计取舍：
- 逐行渲染。模型按 token 流式输出，行是天然的安全边界；半行先在缓冲区里等换行，
  这样不会出现"渲染了一半的加粗"。
- 不做完整 Markdown 解析（不画表格线、不处理嵌套列表），只处理终端里影响可读性的部分。
- 所有宽度计算走 theme.display_width，CJK 按 2 列，因此中文折行与悬挂缩进是对的。
"""
from __future__ import annotations

import re

from . import highlight, theme

_FENCE = re.compile(r"^\s*```+\s*([\w+-]*)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_HR = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_QUOTE = re.compile(r"^\s*>\s?(.*)$")
_BULLET = re.compile(r"^(\s*)[-*+•]\s+(.*)$")
_ORDERED = re.compile(r"^(\s*)(\d{1,3})[.)]\s+(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")

_INLINE = re.compile(
    r"`(?P<code>[^`\n]+)`"
    r"|\*\*(?P<bold>[^*\n]+?)\*\*"
    r"|~~(?P<strike>[^~\n]+?)~~"
    r"|\[(?P<text>[^\]\n]+)\]\((?P<url>[^)\n]+)\)"
    r"|(?<!\*)\*(?P<italic>[^*\n]+?)\*(?!\*)"
)


def parse_inline(text: str, base: tuple[str, ...] = ()) -> list[theme.Token]:
    """把一行里的行内标记解析成带样式的片段。"""
    tokens: list[theme.Token] = []
    pos = 0
    for match in _INLINE.finditer(text):
        if match.start() > pos:
            tokens.append((text[pos : match.start()], base))
        if match.group("code") is not None:
            tokens.append((match.group("code"), base + theme.CYAN))
        elif match.group("bold") is not None:
            # 加粗里常嵌着 `代码`，递归一遍，别把反引号留在屏幕上
            tokens.extend(parse_inline(match.group("bold"), base + theme.BOLD))
        elif match.group("strike") is not None:
            tokens.extend(parse_inline(match.group("strike"), base + theme.DIM))
        elif match.group("text") is not None:
            tokens.append((match.group("text"), base))
            url = match.group("url") or ""
            if url:
                tokens.append((" " + url, base + theme.GREY))
        else:
            tokens.extend(parse_inline(match.group("italic") or "", base + theme.ITALIC))
        pos = match.end()
    if pos < len(text):
        tokens.append((text[pos:], base))
    return tokens or [(text, base)]


class MarkdownRenderer:
    """把流式文本块渲染成终端行。emit 收到的是"已经带好 ANSI"的一整行。"""

    def __init__(self, emit, width: int = 100) -> None:
        self._emit = emit
        self.width = width
        self._buf = ""
        self._fence = False
        self._lang = ""
        self._last_blank = True

    # ---------- 对外 ----------

    def feed(self, chunk: str) -> None:
        if not chunk:
            return
        self._buf += chunk.replace("\r\n", "\n").replace("\r", "\n")
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._line(line)

    def flush(self) -> None:
        if self._buf:
            line, self._buf = self._buf, ""
            self._line(line)

    def reset(self) -> None:
        self._buf = ""
        self._fence = False
        self._lang = ""
        self._last_blank = True

    # ---------- 内部 ----------

    def _blank(self) -> None:
        if not self._last_blank:
            self._emit("")
            self._last_blank = True

    def _out(self, text: str) -> None:
        self._emit(text)
        self._last_blank = False

    def _line(self, raw: str) -> None:
        line = raw.expandtabs(4).rstrip()

        # 代码块：围栏内不做任何 Markdown 解析，原样保留缩进
        if self._fence:
            if _FENCE.match(line):
                self._fence = False
                self._out(theme.sgr(theme.GREY, "  └" + ("─" * 3)))
                return
            self._code_line(line)
            return

        fence = _FENCE.match(line)
        if fence:
            self._fence = True
            self._lang = fence.group(1)
            self._blank()
            self._out(theme.sgr(theme.GREY, "  ┌─ " + (self._lang or "code")))
            return

        if not line.strip():
            self._blank()
            return

        if _HR.match(line):
            self._blank()
            self._out(theme.sgr(theme.GREY, "─" * min(self.width, 56)))
            self._blank()
            return

        heading = _HEADING.match(line)
        if heading:
            level = len(heading.group(1))
            text = heading.group(2)
            self._blank()
            base = theme.BOLD + (theme.CYAN if level <= 2 else theme.GREY)
            for prefix, tokens in theme.wrap_tokens(parse_inline(text, base), self.width):
                self._out(prefix + theme.paint(tokens))
            self._blank()
            return

        quote = _QUOTE.match(line)
        if quote:
            tokens = parse_inline(quote.group(1), theme.DIM)
            for prefix, chunk in theme.wrap_tokens(tokens, self.width - 2, "", ""):
                self._out(theme.sgr(theme.GREY, "│ ") + prefix + theme.paint(chunk))
            return

        bullet = _BULLET.match(line)
        if bullet:
            indent = len(bullet.group(1))
            tokens = parse_inline(bullet.group(2))
            first = " " * indent + theme.sgr(theme.GREY, "•") + " "
            nxt = " " * (indent + 2)
            for prefix, chunk in theme.wrap_tokens(tokens, self.width, first, nxt):
                self._out(prefix + theme.paint(chunk))
            return

        ordered = _ORDERED.match(line)
        if ordered:
            indent = len(ordered.group(1))
            number = ordered.group(2) + "."
            tokens = parse_inline(ordered.group(3))
            first = " " * indent + theme.sgr(theme.GREY, number) + " "
            nxt = " " * (indent + len(number) + 1)
            for prefix, chunk in theme.wrap_tokens(tokens, self.width, first, nxt):
                self._out(prefix + theme.paint(chunk))
            return

        # 表格：不画列对齐（流式下做不到），但把竖线换成制表符里的竖线，去掉分隔行
        if line.lstrip().startswith("|"):
            if _TABLE_SEP.match(line.strip()):
                return
            body = line.strip().strip("|").replace("|", " │ ")
            for prefix, chunk in theme.wrap_tokens(
                [(body, theme.DIM)], self.width, "  ", "  "
            ):
                self._out(prefix + theme.paint(chunk))
            return

        tokens = parse_inline(line.strip())
        for prefix, chunk in theme.wrap_tokens(tokens, self.width):
            self._out(prefix + theme.paint(chunk))

    def _code_line(self, line: str) -> None:
        gutter = theme.sgr(theme.GREY, "  │ ")
        room = self.width - 4
        if theme.display_width(line) > room:
            line = theme.truncate(line, room)  # 代码不折行，超宽就截断，避免破坏缩进
        tokens = highlight.highlight_line(line, self._lang)
        self._out(gutter + theme.paint(tokens))
