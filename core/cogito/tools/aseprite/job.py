"""A call's `cels` and `ops` as the steps the driver runs, checked before anything runs.

What can be checked without the sprite is checked here, and each problem is named with
what to send: a model trained on another harness writes `rectangle`, `x1`/`y1`, `colour`,
and those land. What depends on the sprite as it is (a frame that does not exist, a symbol
the palette lacks) is checked by the driver, which raises the same kind of message and
saves nothing.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping
from typing import Any

from . import grid, palettes
from .reference import OP_COMMANDS

#: Aseprite takes 65,535. The driver draws pixel by pixel in Lua (a fill of 4096x4096
#: took 18 s), and no pixel art is this large.
MAX_SIDE = 2048
#: What a sprite may hold: width x height x frames x layers, in cel pixels. The driver
#: holds every step to it and to MAX_SIDE (the same numbers in driver.lua).
MAX_CEL_PIXELS = MAX_SIDE * MAX_SIDE * 16
MAX_STEPS = 500
MAX_POINTS = 20_000
MAX_FRAMES = 1000

MODES = {"rgb": "rgb", "rgba": "rgb", "indexed": "indexed", "gray": "gray", "grayscale": "gray",
         "grey": "gray", "greyscale": "gray"}
DIRECTIONS = {
    "forward": "forward", "reverse": "reverse", "pingpong": "pingpong", "ping_pong": "pingpong",
    "ping-pong": "pingpong", "pingpong_reverse": "pingpong_reverse",
    "ping_pong_reverse": "pingpong_reverse", "ping-pong-reverse": "pingpong_reverse",
}
ANCHORS = (
    "center", "top", "bottom", "left", "right", "top-left", "top-right", "bottom-left",
    "bottom-right",
)

#: Other names models use for an op.
_OPS = {
    "rectangle": "rect", "box": "rect", "circle": "ellipse", "oval": "ellipse",
    "bucket": "fill", "flood": "fill", "flood_fill": "fill", "floodfill": "fill",
    "paint_bucket": "fill", "pixel": "pixels", "points": "pixels", "draw_pixels": "pixels",
    "dot": "pixels", "stamp": "paste", "rows": "paste", "draw_rows": "paste", "blit": "paste",
    "clear": "erase", "replace_color": "replace", "replace_colour": "replace",
    "recolor": "replace", "shift": "move", "translate": "move", "mirror": "flip",
    "add_layer": "layer", "new_layer": "layer", "set_layer": "layer",
    "delete_layer": "remove_layer", "add_frame": "frame", "new_frame": "frame",
    "duplicate_frame": "frame", "copy_frame": "frame", "delete_frame": "remove_frame",
    "set_duration": "duration", "frame_duration": "duration", "durations": "duration",
    "add_tag": "tag", "set_tag": "tag", "delete_tag": "remove_tag", "add_slice": "slice",
    "delete_slice": "remove_slice", "resize_canvas": "canvas", "canvas_size": "canvas",
    "resize": "scale", "sprite_size": "scale", "copy_cel": "copy", "set_palette": "palette",
    "mode": "color_mode", "colour_mode": "color_mode", "polyline": "line",
    "autocrop": "trim", "run": "command",
}
OPS = (
    "pixels", "line", "rect", "ellipse", "fill", "paste", "erase", "replace", "move", "flip",
    "outline", "copy", "layer", "remove_layer", "frame", "remove_frame", "duration", "tag",
    "remove_tag", "slice", "remove_slice", "canvas", "crop", "scale", "trim", "rotate",
    "color_mode", "palette", "command",
)
#: Other names for a field, by the name the driver reads.
_FIELDS = {
    "color": ("colour", "fill_color", "stroke"),
    "w": ("width",),
    "h": ("height",),
    "fill": ("filled",),
    "direction": ("orientation", "axis"),
    "rows": ("grid", "pixels_rows", "data"),
    "layer": ("layer_name",),
    "frame": ("frames", "frame_number", "frame_index"),
    "name": ("title",),
    "ms": ("duration", "milliseconds", "duration_ms"),
    "from": ("from_frame", "start", "from_color", "from_colour"),
    "to": ("to_frame", "end", "to_color", "to_colour"),
    "repeats": ("repeat",),
    "factor": ("scale", "times"),
    "copy": ("copy_of", "duplicate", "source"),
    "count": ("n", "times_"),
    "params": ("parameters", "args", "arguments"),
    "blend": ("blend_mode", "blendMode"),
    "visible": ("is_visible", "show"),
    "contiguous": ("connected",),
}

_RANGE = re.compile(r"^\s*(\d+)\s*(?:-|\.\.|to)\s*(\d+)\s*$")

#: The params of the commands that resize the sprite, held here to what the limits could
#: allow, so the driver works out the size they make from plain numbers. Aseprite reads
#: each name only as written here.
_SIZE_PARAMS = {
    "SpriteSize": {"width": "side", "height": "side", "scale": "scale", "scaleX": "scale",
                   "scaleY": "scale", "lockRatio": "flag"},
    "CanvasSize": {"left": "border", "top": "border", "right": "border", "bottom": "border",
                   "trimOutside": "flag"},
}


class JobError(ValueError):
    """Arguments that cannot become a job, with what to send."""


Palettes = Callable[[Any], list[list[int]]]
Locate = Callable[[str], str]


def _whole(value: Any, what: str, low: int | None = None, high: int | None = None) -> int:
    if isinstance(value, bool) or value is None:
        raise JobError(f"{what} is a whole number.")
    # NaN and infinity, which Python's JSON reads, are no whole number: refused below.
    if isinstance(value, float) and math.isfinite(value) and value == int(value):
        value = int(value)
    if isinstance(value, str) and re.fullmatch(r"\s*-?\d+\s*", value):
        value = int(value)
    if not isinstance(value, int):
        raise JobError(f"{what} is a whole number; got `{value}`.")
    if (low is not None and value < low) or (high is not None and value > high):
        span = f"{low} to {high}" if low is not None and high is not None else (
            f"at least {low}" if low is not None else f"at most {high}"
        )
        raise JobError(f"{what} is {span}; got {value}.")
    return value


def _flag(value: Any, what: str) -> bool:
    """True or false, also written as text. Anything else is refused: `bool("false")` is
    true."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise JobError(f"{what} is true or false; got `{value}`.")


