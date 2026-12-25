"""A reply's Markdown as styled lines, one source line at a time, so what the model writes can
go to the terminal's own history as it comes and is never drawn twice.

Only what models write: headings, lists, quotes, tables, fenced code, bold, italics, inline
code and links. Everything else stays as written. A style is a name `screen` maps to the
terminal's own sixteen colors.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

#: (style, text) pieces of one line.
Line = list[tuple[str, str]]

_INLINE = re.compile(
    r"(?P<code>`+)(?P<codetext>.+?)(?P=code)"
    r"|\*\*(?P<bold>\S(?:.*?\S)?)\*\*"
    r"|(?<![\w*])\*(?P<italic>[^\s*](?:[^*]*[^\s*])?)\*(?![\w*])"
    r"|\[(?P<label>[^\]\n]+)\]\((?P<url>[^)\s]+)\)"
)
_FENCE = re.compile(r"^\s{0,3}(?P<mark>`{3,}|~{3,})\s*(?P<language>[\w+#.-]*)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*$")
_ITEM = re.compile(r"^(?P<indent>\s*)(?P<mark>[-*+]|\d{1,3}[.)])\s+(?P<text>.*)$")
_RULE = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
#: Escape sequences and other control characters a reply or a tool could carry: never sent to
#: the terminal, which would obey them. Bidirectional marks could make a command read as another.
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def safe(text: str) -> str:
    """`text` with nothing a terminal would act on."""
    return _CONTROL.sub("\ufffd", text.replace("\r\n", "\n").replace("\t", "    "))


def width_of(text: str) -> int:
    """Columns `text` takes: two for wide characters, none for the ones that combine."""
    if text.isascii():
        return len(text)
    from prompt_toolkit.utils import get_cwidth

    return get_cwidth(text)


def inline(text: str, style: str = "") -> Line:
    """The marks inside one paragraph."""
    pieces: Line = []
    at = 0
    for found in _INLINE.finditer(text):
        if found.start() > at:
            pieces.append((style, text[at : found.start()]))
        if found["codetext"] is not None:
            pieces.append(("code", found["codetext"].strip()))
        elif found["bold"] is not None:
            pieces.extend(inline(found["bold"], "strong"))
        elif found["italic"] is not None:
            pieces.append((style or "emphasis", found["italic"]))
        else:
            pieces.append(("link", found["label"]))
            if found["url"] != found["label"]:
                pieces.append(("quiet", f" ({found['url']})"))
        at = found.end()
    if at < len(text):
        pieces.append((style, text[at:]))
    return pieces


def wrap(
    pieces: Line, width: int, first: Line | None = None, rest: Line | None = None
) -> list[Line]:
    """`pieces` on as many lines as they need, broken between words, after ``first`` on the
    first line and ``rest`` on the others."""
    first, rest = first or [], rest if rest is not None else (first or [])
    lines: list[Line] = []
    current: Line = list(first)
    used = room_start = sum(width_of(text) for _, text in first)
    for style, text in pieces:
        for word in re.findall(r"\s+|\S+", text):
            size = width_of(word)
            if used + size > width and used > room_start:
                if word.isspace():
                    continue
                while (
                    current
                    and current[-1][1].isspace()
                    and len(current) > len(first if not lines else rest)
                ):
                    current.pop()
                lines.append(current)
                current = list(rest)
                used = room_start = sum(width_of(part) for _, part in rest)
            while size > width - used and size > width - room_start > 8:
                # A word longer than the line (an address, a hash): cut where it ends.
                cut = max(1, width - used)
                current.append((style, word[:cut]))
                lines.append(current)
                word, current = word[cut:], list(rest)
                used = room_start = sum(width_of(part) for _, part in rest)
                size = width_of(word)
            if word.isspace() and used == room_start and lines:
                continue
            if (
                current
                and current[-1][0] == style
                and len(current) > len(first if not lines else rest)
            ):
                current[-1] = (style, current[-1][1] + word)
            else:
                current.append((style, word))
            used += size
    lines.append(current)
    return lines


class Markdown:
    """Feed it text as it arrives; it answers the lines that are finished."""

    def __init__(self, width: int) -> None:
        self.width = max(20, width)
        self._pending = ""
        self._fence = ""
        self._table: list[str] = []

    @property
    def pending(self) -> str:
        """The line being written, not finished yet."""
        return self._pending

    def feed(self, text: str) -> list[Line]:
        self._pending += safe(text)
        *whole, self._pending = self._pending.split("\n")
        return [line for source in whole for line in self._line(source)]

    def close(self) -> list[Line]:
        """What was left: the last line and a table still open."""
        left, self._pending = self._pending, ""
        lines = [*self._line(left)] if left else []
        lines.extend(self._flush_table())
        self._fence = ""
        return lines

    def _line(self, source: str) -> Iterator[Line]:
        fence = _FENCE.match(source)
        if self._fence:
            if fence and fence["mark"].startswith(self._fence) and not fence["language"]:
                self._fence = ""
                return
            yield [("quiet", "  "), ("block", source)]
            return
        if source.lstrip().startswith("|") and source.count("|") > 1:
            self._table.append(source)
            return
        yield from self._flush_table()
        if fence:
            self._fence = fence["mark"]
            return
        if not source.strip():
            yield []
        elif _RULE.match(source):
            yield [("quiet", "─" * min(self.width, 40))]
        elif heading := _HEADING.match(source):
            yield from wrap(inline(heading[2], "heading"), self.width)
        elif item := _ITEM.match(source):
            depth = "  " * min(4, len(item["indent"].expandtabs(4)) // 2)
            mark = "•" if item["mark"] in "-*+" else item["mark"]
            start = [("", depth), ("quiet", f"{mark} ")]
            yield from wrap(
                inline(item["text"]),
                self.width,
                start,
                [("", " " * sum(len(text) for _, text in start))],
            )
        elif source.lstrip().startswith(">"):
            bar = [("quiet", "│ ")]
            yield from wrap(inline(source.lstrip()[1:].strip(), "quiet"), self.width, bar, bar)
        else:
            yield from wrap(inline(source.strip()), self.width)

    def _flush_table(self) -> list[Line]:
        rows, self._table = self._table, []
        if not rows:
            return []
        cells = [
            [cell.strip() for cell in row.strip().strip("|").split("|")]
            for row in rows
            if not _TABLE_RULE.match(row)
        ]
        count = max((len(row) for row in cells), default=0)
        cells = [row + [""] * (count - len(row)) for row in cells]
        plain = [["".join(text for _, text in inline(cell)) for cell in row] for row in cells]
        widths = [max(width_of(row[column]) for row in plain) for column in range(count)]
        lines: list[Line] = []
        if sum(widths) + 3 * (count - 1) > self.width:
            # Too wide for this terminal: one fact a line, under its row's first cell.
            for row in cells[1:]:
                lines.extend(wrap(inline(row[0], "strong"), self.width))
                for name, value in zip(cells[0][1:], row[1:], strict=True):
                    if value:
                        start: Line = [("quiet", f"  {name}: ")]
                        lines.extend(wrap(inline(value), self.width, start, [("", "    ")]))
            return lines
        for index, row in enumerate(cells):
            line: Line = []
            for column, cell in enumerate(row):
                if column:
                    line.append(("quiet", " │ "))
                line.extend(inline(cell, "strong" if index == 0 else ""))
                gap = widths[column] - width_of(plain[index][column])
                if gap and column < count - 1:
                    line.append(("", " " * gap))
            lines.append(line)
            if index == 0:
                lines.append([("quiet", "─┼─".join("─" * width for width in widths))])
        return lines
