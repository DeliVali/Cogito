"""An export as the options of Aseprite's own command line.

The CLI acts on its options in order (src/app/cli/cli_processor.cpp, read 2026-12-01):
the ones that change how a file is loaded go before the file, the rest after it, and the
target last. It counts frames from 0, where the tool and the program's window count
from 1.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import job

_FLAGS = {
    "trim": "--trim", "extrude": "--extrude", "split_tags": "--split-tags",
    "split_slices": "--split-slices", "ignore_empty": "--ignore-empty",
    "merge_duplicates": "--merge-duplicates", "power_of_two": "--power-of-two-size",
}
_VALUES = {
    "columns": "--sheet-columns", "rows": "--sheet-rows", "padding": "--shape-padding",
    "border_padding": "--border-padding", "inner_padding": "--inner-padding",
    "sheet_width": "--sheet-width", "sheet_height": "--sheet-height",
}
_SHEETS = ("horizontal", "vertical", "rows", "columns", "packed")
_OPTIONS = (
    *_FLAGS, *_VALUES, "sheet_type", "data_format", "split_layers", "all_layers",
    "filename_format", "tagname_format", "overwrite",
)
#: What the program puts a sprite's own names into: a tag, layer or slice called
#: `../../x` would otherwise carry a file out of the folder it was to land in.
PLACEHOLDERS = ("{tag}", "{innertag}", "{outertag}", "{layer}", "{group}", "{slice}")


def names_needed(targets: Mapping[str, Path], options: Mapping[str, Any]) -> bool:
    """Whether the program builds file names from the sprite's own names in this export."""
    if any(options.get(key) is True for key in ("split_layers", "split_tags", "split_slices")):
        return True
    return any(mark in str(target) for target in targets.values() for mark in PLACEHOLDERS)


def unsafe_name(name: str) -> bool:
    """Whether a tag's, layer's or slice's name would change where a file lands."""
    return "/" in name or "\\" in name or name in (".", "..") or "\x00" in name


def flags(
    arguments: Mapping[str, Any], options: Mapping[str, Any], *, sheet: bool
) -> tuple[list[str], list[str]]:
    """The CLI's options for an export: the ones that go before the file (they act on its
    loading) and the ones after it."""
    unknown = [name for name in options if name not in _OPTIONS]
    if unknown:
        raise job.JobError(
            f"`options` has no `{unknown[0]}`. It takes: {', '.join(_OPTIONS)}."
        )
    before: list[str] = []
    after: list[str] = []
    layer = arguments.get("layer")
    if isinstance(layer, str) and layer.strip():
        before += ["--layer", layer.strip()]
    if options.get("all_layers") is True:
        before.append("--all-layers")
    if options.get("split_layers") is True:
        before.append("--split-layers")
    tag = arguments.get("tag")
    if isinstance(tag, str) and tag.strip():
        after += ["--tag", tag.strip()]
    numbers = job.frames(arguments.get("frame"), "`frame`")
    if isinstance(numbers, list):
        if numbers != list(range(numbers[0], numbers[-1] + 1)):
            raise job.JobError("export takes one run of frames: a number or `2-4`.")
        # The CLI counts frames from 0.
        after += ["--frame-range", f"{numbers[0] - 1},{numbers[-1] - 1}"]
    scale = arguments.get("scale")
    if scale not in (None, "", 1):
        if isinstance(scale, bool) or not isinstance(scale, int) or not 1 <= scale <= 64:
            raise job.JobError("`scale` is a whole number from 1 to 64.")
        after += ["--scale", str(scale)]
    for name, flag in _FLAGS.items():
        if options.get(name) is True:
            after.append(flag)
    for name, flag in _VALUES.items():
        value = options.get(name)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise job.JobError(f"`options.{name}` is a whole number.")
        after += [flag, str(value)]
    kind = options.get("sheet_type")
    if kind is not None:
        if str(kind).lower() not in _SHEETS:
            raise job.JobError(f"`options.sheet_type` is one of: {', '.join(_SHEETS)}.")
        after += ["--sheet-type", str(kind).lower()]
    elif sheet and (options.get("columns") is not None):
        after += ["--sheet-type", "rows"]
    elif sheet and (options.get("rows") is not None):
        after += ["--sheet-type", "columns"]
    if sheet:
        fmt = str(options.get("data_format") or "json-array").lower()
        if fmt not in ("json-array", "json-hash"):
            raise job.JobError("`options.data_format` is json-array or json-hash.")
        after += ["--format", fmt, "--list-tags", "--list-layers", "--list-slices"]
    for name, flag in (
        ("filename_format", "--filename-format"), ("tagname_format", "--tagname-format"),
    ):
        value = options.get(name)
        if isinstance(value, str) and value.strip():
            # A name inside the JSON, never a path: the program would write there.
            if "/" in value or "\\" in value or ".." in value:
                raise job.JobError(
                    f"`options.{name}` names each frame inside the JSON; it is not a path. "
                    "Where the files go is `output` or `sheet`."
                )
            after += [flag, value.strip()]
    return before, after


def sheet_size(data: Path | None) -> tuple[int, int] | None:
    if data is None:
        return None
    try:
        size = json.loads(data.read_text("utf-8"))["meta"]["size"]
        return int(size["w"]), int(size["h"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
