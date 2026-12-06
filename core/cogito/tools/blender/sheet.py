"""The views of a scene on one labelled image.

The driver draws each fixed view to its own file (`inblender/views.py`); here they are
laid on one sheet, each with its name and the axes as that view sees them, so the model is
told which way it is looking in the picture itself. One image for four views is one
picture's worth of tokens.
"""

from __future__ import annotations

import io
import math
from collections.abc import Sequence
from pathlib import Path

#: Each view as the person and the model are told it, and the camera's right and up
#: directions there (the same as `inblender/views.py` builds), for drawing the axes.
VIEWS = {
    "persp": "three-quarter",
    "front": "front",
    "back": "back",
    "right": "right side",
    "left": "left side",
    "top": "top",
    "bottom": "bottom",
}
_STAND = {
    "persp": ((1.0, -1.0, 0.75), (0.0, 0.0, 1.0)),
    "front": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
    "back": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    "right": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "left": ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "top": ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0)),
    "bottom": ((0.0, 0.0, -1.0), (0.0, 1.0, 0.0)),
}
_AXES = (((1.0, 0.0, 0.0), "x", (214, 48, 49)), ((0.0, 1.0, 0.0), "y", (39, 150, 70)),
         ((0.0, 0.0, 1.0), "z", (45, 100, 220)))
_GAP = 4
LEGEND = "In each view's corner: red is +x, green +y, blue +z (up)."


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _unit(vector):
    length = math.sqrt(sum(value * value for value in vector)) or 1.0
    return tuple(value / length for value in vector)


def screen_axes(view: str) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """The world directions that point right and up in ``view``."""
    stand, up = _STAND[view]
    forward = _unit(tuple(-value for value in stand))
    side = _unit(_cross(forward, up))
    return side, _cross(side, forward)


def compose(tiles: Sequence[tuple[str, Path]], size: int) -> bytes:
    """A PNG with each view in a grid two wide, labelled, with its axes."""
    from PIL import Image, ImageDraw, ImageFont

    columns = 1 if len(tiles) == 1 else 2
    rows = math.ceil(len(tiles) / columns)
    sheet = Image.new(
        "RGB", (columns * size + (columns - 1) * _GAP, rows * size + (rows - 1) * _GAP),
        (60, 60, 64),
    )
    try:
        font = ImageFont.load_default(size=max(12, size // 28))
    except TypeError:
        font = ImageFont.load_default()
    draw = ImageDraw.Draw(sheet)
    for index, (view, path) in enumerate(tiles):
        with Image.open(path) as opened:
            tile = opened.convert("RGB")
        if tile.size != (size, size):
            tile = tile.resize((size, size))
        left = (index % columns) * (size + _GAP)
        top = (index // columns) * (size + _GAP)
        sheet.paste(tile, (left, top))
        label = VIEWS.get(view, view)
        box = draw.textbbox((left + 8, top + 6), label, font=font)
        draw.rectangle((box[0] - 4, box[1] - 3, box[2] + 4, box[3] + 3), fill=(255, 255, 255))
        draw.text((left + 8, top + 6), label, fill=(20, 20, 24), font=font)
        # The axes as this view sees them, from a point in the lower left corner.
        side, above = screen_axes(view)
        reach = max(22, size // 14)
        origin = (left + reach + 14, top + size - reach - 14)
        for axis, name, colour in _AXES:
            across = sum(a * b for a, b in zip(axis, side, strict=True))
            upward = sum(a * b for a, b in zip(axis, above, strict=True))
            if math.hypot(across, upward) < 0.2:
                # Pointing at the viewer or away: a dot.
                draw.ellipse(
                    (origin[0] - 3, origin[1] - 3, origin[0] + 3, origin[1] + 3), fill=colour
                )
                continue
            tip = (origin[0] + across * reach, origin[1] - upward * reach)
            draw.line((origin, tip), fill=colour, width=3)
            draw.text((tip[0] + 3, tip[1] - 7), name, fill=colour, font=font)
    buffer = io.BytesIO()
    sheet.save(buffer, format="PNG")
    return buffer.getvalue()


def layout(views: Sequence[str]) -> str:
    """Where each view is on the sheet, in words."""
    if len(views) == 1:
        return f"One view: {VIEWS.get(views[0], views[0])}. {LEGEND}"
    places = ("top left", "top right", "bottom left", "bottom right", "third row left",
              "third row right", "fourth row left")
    listed = ", ".join(
        f"{places[index]} {VIEWS.get(view, view)}" for index, view in enumerate(views)
    )
    return f"Views: {listed}. {LEGEND}"


def shrink(data: bytes, width: int) -> bytes:
    """A PNG no wider than ``width``, for showing; the file on disk keeps its size."""
    from PIL import Image

    with Image.open(io.BytesIO(data)) as opened:
        image = opened.convert("RGB")
    if image.width > width:
        image = image.resize((width, round(image.height * width / image.width)))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
