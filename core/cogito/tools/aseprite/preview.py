"""What the model sees of a sprite: an enlarged image, and what the pixels say.

The image is one PNG of the frames side by side: nearest-neighbour at a whole factor, on
a checkerboard where the sprite is transparent, with a coarse grid and rulers in sprite
coordinates. diivi/aseprite-mcp's `view_sprite` has the same shape (about 384 px a frame,
at least 6x up to 128 px, every 8th line, rulers; read 2026-12-01). The image is what
Hong et al.'s PixelBench measured (arXiv 2611.20628: 83.8 with it, 79.9 without, their
numbers), and coarse overlays beat fine ones on COCO (arXiv 2411.18270, theirs). Claude's
vision guide calls images under 200 px unreliable, so a small sprite is still drawn
large.

The facts are counted from the same pixels: frames that are the same, frames with
nothing in them, colours that are not in the palette.
"""

from __future__ import annotations

import heapq
import io
import sys
from array import array
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from .grid import hex_text

#: A frame's longer side in the image, about; diivi's figure.
FRAME_PIXELS = 384
#: The whole image's longer side: Claude scales down past 1568.
SHEET_PIXELS = 1568
MAX_SCALE = 32
COLUMNS = 4
_MARGIN = 14
_GAP = 10
_LIGHT, _DARK = (236, 236, 236, 255), (212, 212, 212, 255)
_LINE = (0, 0, 0, 70)
_INK = (60, 60, 60, 255)
_PAPER = (250, 250, 250, 255)


@dataclass(frozen=True, slots=True)
class Frame:
    """One image the driver reported, as RGBA."""

    number: int
    width: int
    height: int
    rgba: bytes
    x: int = 0
    y: int = 0
    duration: int = 0


def to_rgba(
    data: bytes, width: int, height: int, mode: str, palette: Sequence[Sequence[int]],
    transparent: int = 0,
) -> bytes:
    """An image in the sprite's own pixel format as RGBA."""
    if mode == "rgb":
        return bytes(data[: width * height * 4])
    out = bytearray(width * height * 4)
    if mode == "indexed":
        table = [bytes((c[0], c[1], c[2], c[3])) for c in palette]
        for at in range(width * height):
            index = data[at]
            if index != transparent and index < len(table):
                out[at * 4 : at * 4 + 4] = table[index]
        return bytes(out)
    for at in range(width * height):
        grey, alpha = data[at * 2], data[at * 2 + 1]
        out[at * 4 : at * 4 + 4] = bytes((grey, grey, grey, alpha))
    return bytes(out)