def _scale(value: Any, what: str) -> int | float:
    """A resize's factor, also written as text. Past MAX_SIDE no side fits the limits."""
    if isinstance(value, str) and re.fullmatch(r"\s*\d+(\.\d+)?\s*", value):
        value = float(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= MAX_SIDE:
        raise JobError(
            f"{what} is a number above 0 and at most {MAX_SIDE}, e.g. 2 (twice the size) or "
            f"0.5; got `{value}`."
        )
    return value


def frames(value: Any, what: str) -> list[int] | str | None:
    """A step's `frame`: one, a list, a range like `2-4`, or `all`. A frame named twice
    is named once: the driver acts on each one it is given."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("all", "*", "every"):
            return "all"
        match = _RANGE.match(text)
        if match:
            first, last = int(match.group(1)), int(match.group(2))
            if first < 1 or last < first or last - first >= MAX_FRAMES:
                raise JobError(f"{what}: `{value}` is not a range of frames (the first is 1).")
            return list(range(first, last + 1))
        if re.fullmatch(r"\d+(\s*,\s*\d+)*", text):
            value = [int(part) for part in text.split(",")]
        else:
            raise JobError(f"{what} is a frame number (the first is 1), a list, `2-4` or `all`.")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = [value]
    if not isinstance(value, (list, tuple)) or not value:
        raise JobError(f"{what} is a frame number (the first is 1), a list, `2-4` or `all`.")
    return list(dict.fromkeys(_whole(item, what, 1, MAX_FRAMES * 10) for item in value))


def _point(value: Any, what: str) -> list[int]:
    if isinstance(value, Mapping) and "x" in value and "y" in value:
        value = [value["x"], value["y"]]
    if isinstance(value, str) and "," in value:
        value = [part.strip() for part in value.split(",")]
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise JobError(f"{what} is a point `[x, y]`.")
    # A box's x and y have no range; a point has one, so a line is walked from near the
    # canvas and not across billions of pixels (the driver caps it too).
    return [
        _whole(value[0], f"{what}: x", -MAX_SIDE, 2 * MAX_SIDE),
        _whole(value[1], f"{what}: y", -MAX_SIDE, 2 * MAX_SIDE),
    ]


def _points(value: Any, what: str) -> list[list[int]]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise JobError(f"{what} is a list of points `[[x, y], ...]`.") from None
    if not isinstance(value, (list, tuple)) or not value:
        raise JobError(f"{what} is a list of points `[[x, y], ...]`.")
    if len(value) == 2 and all(isinstance(part, (int, float)) for part in value):
        value = [value]
    if len(value) > MAX_POINTS:
        raise JobError(f"{what} has {len(value)} points; one step takes {MAX_POINTS}.")
    return [_point(item, what) for item in value]


def _colour(fields: Mapping[str, Any], key: str, what: str) -> dict[str, Any]:
    if fields.get(key) is None:
        raise JobError(f"{what} needs `{key}`. {grid.COLOUR_HELP}")
    try:
        return grid.colour(fields[key])
    except grid.GridError as exc:
        raise JobError(f"{what}: {exc}") from None


def _box(fields: Mapping[str, Any], what: str, *, required: bool = True) -> dict[str, int] | None:
    """`x, y, w, h`, also read from two corners."""
    if all(fields.get(key) is not None for key in ("x1", "y1", "x2", "y2")):
        ax, ay = _whole(fields["x1"], f"{what}: x1"), _whole(fields["y1"], f"{what}: y1")
        bx, by = _whole(fields["x2"], f"{what}: x2"), _whole(fields["y2"], f"{what}: y2")
        return {
            "x": min(ax, bx), "y": min(ay, by),
            "w": _whole(abs(bx - ax) + 1, f"{what}: w", 1, MAX_SIDE),
            "h": _whole(abs(by - ay) + 1, f"{what}: h", 1, MAX_SIDE),
        }
    if all(fields.get(key) is None for key in ("x", "y", "w", "h")) and not required:
        return None
    for key in ("x", "y", "w", "h"):
        if fields.get(key) is None:
            raise JobError(f"{what} needs `x`, `y`, `w` and `h` (its top-left corner and size).")
    return {
        "x": _whole(fields["x"], f"{what}: x"), "y": _whole(fields["y"], f"{what}: y"),
        "w": _whole(fields["w"], f"{what}: w", 1, MAX_SIDE),
        "h": _whole(fields["h"], f"{what}: h", 1, MAX_SIDE),
    }


def _name(fields: Mapping[str, Any], what: str, key: str = "name") -> str:
    value = fields.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > 120:
        raise JobError(f"{what} needs `{key}`, a short name.")
    return value.strip()


def _target(fields: Mapping[str, Any], what: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    layer = fields.get("layer")
    if layer is not None:
        if not isinstance(layer, str) or not layer.strip():
            raise JobError(f"{what}: `layer` is a layer's name.")
        out["layer"] = layer.strip()
    numbers = frames(fields.get("frame"), f"{what}: `frame`")
    if numbers is not None:
        out["frame"] = numbers
    return out


def _fields(raw: Mapping[str, Any]) -> dict[str, Any]:
    fields = dict(raw)
    for name, others in _FIELDS.items():
        for other in others:
            if name not in fields and other in fields:
                fields[name] = fields.pop(other)
    return fields


def _step(raw: Any, number: int, palette: Palettes, locate: Locate) -> list[dict[str, Any]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise JobError(f"op {number} is an object like {{\"op\": \"line\", ...}}.") from None
    if not isinstance(raw, Mapping):
        raise JobError(f"op {number} is an object like {{\"op\": \"line\", ...}}.")
    given = raw.get("op") or raw.get("type") or raw.get("action") or raw.get("tool")
    if not isinstance(given, str) or not given.strip():
        raise JobError(f"op {number} has no `op`. The ops are: {', '.join(OPS)}.")
    op = given.strip().lower().replace("-", "_")
    circle = op == "circle"
    duplicate = op in ("duplicate_frame", "copy_frame")
    op = _OPS.get(op, op)
    if op not in OPS:
        raise JobError(f"op {number}: there is no op `{given}`. The ops are: {', '.join(OPS)}.")
    what = f"op {number} ({op})"
    fields = _fields(raw)
    step: dict[str, Any] = {"op": op}

    if op == "pixels":
        step["color"] = _colour(fields, "color", what)
        if fields.get("points") is None and fields.get("x") is not None:
            step["points"] = [_point([fields["x"], fields.get("y")], what)]
        else:
            step["points"] = _points(fields.get("points"), f"{what}: `points`")
        return [step | _target(fields, what)]
    if op == "line":
        step["color"] = _colour(fields, "color", what)
        if fields.get("points") is not None:
            step["points"] = _points(fields["points"], f"{what}: `points`")
        elif all(fields.get(key) is not None for key in ("x1", "y1", "x2", "y2")):
            step["points"] = [
                _point([fields["x1"], fields["y1"]], what),
                _point([fields["x2"], fields["y2"]], what),
            ]
        elif fields.get("from") is not None and fields.get("to") is not None:
            step["points"] = [_point(fields["from"], f"{what}: `from`"),
                              _point(fields["to"], f"{what}: `to`")]
        else:
            raise JobError(
                f"{what} needs `points`, e.g. [[0, 0], [7, 7]] (more points make a path)."
            )
        return [step | _target(fields, what)]
    if op in ("rect", "ellipse"):
        step["color"] = _colour(fields, "color", what)
        if op == "ellipse" and fields.get("cx") is not None and fields.get("cy") is not None:
            cx, cy = _whole(fields["cx"], f"{what}: cx"), _whole(fields["cy"], f"{what}: cy")
            radius = fields.get("r", fields.get("radius"))
            rx = _whole(fields.get("rx", radius), f"{what}: the radius", 0, MAX_SIDE)
            ry = _whole(fields.get("ry", radius), f"{what}: the radius", 0, MAX_SIDE)
            step |= {"x": cx - rx, "y": cy - ry, "w": 2 * rx + 1, "h": 2 * ry + 1}
        else:
            if circle and fields.get("h") is None and fields.get("w") is not None:
                fields["h"] = fields["w"]
            step |= _box(fields, what) or {}
        step["fill"] = fields.get("fill") is not None and _flag(fields["fill"], f"{what}: `fill`")
        return [step | _target(fields, what)]
    if op == "fill":
        step["color"] = _colour(fields, "color", what)
        at = fields.get("at", fields.get("point"))
        if at is None and fields.get("x") is not None:
            at = [fields["x"], fields.get("y")]
        if at is None:
            raise JobError(f"{what} needs where to start: `x` and `y`.")
        step["x"], step["y"] = _point(at, what)
        contiguous = fields.get("contiguous")
        if contiguous is not None and not _flag(contiguous, f"{what}: `contiguous`"):
            step["contiguous"] = False
        return [step | _target(fields, what)]
    if op == "paste":
        try:
            step["rows"] = grid.clean_rows(fields.get("rows"), what)
        except grid.GridError as exc:
            raise JobError(str(exc)) from None
        step["x"] = _whole(fields.get("x", 0), f"{what}: x")
        step["y"] = _whole(fields.get("y", 0), f"{what}: y")
        if fields.get("erase") is not None and _flag(fields["erase"], f"{what}: `erase`"):
            step["erase"] = True
        return [step | _target(fields, what)]
    if op == "erase":
        step |= _box(fields, what, required=False) or {}
        return [step | _target(fields, what)]
    if op == "replace":
        step["from"] = _colour(fields, "from", what)
        step["to"] = _colour(fields, "to", what)
        return [step | _target(fields, what)]
    if op == "move":
        for key, short in (("dx", "x"), ("dy", "y")):
            step[key] = _whole(
                fields.get(key, fields.get(short, 0)), f"{what}: {key}", -MAX_SIDE, MAX_SIDE
            )
        return [step | _target(fields, what)]
    if op == "flip":
        direction = str(fields.get("direction") or "horizontal").strip().lower()
        if direction in ("h", "x", "horizontal", "horizontally"):
            step["direction"] = "horizontal"
        elif direction in ("v", "y", "vertical", "vertically"):
            step["direction"] = "vertical"
        else:
            raise JobError(f"{what}: `direction` is horizontal or vertical.")
        return [step | _target(fields, what)]
    if op == "outline":
        step["color"] = _colour(fields, "color", what)
        if fields.get("corners") is not None and _flag(fields["corners"], f"{what}: `corners`"):
            step["corners"] = True
        return [step | _target(fields, what)]
    if op == "copy":
        source = fields.get("from")
        origin: dict[str, Any] = {}
        if isinstance(source, Mapping):
            if source.get("layer") is not None:
                origin["layer"] = _name(source, f"{what}: `from`", "layer")
            if source.get("frame") is not None:
                origin["frame"] = _whole(source["frame"], f"{what}: `from.frame`", 1)
        elif source is not None:
            origin["frame"] = _whole(source, f"{what}: `from`", 1)
        if fields.get("from_layer") is not None:
            origin["layer"] = _name(fields, what, "from_layer")
        if "frame" not in origin:
            raise JobError(
                f"{what} needs the frame to copy from, e.g. "
                '{"op": "copy", "from": {"frame": 1}, "frame": 2}.'
            )
        step["from"] = origin
        return [step | _target(fields, what)]
    if op == "layer":
        step["name"] = _name(fields, what)
        if fields.get("rename") is not None:
            step["rename"] = _name(fields, what, "rename")
        if fields.get("opacity") is not None:
            step["opacity"] = _whole(fields["opacity"], f"{what}: `opacity`", 0, 255)
        if fields.get("visible") is not None:
            step["visible"] = _flag(fields["visible"], f"{what}: `visible`")
        if fields.get("blend") is not None:
            step["blend"] = str(fields["blend"]).strip().lower().replace(" ", "_").replace("-", "_")
        for key in ("group", "above", "below"):
            if fields.get(key) is not None:
                step[key] = str(fields[key]).strip()
        if fields.get("order") is not None:
            order = str(fields["order"]).strip().lower()
            if order not in ("top", "bottom"):
                raise JobError(
                    f"{what}: `order` is top or bottom (or name a layer in `above`/`below`)."
                )
            step["order"] = order
        if str(fields.get("kind") or "").strip().lower() == "group":
            step["kind"] = "group"
        return [step]
    if op in ("remove_layer", "remove_tag", "remove_slice"):
        step["name"] = _name(fields, what)
        return [step]
    if op == "frame":
        if duplicate:
            # A copy by its name: the frame to copy may come as `copy`, `frame` or `from`.
            source = next(
                (fields[key] for key in ("copy", "frame", "from") if fields.get(key) is not None),
                None,
            )
            if source is None:
                raise JobError(
                    f'op {number} ({given.strip()}) needs the frame to copy, e.g. {{"op": '
                    '"frame", "copy": 1} adds a copy of frame 1 right after it.'
                )
            fields["copy"] = source
        if fields.get("copy") is not None:
            step["copy"] = _whole(fields["copy"], f"{what}: `copy`", 1)
        if fields.get("at") is not None:
            step["at"] = _whole(fields["at"], f"{what}: `at`", 1)
        if fields.get("count") is not None:
            step["count"] = _whole(fields["count"], f"{what}: `count`", 1, MAX_FRAMES)
        return [step]
    if op == "remove_frame":
        numbers = frames(fields.get("frame"), f"{what}: `frame`")
        if numbers is None or numbers == "all":
            raise JobError(f"{what} needs `frame`, the frames to remove (a sprite keeps one).")
        step["frame"] = numbers
        return [step]
    if op == "duration":
        ms = fields.get("ms")
        if isinstance(ms, (list, tuple)):
            return [
                {
                    "op": "duration", "frame": [index],
                    "ms": _whole(value, f"{what}: `ms`", 1, 65_535),
                }
                for index, value in enumerate(ms, start=1)
            ]
        step["ms"] = _whole(ms, f"{what}: `ms` (milliseconds a frame)", 1, 65_535)
        numbers = frames(fields.get("frame"), f"{what}: `frame`")
        if numbers is not None:
            step["frame"] = numbers
        return [step]
    if op == "tag":
        step["name"] = _name(fields, what)
        for key in ("from", "to"):
            if fields.get(key) is not None:
                step[key] = _whole(fields[key], f"{what}: `{key}`", 1)
        if fields.get("direction") is not None:
            direction = DIRECTIONS.get(str(fields["direction"]).strip().lower())
            if direction is None:
                raise JobError(
                    f"{what}: `direction` is forward, reverse, pingpong or pingpong_reverse."
                )
            step["direction"] = direction
        if fields.get("repeats") is not None:
            step["repeats"] = _whole(fields["repeats"], f"{what}: `repeats`", 0, 65_535)
        if fields.get("color") is not None:
            step["color"] = _colour(fields, "color", what)
        return [step]
    if op == "slice":
        step["name"] = _name(fields, what)
        step |= _box(fields, what, required=False) or {}
        if fields.get("center") is not None:
            center = fields["center"]
            if not isinstance(center, (list, tuple)) or len(center) != 4:
                raise JobError(f"{what}: `center` is [x, y, w, h] inside the slice (9-slice).")
            step["center"] = [_whole(part, f"{what}: `center`") for part in center]
        if fields.get("pivot") is not None:
            step["pivot"] = _point(fields["pivot"], f"{what}: `pivot`")
        if fields.get("color") is not None:
            step["color"] = _colour(fields, "color", what)
        return [step]
    if op == "canvas":
        for key, short in (("width", "w"), ("height", "h")):
            value = fields.get(short, fields.get(key))
            if value is not None:
                step[key] = _whole(value, f"{what}: `{key}`", 1, MAX_SIDE)
        if "width" not in step and "height" not in step:
            raise JobError(f"{what} needs the new `width` and `height` of the canvas.")
        anchor = str(fields.get("anchor") or "center").strip().lower().replace("_", "-")
        if anchor not in ANCHORS:
            raise JobError(f"{what}: `anchor` is one of: {', '.join(ANCHORS)}.")
        step["anchor"] = anchor
        return [step]
    if op == "crop":
        return [step | (_box(fields, what) or {})]
    if op == "scale":
        factor = fields.get("factor")
        if factor is not None:
            number = isinstance(factor, (int, float)) and not isinstance(factor, bool)
            if not number or not 0 < factor <= 64:
                raise JobError(f"{what}: `factor` is a number, e.g. 2 (twice the size) or 0.5.")
            step["factor"] = factor
        else:
            width, height = fields.get("w"), fields.get("h")
            if width is None or height is None:
                raise JobError(f"{what} needs `factor`, or `width` and `height`.")
            step["width"] = _whole(width, f"{what}: `width`", 1, MAX_SIDE)
            step["height"] = _whole(height, f"{what}: `height`", 1, MAX_SIDE)
        return [step]
    if op == "trim":
        return [{"op": "command", "name": "AutocropSprite", "params": {}}]
    if op == "rotate":
        angle = _whole(fields.get("angle", fields.get("degrees", 90)), f"{what}: `angle`")
        if angle % 360 not in (90, 180, 270):
            raise JobError(
                f"{what}: `angle` is 90, 180 or 270 (clockwise); it turns the whole sprite."
            )
        return [{"op": "command", "name": "Rotate",
                 "params": {"target": "canvas", "angle": str(angle % 360)}}]
    if op == "color_mode":
        mode = MODES.get(str(fields.get("mode") or fields.get("to") or "").strip().lower())
        if mode is None:
            raise JobError(f"{what}: `mode` is rgb, indexed or gray.")
        step["mode"] = mode
        if fields.get("dithering") is not None:
            step["dithering"] = str(fields["dithering"]).strip().lower()
        return [step]
    if op == "palette":
        if fields.get("add") is not None:
            added = fields["add"]
            if isinstance(added, str):
                added = [added]
            step["add"] = palette(added)
        colours = fields.get("colors", fields.get("colours", fields.get("palette")))
        if colours is None and fields.get("name") is not None:
            colours = fields["name"]
        file = fields.get("file")
        if file is None and palettes.looks_like_file(colours):
            file, colours = colours, None
        if file is not None:
            step["load"] = locate(str(file))
        if colours is not None:
            step["colors"] = palette(colours)
        if not {"add", "colors", "load"} & step.keys():
            raise JobError(
                f"{what} needs `colors` (a palette's name or a list of `#rrggbb`: the whole "
                "palette), `file` (a palette or image file) or `add` (colours put after the "
                "ones there)."
            )
        return [step]
    # command
    asked = _name(fields, what)
    known = {name.lower(): name for name in OP_COMMANDS}
    if asked.lower() not in known:
        raise JobError(
            f"{what} does not run `{asked}`: it runs the commands that change the sprite and "
            "nothing else (help with the query `commands` lists them). Any other command "
            f"runs in a script where the program runs in a sandbox: "
            f"`app.command.{asked}{{ ui = false, ... }}` with action script."
        )
    step["name"] = known[asked.lower()]
    params = fields.get("params") or {}
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            raise JobError(f"{what}: `params` is an object of the command's parameters.") from None
    if not isinstance(params, Mapping):
        raise JobError(f"{what}: `params` is an object of the command's parameters.")
    sent: dict[str, Any] = {}
    for key, value in params.items():
        if str(key).lower() == "ui":
            # The driver gives every command `ui = false`: a run with no window has no
            # dialog to show, and in the person's window one would hold it.
            if value is not False:
                raise JobError(
                    f"{what}: `ui` is always false here: a command run as an op shows no "
                    "dialog. Leave `ui` out and give the command's parameters (help with "
                    f"the query `commands {step['name']}` lists them)."
                )
            continue
        if isinstance(value, str) and value.startswith("#"):
            try:
                value = grid.colour(value)
            except grid.GridError as exc:
                raise JobError(f"{what}: `{key}`: {exc}") from None
        elif not isinstance(value, (str, int, float, bool)):
            raise JobError(f"{what}: `{key}` is text, a number, true/false or a `#rrggbb` colour.")
        elif isinstance(value, float) and not math.isfinite(value):
            # JSON has no NaN or infinity: the driver's decoder fails on them.
            raise JobError(f"{what}: `{key}` is a number; got `{value}`.")
        sent[str(key)] = value
    for key, kind in _SIZE_PARAMS.get(step["name"], {}).items():
        if key in sent:
            label = f"{what}: `{key}`"
            if kind == "side":
                sent[key] = _whole(sent[key], label, 1, MAX_SIDE)
            elif kind == "border":
                sent[key] = _whole(sent[key], label, -MAX_SIDE, MAX_SIDE)
            elif kind == "scale":
                sent[key] = _scale(sent[key], label)
            else:
                sent[key] = _flag(sent[key], label)
    step["params"] = sent
    return [step | _target(fields, what)]


def steps(raw: Any, palette: Palettes, locate: Locate) -> list[dict[str, Any]]:
    """A call's `ops` as driver steps. ``palette`` turns a palette's name or a list into
    colours; ``locate`` turns a palette file's name into a path the program reads."""
    if raw is None:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise JobError("`ops` is a list of objects, each with an `op`.") from None
    if isinstance(raw, Mapping):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise JobError("`ops` is a list of objects, each with an `op`.")
    if len(raw) > MAX_STEPS:
        raise JobError(f"`ops` has {len(raw)} items; one call takes {MAX_STEPS}.")
    out: list[dict[str, Any]] = []
    for number, item in enumerate(raw, start=1):
        out += _step(item, number, palette, locate)
    return out


def cels(raw: Any, default_layer: str | None) -> list[dict[str, Any]]:
    """A call's `cels`, whole images as rows, as driver steps. A cel that names no layer
    uses the one before it."""
    if raw is None:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise JobError(
                "`cels` is a list of objects, each with `layer`, `frame` and `rows`."
            ) from None
    if isinstance(raw, Mapping):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise JobError("`cels` is a list of objects, each with `layer`, `frame` and `rows`.")
    out: list[dict[str, Any]] = []
    layer = default_layer
    for number, item in enumerate(raw, start=1):
        what = f"cel {number}"
        if not isinstance(item, Mapping):
            raise JobError(f"{what} is an object with `layer`, `frame` and `rows`.")
        fields = _fields(item)
        if fields.get("layer") is None and fields.get("name") is not None:
            fields["layer"] = fields["name"]
        if fields.get("layer") is not None:
            layer = _name(fields, what, "layer")
        step: dict[str, Any] = {"op": "cel"}
        if layer is not None:
            step["layer"] = layer
        step["frame"] = _whole(fields.get("frame", 1), f"{what}: `frame`", 1, MAX_FRAMES)
        try:
            step["rows"] = grid.clean_rows(fields.get("rows"), what)
        except grid.GridError as exc:
            raise JobError(str(exc)) from None
        step["x"] = _whole(fields.get("x", 0), f"{what}: x", 0, MAX_SIDE)
        step["y"] = _whole(fields.get("y", 0), f"{what}: y", 0, MAX_SIDE)
        out.append(step)
    return out


def size(arguments: Mapping[str, Any]) -> tuple[int, int] | None:
    """A new sprite's canvas, or None when the call gives none."""
    width, height = arguments.get("width"), arguments.get("height")
    if width is None and height is None:
        return None
    if width is None or height is None:
        raise JobError("A new sprite needs both `width` and `height`, in pixels.")
    return (
        _whole(width, "`width`", 1, MAX_SIDE),
        _whole(height, "`height`", 1, MAX_SIDE),
    )


def within(canvas: tuple[int, int], cel_steps: list[dict[str, Any]]) -> None:
    """A new sprite and the frames and layers its cels name, held to MAX_CEL_PIXELS
    before the program runs. The driver holds every step to the same number."""
    named = [step for step in cel_steps if step["op"] == "cel"]
    frames = max((step["frame"] for step in named), default=1)
    layers = len({step.get("layer") for step in named}) or 1
    total = canvas[0] * canvas[1] * frames * layers
    if total > MAX_CEL_PIXELS:
        raise JobError(
            f"The new sprite would be {canvas[0]}x{canvas[1]} with {frames} "
            f"frame{'' if frames == 1 else 's'} and {layers} layer{'' if layers == 1 else 's'}: "
            f"{total} cel pixels (width x height x frames x layers), and a sprite holds at "
            f"most {MAX_CEL_PIXELS}. Use a smaller canvas, or fewer frames or layers."
        )


def mode(arguments: Mapping[str, Any]) -> str:
    """A new sprite's colour mode. Not grayscale: its palette is the 256 greys, which
    rows of symbols cannot name, so a sprite is drawn in colour and converted after."""
    given = arguments.get("color_mode")
    if given in (None, ""):
        return "rgb"
    found = MODES.get(str(given).strip().lower())
    if found is None:
        raise JobError("`color_mode` is rgb or indexed.")
    if found == "gray":
        raise JobError(
            "A new sprite is rgb or indexed: a grayscale sprite has no palette for the rows' "
            "symbols. Draw it, then convert it at the end with "
            '{"op": "color_mode", "mode": "gray"}.'
        )
    return found
