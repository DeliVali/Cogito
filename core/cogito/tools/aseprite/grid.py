"""Pixels as text: one symbol a pixel.

A model cannot place pixels it cannot name, so a sprite is read and written as rows of
symbols. Symbol n is palette entry n (`0-9`, `a-z`, `A-Z`), `.` is a transparent pixel:
PICO-8's cartridge text and aseprite-ai-artist's `look ascii` use the same rule, and a
legend that never changes between a read and the write after it is what makes rows
writable back.

Rows go out with a space between symbols and rulers on both axes. On ARC grids a model
perceived an encoding that gives each cell its own token better than packed text (JSON
86.0 against ASCII 73.5, arXiv 2511.15717, their numbers), and a run like `........` is
one token to most tokenizers. Rows come in with or without the spaces and the rulers.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def _driver_symbols() -> str:
    """The symbols as driver.lua defines them. It reads and writes rows inside Aseprite
    with the same table, so this reads it from there instead of keeping a copy."""
    driver = Path(__file__).with_name("driver.lua").read_text("utf-8")
    found = re.findall(r'^local SYMBOLS = "([0-9A-Za-z]+)"$', driver, re.M)
    if len(found) != 1 or len(re.findall(r"\bSYMBOLS[ \t]*=(?!=)", driver)) != 1:
        raise RuntimeError(
            'driver.lua must define its symbols once, as `local SYMBOLS = "0123..."` '
            "(digits and letters), and never set them again: grid.py reads them from there."
        )
    return found[0]


SYMBOLS = _driver_symbols()
TRANSPARENT = "."
#: A pixel whose colour has no symbol: not in the palette, or past its 62nd entry.
UNKNOWN = "?"
_VALID = frozenset(SYMBOLS + TRANSPARENT)

#: A row's own ruler, as `render` writes it: `12 | . . .`, and the two header lines.
_LABEL = re.compile(r"^\s*\d+\s*\|")
_HEADER = re.compile(r"^\s*x?\s*\|")
_HEX = re.compile(r"^#([0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

Rgba = tuple[int, int, int, int]

COLOUR_HELP = (
    "A colour is `#rrggbb` (or `#rrggbbaa`), a palette symbol such as `7` or `c`, or "
    "`transparent`."
)


class GridError(ValueError):
    """Rows or a colour the model sent that cannot be read, with what to send."""


def parse_hex(text: str) -> Rgba:
    match = _HEX.match(text.strip())
    if match is None:
        raise GridError(f"`{text}` is not a colour. {COLOUR_HELP}")
    digits = match.group(1)
    if len(digits) in (3, 4):
        digits = "".join(digit * 2 for digit in digits)
    values = [int(digits[i : i + 2], 16) for i in range(0, len(digits), 2)]
    return (values[0], values[1], values[2], values[3] if len(values) == 4 else 255)


def hex_text(color: Sequence[int]) -> str:
    red, green, blue = color[0], color[1], color[2]
    alpha = color[3] if len(color) > 3 else 255
    if alpha == 255:
        return f"#{red:02x}{green:02x}{blue:02x}"
    return f"#{red:02x}{green:02x}{blue:02x}{alpha:02x}"


def colour(value: Any) -> dict[str, Any]:
    """A colour as the driver takes it: `{"rgba": [...]}` or `{"index": n}`.

    A palette symbol stays an index, which the driver resolves against the palette as it
    is when the step runs: an earlier step of the same call may have changed it.
    """
    if isinstance(value, bool) or value is None:
        raise GridError(f"A colour is missing. {COLOUR_HELP}")
    if isinstance(value, int):
        if not 0 <= value < 256:
            raise GridError(f"Palette entry {value} does not exist: entries are 0 to 255.")
        symbol = SYMBOLS[value] if value < len(SYMBOLS) else str(value)
        return {"index": value, "symbol": symbol}
    if isinstance(value, (list, tuple)) and len(value) in (3, 4):
        try:
            parts = [int(part) for part in value]
        except (TypeError, ValueError, OverflowError):  # OverflowError: an infinite channel
            raise GridError(f"`{value}` is not a colour. {COLOUR_HELP}") from None
        if not all(0 <= part <= 255 for part in parts):
            raise GridError(f"`{value}`: each of red, green, blue and alpha is 0 to 255.")
        rgba = [*parts, 255][:4]
        return {"rgba": rgba, "text": hex_text(rgba)}
    if not isinstance(value, str) or not value.strip():
        raise GridError(f"`{value}` is not a colour. {COLOUR_HELP}")
    text = value.strip()
    if text.lower() in ("transparent", "none", TRANSPARENT):
        return {"rgba": [0, 0, 0, 0], "text": "transparent"}
    if text.startswith("#"):
        return {"rgba": list(parse_hex(text)), "text": hex_text(parse_hex(text))}
    if len(text) == 1 and text in SYMBOLS:
        return {"index": SYMBOLS.index(text), "symbol": text}
    raise GridError(f"`{value}` is not a colour. {COLOUR_HELP}")


def clean_rows(raw: Any, what: str) -> list[str]:
    """The rows of one image as packed strings, all the same length.

    Takes a list of strings or one string with a row a line, with or without the spaces
    and rulers `render` writes. Ragged rows are refused with each length, never padded:
    a padded row hides the miscount that made it short.
    """
    if isinstance(raw, str):
        lines = raw.splitlines()
        # One string of several lines often starts or ends with an empty one.
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
    elif isinstance(raw, (list, tuple)) and all(isinstance(row, str) for row in raw):
        lines = [line for row in raw for line in (row.splitlines() or [""])]
    else:
        raise GridError(
            f"{what}: `rows` is a list of strings, one a row of pixels, e.g. "
            '["..11..", ".1221.", "..11.."].'
        )
    rows: list[str] = []
    for line in lines:
        if _HEADER.match(line) and not _LABEL.match(line):
            continue
        packed = "".join(_LABEL.sub("", line).split())
        if not packed:
            raise GridError(
                f"{what}: row {len(rows) + 1} is empty. Write `{TRANSPARENT}` for each "
                "transparent pixel."
            )
        rows.append(packed)
    if not rows:
        raise GridError(f"{what}: `rows` has no rows.")
    for number, row in enumerate(rows, start=1):
        for column, symbol in enumerate(row):
            if symbol not in _VALID:
                raise GridError(
                    f"{what}: row {number}, column {column} is `{symbol}`, which is not a "
                    f"pixel symbol. Symbols are palette entries (0-9, a-z, A-Z) and "
                    f"`{TRANSPARENT}` for transparent."
                )
    width = len(rows[0])
    if any(len(row) != width for row in rows):
        lengths = ", ".join(
            f"row {number} has {len(row)}" for number, row in enumerate(rows, start=1)
            if len(row) != width
        )
        raise GridError(
            f"{what}: every row needs the same number of symbols. Row 1 has {width}; "
            f"{lengths}. Count each row again and send them all."
        )
    return rows


def symbols(
    data: bytes, width: int, height: int, mode: str, palette: Sequence[Sequence[int]],
    transparent: int = 0,
) -> tuple[list[str], dict[Rgba, int]]:
    """One image's pixels as rows of symbols, and the colours that have none with how
    many pixels use each. ``data`` is the image in its own format: RGBA, an index a
    pixel, or grey and alpha."""
    lookup: dict[Rgba, str] = {}
    for index, entry in enumerate(palette[: len(SYMBOLS)]):
        lookup.setdefault((entry[0], entry[1], entry[2], entry[3]), SYMBOLS[index])
    rows: list[str] = []
    unknown: dict[Rgba, int] = {}
    size = {"rgb": 4, "gray": 2, "indexed": 1}.get(mode, 4)
    for y in range(height):
        row: list[str] = []
        for x in range(width):
            at = (y * width + x) * size
            if mode == "indexed":
                index = data[at]
                if index == transparent:
                    row.append(TRANSPARENT)
                elif index < len(SYMBOLS) and index < len(palette):
                    row.append(SYMBOLS[index])
                else:
                    row.append(UNKNOWN)
                    entry = palette[index] if index < len(palette) else (0, 0, 0, 255)
                    key = (entry[0], entry[1], entry[2], entry[3])
                    unknown[key] = unknown.get(key, 0) + 1
                continue
            if mode == "gray":
                pixel = (data[at], data[at], data[at], data[at + 1])
            else:
                pixel = (data[at], data[at + 1], data[at + 2], data[at + 3])
            if pixel[3] == 0:
                row.append(TRANSPARENT)
            elif pixel in lookup:
                row.append(lookup[pixel])
            else:
                row.append(UNKNOWN)
                unknown[pixel] = unknown.get(pixel, 0) + 1
        rows.append("".join(row))
    return rows, unknown


#: The widest image whose rows are written with a space between symbols. Wider ones are
#: packed: by the harness's own count a spaced 48x48 is 3,235 tokens, a packed one 1,779.
SPACED_WIDTH = 32


def cost(width: int, height: int) -> int:
    """About how many tokens `render` takes for an image, by the harness's count
    (`context.inbound.size`, measured 2026-12-01: 1.45 a pixel spaced, 0.78 packed)."""
    return int(width * height * (1.45 if width <= SPACED_WIDTH else 0.78)) + 30


def render(rows: Sequence[str], x: int = 0, y: int = 0) -> str:
    """Rows with rulers in canvas coordinates, and a space between symbols while the
    image is narrow enough for that to be worth its tokens."""
    if not rows:
        return ""
    width = len(rows[0])
    gap = " " if width <= SPACED_WIDTH else ""
    label = len(str(y + len(rows) - 1))
    lines: list[str] = []
    if x + width > 10:
        tens = gap.join(str((x + i) // 10 % 10) if (x + i) >= 10 else " " for i in range(width))
        lines.append(f"{' ' * label} | {tens}".rstrip())
    lines.append(f"{'x'.rjust(label)} | " + gap.join(str((x + i) % 10) for i in range(width)))
    for number, row in enumerate(rows):
        lines.append(f"{str(y + number).rjust(label)} | " + gap.join(row))
    return "\n".join(lines)


def legend(palette: Sequence[Sequence[int]], used: Sequence[str] | None = None) -> str:
    """The symbols and their colours, `0=#000000 1=#1d2b53 ...`; only ``used`` when given."""
    parts: list[str] = []
    for index, entry in enumerate(palette[: len(SYMBOLS)]):
        symbol = SYMBOLS[index]
        if used is not None and symbol not in used:
            continue
        parts.append(f"{symbol}={hex_text(entry)}")
    return " ".join(parts)