def shrink_for(width: int, height: int) -> int:
    """By how much a sprite too large for the image is reduced: 1 for all but those."""
    return max(1, -(-max(width, height) // (SHEET_PIXELS - 2 * _MARGIN - 2 * _GAP)))


def scale_for(width: int, height: int, count: int) -> int:
    """How many image pixels one sprite pixel becomes."""
    side = max(width, height, 1)
    scale = max(1, min(MAX_SCALE, FRAME_PIXELS // side))
    columns = min(count, COLUMNS)
    rows = -(-count // columns)
    while scale > 1 and (
        columns * (width * scale + _MARGIN + _GAP) > SHEET_PIXELS
        or rows * (height * scale + _MARGIN + _GAP + 12) > SHEET_PIXELS
    ):
        scale -= 1
    return scale


def _marks(origin: int, size: int, step: int, shrink: int, edge: bool) -> list[tuple[int, int]]:
    """Where the grid falls along one axis: (position in the image, the sprite's coordinate).

    A line goes on each multiple of the step in the sprite's own coordinates (`shrink`
    sprite pixels to a pixel of the picture), so a region that starts off the step still
    has them. `edge` also takes the far end.
    """
    span = step * shrink
    first = -(-origin // span) * span
    return [
        ((at - origin) // shrink, at)
        for at in range(first, origin + size * shrink + (1 if edge else 0), span)
    ]


def _checkers(width: int, height: int) -> bytes:
    """The board under the art as RGBA: squares of two pixels, light and dark."""
    light, dark = bytes(_LIGHT), bytes(_DARK)
    across = width // 4 + 1
    even = ((light * 2 + dark * 2) * across)[: width * 4]
    odd = ((dark * 2 + light * 2) * across)[: width * 4]
    return b"".join(even if (y // 2) % 2 == 0 else odd for y in range(height))


def sheet(frames: Sequence[Frame]) -> bytes:
    """The frames as one PNG."""
    from PIL import Image, ImageDraw, ImageFont

    if not frames:
        return b""
    shrink = shrink_for(frames[0].width, frames[0].height)
    if shrink > 1:
        # Larger than the image may be: every `shrink`-th pixel, so it is still a picture
        # of the whole sprite. The rulers keep the sprite's own coordinates.
        frames = frames[:1]
    width, height = frames[0].width // shrink, frames[0].height // shrink
    scale = scale_for(width, height, len(frames))
    columns = min(len(frames), COLUMNS)
    rows = -(-len(frames) // columns)
    titled = len(frames) > 1
    title = 12 if titled else 0
    panel_w = width * scale + _MARGIN
    panel_h = height * scale + _MARGIN + title
    sheet_image = Image.new(
        "RGBA", (columns * panel_w + (columns + 1) * _GAP, rows * panel_h + (rows + 1) * _GAP),
        _PAPER,
    )
    draw = ImageDraw.Draw(sheet_image, "RGBA")
    font = ImageFont.load_default()
    checkers = _checkers(width, height)
    step = 4 if max(width, height) <= 16 else 8 if max(width, height) <= 128 else 32
    for position, frame in enumerate(frames):
        left = _GAP + (position % columns) * (panel_w + _GAP)
        top = _GAP + (position // columns) * (panel_h + _GAP)
        if titled:
            label = f"frame {frame.number}" + (f"  {frame.duration} ms" if frame.duration else "")
            draw.text((left + _MARGIN, top), label, fill=_INK, font=font)
        origin_x, origin_y = left + _MARGIN, top + title + _MARGIN
        art = Image.frombytes("RGBA", (frame.width, frame.height), frame.rgba)
        if shrink > 1:
            art = art.resize((width, height), Image.NEAREST)
        board = Image.frombytes("RGBA", (width, height), checkers)
        board.alpha_composite(art)
        big = board.resize((width * scale, height * scale), Image.NEAREST)
        sheet_image.paste(big, (origin_x, origin_y))
        right, bottom = origin_x + width * scale, origin_y + height * scale
        if scale >= 4:
            for x, _ in _marks(frame.x, width, step, shrink, True):
                draw.line(
                    [(origin_x + x * scale, origin_y), (origin_x + x * scale, bottom)], fill=_LINE
                )
            for y, _ in _marks(frame.y, height, step, shrink, True):
                draw.line(
                    [(origin_x, origin_y + y * scale), (right, origin_y + y * scale)], fill=_LINE
                )
        # Rulers in sprite coordinates: a number where a grid line is.
        for x, number in _marks(frame.x, width, step, shrink, False):
            at = (origin_x + x * scale + 1, origin_y - _MARGIN + 1)
            draw.text(at, str(number), fill=_INK, font=font)
        for y, number in _marks(frame.y, height, step, shrink, False):
            draw.text((left, origin_y + y * scale), str(number), fill=_INK, font=font)
    out = io.BytesIO()
    sheet_image.convert("RGB").save(out, format="PNG")
    return out.getvalue()


def _colours(frame: Frame) -> dict[int, int]:
    """How many pixels of the frame have each colour that is not clear.

    A colour is one number, red in the high byte and alpha in the low one, so numbers
    order as the (red, green, blue, alpha) they stand for.
    """
    pixels = array("I")
    if pixels.itemsize != 4:
        raise ValueError("an unsigned int is not 4 bytes here")
    pixels.frombytes(frame.rgba)
    if sys.byteorder == "little":
        pixels.byteswap()
    return {colour: count for colour, count in Counter(pixels).items() if colour & 0xFF}


def facts(
    frames: Sequence[Frame], palette: Sequence[Sequence[int]], mode: str,
    tags: Sequence[dict] = (),
) -> list[str]:
    """What the pixels say that a model would want to know and cannot see for itself."""
    if not frames:
        return []
    lines: list[str] = []
    known = {(c[0] << 24) | (c[1] << 16) | (c[2] << 8) | c[3] for c in palette}
    used: dict[int, int] = {}
    empty: list[int] = []
    for frame in frames:
        counts = _colours(frame)
        for colour, count in counts.items():
            used[colour] = used.get(colour, 0) + count
        if not counts:
            empty.append(frame.number)
    if empty:
        lines.append(
            f"Nothing is drawn in frame{'s' if len(empty) > 1 else ''} "
            f"{', '.join(map(str, empty))}."
        )
    # Only frames next to each other in the sprite: the list may skip frames in between.
    same = [
        (frames[i - 1].number, frames[i].number)
        for i in range(1, len(frames))
        if frames[i].number == frames[i - 1].number + 1
        and frames[i].rgba == frames[i - 1].rgba and frames[i].number not in empty
    ]
    if same:
        pairs = ", ".join(f"{a} and {b}" for a, b in same[:6])
        lines.append(
            f"Frames {pairs} are the same picture, so nothing moves between them"
            + (" (a hold, if that is meant)." if len(same) < len(frames) - 1 else ".")
        )
    if mode == "rgb":
        strays = [(count, colour) for colour, count in used.items() if colour not in known]
        if strays:
            shown = ", ".join(
                f"{hex_text(colour.to_bytes(4, "big"))} ({count} px)"
                for count, colour in heapq.nlargest(6, strays)
            )
            lines.append(
                f"{len(strays)} colour{'s' if len(strays) > 1 else ''} drawn "
                f"{'are' if len(strays) > 1 else 'is'} not in the palette, so "
                f"{'they show' if len(strays) > 1 else 'it shows'} as `?` in the rows: {shown}"
                + ("..." if len(strays) > 6 else ".")
                + " Layers that blend or are partly transparent make such colours; otherwise "
                "add them with the palette op."
            )
    return lines
