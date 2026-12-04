"""`aseprite`: pixel art and sprite animation through the person's Aseprite.

The program does the work: every change runs inside `aseprite -b` through one Lua driver
(`driver.lua`), so a file is always one Aseprite wrote and reads back. The model's part is
what it can do without seeing: name pixels as rows of symbols (`grid`), name operations
(`job`), and look at what comes back, the rows again and an enlarged image (`preview`).

    write    create a sprite or change one: whole cels as rows, and ops in order
    read     the structure and the pixels of some frames, as rows and as an image
    export   png, gif, webp, a sprite sheet and its JSON, through the program's CLI
    script   Lua against the program's API, for everything else it does
    open     the program's window with the file, for the person
    help     the vocabulary: ops, palettes, export options, commands, API classes

In batch mode Aseprite gives every script full trust, so the program runs inside the
harness's sandbox where there is one (`guard.sandbox`): it can write one folder made for
the call and nothing else, with no network. The tool then moves what was written into the
project itself, each file recorded in the undo store first. It writes inside the project
folder only, and never under `.cogito`.

A sprite the person may have changed is read before it is changed: the tool remembers
what each file looked like when it last read or wrote it, and refuses once. What their
window saves for them before an export or a script is such a change, and the file as it
was is kept for undo before the window writes.

With Cogito's extension in the person's Aseprite (`live`), a sprite that is open in their
window is changed there: the same steps, as one action they can undo, saved by the
window. Everything else, and every script, still runs on the file.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from cogito.config import paths as app_paths
from cogito.provider.base import PayloadShape, Provenance, Reproducibility, Retention, ToolSpec
from cogito.tools import project_writes
from cogito.tools.base import ToolContext, ToolResult, parameters, result_image
from cogito.tools.project_files import resolve_path, unwritable_message
from cogito.tools.project_writes import stamp as _stamp

from . import export, grid, job, live, palettes, preview, program, reference, results

_ACTIONS = ("write", "read", "export", "script", "open", "help")
_SPRITES = (".aseprite", ".ase")
#: What Aseprite opens besides its own format (src/app/file, read 2026-12-01).
_READABLE = (
    *_SPRITES, ".png", ".gif", ".webp", ".jpg", ".jpeg", ".bmp", ".tga", ".pcx", ".ico", ".qoi",
    ".fli", ".flc", ".psd",
)
#: What it saves.
_WRITABLE = (
    *_SPRITES, ".png", ".gif", ".webp", ".jpg", ".jpeg", ".bmp", ".tga", ".pcx", ".ico", ".qoi",
    ".fli", ".flc", ".svg", ".css",
)
_ANIMATED = (".gif", ".webp", ".fli", ".flc", *_SPRITES)
#: Folders a script leaves no file in: git, CI and the editor run what is there.
_NOT_WRITTEN_IN = (".git", ".github", ".githooks", ".vscode")
#: What a windowless run keeps of the core's environment: where programs are found, the
#: display, the desktop's folders, the language, the temporary folder, and what Windows
#: needs to start a program. Its home is the stage.
_KEPT = (
    "PATH", "DISPLAY", "WAYLAND_DISPLAY", "LANG", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "WINDIR",
)
_KEPT_PREFIXES = ("XDG_", "LC_")
#: Frames shown in one result, as an image and as rows.
_MAX_FRAMES = 8
#: Commands that only move or crop pixels: a new sprite's palette stays as it was made.
_PALETTE_KEPT = frozenset({"AutocropSprite", "CanvasSize", "CropSprite", "Flip", "Rotate"})
_NOT_FINITE = "A number in the call is NaN or infinity; a number is a finite one."
_PRINTED = 6000

_DESCRIPTION = (
    "Make and edit pixel art and sprite animations with the person's Aseprite, as "
    ".aseprite files they open and keep editing. Pixels are text: one symbol a pixel, "
    "symbol n is palette entry n (0-9, a-z, A-Z) and `.` is transparent. Results show the "
    "sprite as rows and as an image.\n"
    "- write: create or change the sprite at `path`. With `width` and `height` it is a new "
    "sprite, with `palette` a palette's name (pico-8, db32, ...) or a list of #rrggbb. "
    "`cels` set what the canvas shows of a cel, each {layer, frame, rows}: rows are strings "
    'of equal length, e.g. ["..33..", ".3bb3.", "..33.."]; a layer or frame that does not '
    "exist is made. "
    "`ops` change what is there, in order: drawing (pixels, line, rect, ellipse, fill, "
    "paste, erase, replace, move, flip, outline, copy; each with `color`, `layer`, "
    "`frame`) and structure (layer, frame, duration, tag, slice, canvas, crop, scale, "
    "rotate, color_mode, palette, and command for the program's own filters). x grows to the right "
    "and y down from (0, 0) at the top left. What you do not name stays.\n"
    '  Animate by copying: {"op": "frame", "copy": 1} adds frame 2 as a copy of frame 1 and '
    "the ops after it draw on it, so move or redraw only what changes; "
    '{"op": "tag", "name": "walk", "from": 1, "to": 4} names a loop; '
    '{"op": "duration", "ms": 120} sets its speed.\n'
    "- read: the layers, frames, tags and palette, and the pixels of `frame` (a number, "
    "`2-4` or `all`) as rows, all layers together or one `layer`; `region` [x, y, w, h] "
    "for a part. Read before changing a sprite the person may have edited.\n"
    "- export: `output`, the format from its extension (png, gif, webp, ...), or `sheet` "
    "with `data` for a sprite sheet and its JSON; `scale`, `tag`, `layer`, `frame`, and "
    "`options` for the rest. Like script, it first has Aseprite's window save what the "
    "person left unsaved there.\n"
    "- script: `code`, Lua against Aseprite's API, for anything else the program does "
    "(tilemaps, selections, filters). `sprite` is the sprite at `path` and is saved after.\n"
    "- open: opens the file in Aseprite's window for the person.\n"
    "- help: with `query` ops, palettes, export, commands, script or api, the exact "
    "fields, names and options. Call it before an op, palette or command you are not "
    "sure of; it needs no `path`."
)

#: The sandbox's command prefix for folders the program may write and paths it must be
#: able to read (the ones the sandbox would otherwise hide).
Confine = Callable[[Sequence[Path], Sequence[Path]], list[str]]


@dataclass(frozen=True, slots=True)
class _Done:
    """One batch job, read back."""

    report: dict[str, Any]
    pixels: bytes
    output: str


class AsepriteTool:
    def __init__(
        self,
        *,
        runner: program.Runner = program.run,
        find: Callable[[], str] = program.find,
        confine: Confine | None | bool = True,
        undo: Any = None,
        data: Callable[[str], Path | None] = program.data_dir,
        user: Callable[[], Path | None] = palettes.user_folder,
        stages: Path | None = None,
        bridge: Callable[[], live.Bridge | None] | None = None,
    ) -> None:
        #: Injected so a test never starts Aseprite or depends on what is installed.
        self._runner = runner
        self._find = find
        #: The sandbox's command prefix for a set of writable folders. ``True`` asks the
        #: harness's own once, on first use; ``None`` runs the program unconfined.
        self._confine = confine
        #: The session's undo store (`guard.undo.UndoStore`), or None under a test.
        self._undo = undo
        self._data = data
        self._user = user
        #: Where each call's one writable folder is made. Not the system's temporary
        #: folder: the sandbox puts an empty one over it.
        self._stages = stages
        #: The core's end of the socket to the person's open window, or None where the
        #: extension is not installed. Asked for on every call: the person may install it
        #: mid-conversation. Asked once here so the core is listening before the first.
        self._bridge = bridge or (lambda: live.shared(live.state(self._user())))
        self._window()
        #: What each sprite looked like when this session last read or wrote it.
        self._seen: dict[Path, tuple[int, int]] = {}
        #: The same for a sprite last read or changed in the person's window while it had
        #: changes they had not saved: what was seen is not in the file, so only a change
        #: made in that window may go on it.
        self._seen_unsaved: dict[Path, tuple[int, int]] = {}
        self._presets: dict[str, palettes.Preset] | None = None
        self._commands: dict[str, reference.Command] | None = None
        self._api: dict[str, Any] | None = None
        self.spec = ToolSpec(
            name="aseprite",
            #: A file the person edits in another program between calls.
            provenance=Provenance(
                reproducibility=Reproducibility.MUTABLE,
                retention=Retention.EVIDENCE,
                shape=PayloadShape.COMPACT,
            ),
            description=_DESCRIPTION,
            parameters=parameters(
                {
                    "action": {"type": "string", "enum": list(_ACTIONS)},
                    "path": {
                        "type": "string",
                        "description": "The sprite, inside the project folder, ending in "
                        ".aseprite (e.g. `art/hero.aseprite`).",
                    },
                    "width": {"type": "integer", "description": "write: a new sprite's width."},
                    "height": {"type": "integer", "description": "write: a new sprite's height."},
                    "palette": {
                        "description": "write, with width and height: a palette's name or a "
                        "list of #rrggbb. DB32 when left out.",
                    },
                    "color_mode": {
                        "type": "string",
                        "enum": ["rgb", "indexed"],
                        "description": "write, a new sprite: rgb when left out. indexed puts "
                        "a transparent entry 0 first, so each colour is one symbol later, "
                        "when the palette (a name or a list, under 256 colours) starts with "
                        "a colour that is not transparent; a palette file is not shifted.",
                    },
                    "cels": {
                        "type": "array",
                        "description": "write: cels as rows; each replaces what the "
                        "canvas shows of its cel, and a part past the canvas stays.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "layer": {"type": "string"},
                                "frame": {"type": "integer", "description": "From 1."},
                                "rows": {"type": "array", "items": {"type": "string"}},
                                "x": {"type": "integer"},
                                "y": {"type": "integer"},
                            },
                            "required": ["rows"],
                            "additionalProperties": False,
                        },
                    },
                    "ops": {
                        "type": "array",
                        "description": "write: operations in order, each an object with "
                        "`op`; see help with the query `ops`.",
                        "items": {"type": "object"},
                    },
                    "source": {
                        "type": "string",
                        "description": "write: an image or sprite to start `path` from "
                        "(png, gif, another .aseprite).",
                    },
                    "frame": {
                        "description": "read, export: a frame number from 1, `2-4` or `all`.",
                    },
                    "layer": {"type": "string", "description": "read, export: one layer."},
                    "region": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "read: [x, y, w, h], a part of the canvas.",
                    },
                    "output": {"type": "string", "description": "export: the file to write."},
                    "sheet": {"type": "string", "description": "export: a sprite sheet image."},
                    "data": {"type": "string", "description": "export: the sheet's JSON file."},
                    "scale": {"type": "integer", "description": "export: enlarge by this."},
                    "tag": {"type": "string", "description": "export: only this animation."},
                    "options": {
                        "type": "object",
                        "description": "export: the rest; see help with the query `export`.",
                    },
                    "code": {"type": "string", "description": "script: the Lua to run."},
                    "query": {
                        "type": "string",
                        "description": "help: ops, palettes, export, commands, script or api, "
                        "and a word to look for.",
                    },
                    "open": {
                        "type": "boolean",
                        "description": "write: also open the sprite in Aseprite.",
                    },
                },
                required=("action",),
            ),
            aliases={
                "path": ("file", "file_path", "filename", "sprite"),
                "ops": ("operations", "steps", "draw"),
                "cels": ("images", "cells"),
                "color_mode": ("mode", "colour_mode"),
                "frame": ("frames",),
                "output": ("out", "export_path", "to"),
                "code": ("lua", "script"),
                "query": ("topic",),
                "scale": ("factor",),
                "source": ("from", "import"),
            },
            budget_tokens=3000,
            mutates=True,
            summary="make and edit pixel art and sprite animations in Aseprite",
        )

    # -- what the install has ---------------------------------------------------------

    def _known_presets(self) -> dict[str, palettes.Preset]:
        if self._presets is None:
            self._presets = palettes.presets(
                palettes.folders_of(self._data(self._find()), self._user())
            )
        return self._presets

    def _palette(self, value: Any) -> list[list[int]]:
        """A palette argument as colours; `job` asks for it for the palette op."""
        try:
            return palettes.from_argument(value, self._known_presets())[0]
        except palettes.PaletteError as exc:
            raise job.JobError(str(exc)) from None

    def _locate(self, context: ToolContext) -> Callable[[str], str]:
        """A palette file a call names, as a path the program can read."""

        def locate(raw: str) -> str:
            path = resolve_path(context.project_root, raw)
            if not path.is_file():
                raise job.JobError(f"The palette file {path} does not exist.")
            return str(path)

        return locate

    def _prefix(self, stage: _Stage, reads: Sequence[Path]) -> list[str]:
        """The sandbox's prefix for one run: the stage writable, and what the run reads
        made visible where the sandbox's empty `/tmp` would hide it."""
        if self._confine is True:
            self._confine = _harness_sandbox()
        if not self._confine:
            return []
        return list(self._confine([stage.root], _hidden(reads, stage.root)))

    def _stage(self) -> _Stage:
        base = self._stages
        if base is None:
            base = app_paths.ensure(app_paths.cache_dir() / "aseprite")
        return _Stage(base)

    def _window(self, *, jobs: bool = False) -> live.Bridge | None:
        """The person's open Aseprite, when its extension is connected. With ``jobs``,
        only when the extension is this Cogito's: one that runs an older extension
        (`live.outdated`) is sent no job, and is still asked what it has open, to save,
        to reload and to open, which every version answers the same way."""
        try:
            bridge = self._bridge()
        except OSError:
            return None
        if bridge is None or not bridge.connected or (jobs and live.outdated(bridge.hello)):
            return None
        return bridge

    def _old_window(self) -> str:
        """What to say when the connected window runs an older extension than this
        Cogito's, which is sent no job; "" otherwise."""
        try:
            bridge = self._bridge()
        except OSError:
            return ""
        if bridge is None or not bridge.connected or not live.outdated(bridge.hello):
            return ""
        update = (
            "call aseprite_connect to put the new one in (the person is asked), then tell "
            "them to restart Aseprite"
            if self._needs_extension() else
            "tell the person to restart Aseprite: the new one is already installed"
        )
        return (
            "The person's Aseprite window runs an older Cogito extension (version "
            f"{bridge.hello.get('version', 'unknown')}; this Cogito's is {live.VERSION}), so "
            "sprites are read and changed on disk, and the window shows a change only once "
            "it reloads the file, with no Ctrl+Z for it. To have them read and changed in "
            f"the window, {update}."
        )

    def _live(
        self, path: Path, spec: dict[str, Any], context: ToolContext, *, save: bool,
        nothing: str = "nothing was changed",
    ) -> _Done | ToolResult | None:
        """Run a job on the sprite in the person's window. None when it is not open
        there (or no window that takes jobs is connected): the caller works on the file.
        `nothing` is what a failed job is said to have left."""
        bridge = self._window(jobs=True)
        if bridge is None:
            return None
        try:
            answer = bridge.request(
                # The pixels in a binary message after the report: a window that is not
                # asked sends them as hex inside it, for a core before extension 5.
                {
                    "kind": "job", "file": str(path), "save": save, "job": spec,
                    "binary": True, "pixel_bytes": live.PIXEL_BYTES,
                },
                timeout=program.BATCH_SECONDS, cancelled=lambda: context.cancel.cancelled,
            )
        except ValueError:
            return ToolResult.error(_NOT_FINITE, "invalid_arguments")
        if answer is None:
            if not spec.get("steps"):
                return None
            # Sent, and no answer. The window was told not to start it, but it may have
            # been running it already.
            return ToolResult.error(
                "Aseprite's window did not answer (it was closed, or it is showing a "
                "dialog the person must answer). The change may or may not be there: "
                "read the sprite before changing it again.",
                "window_lost",
            )
        if answer.get("ran") is False:
            # Not started: the window was busy until its deadline.
            if not spec.get("steps"):
                return None
            return ToolResult.error(
                "Aseprite's window was busy with other work for longer than Cogito waits, "
                "so it did not start the change. Send "
                f"it again once the window is free.\n{nothing[:1].upper()}{nothing[1:]}.",
                "window_busy",
            )
        dropped = answer.pop("dropped", None)
        if dropped is not None:
            size = f"{dropped / (1024 * 1024):.0f} MiB"
            if not spec.get("steps") or "open" not in answer:
                return ToolResult.error(
                    f"Aseprite's window answered with {size}, more than one message from it "
                    "may carry, so the answer was not read. " + (
                        "Read fewer frames with `frame`, or a part with `region`."
                        if not spec.get("steps") else
                        "The change may or may not be there: read the sprite before "
                        "changing it again."
                    ),
                    "window_too_large",
                )
            answer.setdefault("notes", []).append(
                f"The window's pixels ({size}) were more than one message from it may carry "
                "and were not read: there is no image of the change."
            )
        if answer.get("open") is False:
            return None
        if not answer.get("ok"):
            where = f"op {answer['step']}: " if answer.get("step") else ""
            message = f"{where}{answer.get('error', 'the job failed')}"
            return ToolResult.error(
                f"{message[:1].upper()}{message[1:]}\n{nothing[:1].upper()}{nothing[1:]}.",
                "aseprite_failed" if answer.get("internal") else "invalid_arguments",
            )
        pixels = answer.pop("pixels", b"")
        return _Done(answer, pixels if isinstance(pixels, bytes) else b"", "")

    def _ask_window(self, kind: str, path: Path) -> dict[str, Any]:
        """One of the window's small requests (save, reload, open); {} with no window, and
        when the window did not start it before its deadline (`ran` false), as with no
        answer."""
        bridge = self._window()
        if bridge is None:
            return {}
        answer = bridge.request({"kind": kind, "file": str(path)}, timeout=30.0) or {}
        return {} if answer.get("ran") is False else answer

    def _unsaved(self, path: Path) -> bool | None:
        """Whether the window has this file open with work the person has not saved; None
        when it does not have it open, or there is no window."""
        bridge = self._window()
        if bridge is None:
            return None
        listed = bridge.request({"kind": "list"}, timeout=30.0) or {}
        mine = _spelled(path)
        here = [
            sprite for sprite in listed.get("sprites") or ()
            if isinstance(sprite, Mapping) and _spelled(sprite.get("file") or "") == mine
        ]
        return any(sprite.get("modified") for sprite in here) if here else None

    def _saved_first(self, path: Path, *, unsaved: Any = ...) -> tuple[str, bool]:
        """Have the window save what the person changed, before the file is worked on,
        with the file as it was kept for undo first. What it saved was not read in this
        conversation: the file then counts as unread, whatever its time and size say.
        Returns the note for the answer, and whether the window saved over the file:
        then no answer of the call may say that nothing was changed. `unsaved`, when
        given, is what `_unsaved` already answered for this call."""
        not_saved = (
            "The sprite is open in the person's Aseprite with unsaved changes the "
            "window could not save: the file on disk is older than what they see."
        )
        # Asked first, so the copy is made only when the window is about to write: one
        # for every call would fill the undo store with files nobody changed.
        if not (self._unsaved(path) if unsaved is ... else unsaved):
            return "", False
        try:
            entry = self._undo.preserve_overwrite(path) if self._undo is not None else None
        except OSError:
            # No copy, no save: what is on disk stays.
            return not_saved, False
        answer = self._ask_window("save", path)
        saved = bool(answer.get("saved")) and not answer.get("modified")
        if entry is not None:
            if saved:
                self._undo.note_written(entry.key, path)
            else:
                self._undo.discard(entry.key)
        if saved:
            self._seen.pop(path, None)
            self._seen_unsaved.pop(path, None)
            note = (
                "The sprite is open in the person's Aseprite with changes they had not "
                "saved: the window saved them first."
            )
            if entry is not None:
                note += f" The file as it was is kept: `cogito undo {entry.key}`."
            return note, True
        return (not_saved if answer.get("modified") else ""), False

    def _shown(self, path: Path) -> str:
        """Have the window show a file that changed on disk."""
        answer = self._ask_window("reload", path)
        # A window with an older extension reloads too; why it was not drawn on is said
        # with what it answered.
        old = self._old_window()
        if answer.get("reloaded"):
            return "The person's Aseprite window now shows it." + (f" {old}" if old else "")
        if answer.get("open"):
            return (
                "The person's Aseprite has this sprite open with unsaved changes, so it "
                "still shows the old one: tell them." + (f" {old}" if old else "")
            )
        return old

    def _confined(self) -> bool:
        if self._confine is True:
            self._confine = _harness_sandbox()
        return bool(self._confine)

    # -- the call ---------------------------------------------------------------------

    def run(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        action = str(arguments.get("action") or "").strip().lower()
        if action not in _ACTIONS:
            return ToolResult.error(
                f"`action` must be one of: {', '.join(_ACTIONS)}.", "invalid_arguments"
            )
        if action == "help":
            return self._help(arguments, context)
        binary = self._find()
        if not binary:
            return ToolResult.error(program.MISSING, "no_aseprite")
        raw = arguments.get("path")
        if not isinstance(raw, str) or not raw.strip():
            if action == "script":
                path = None
            else:
                return ToolResult.error(
                    "`path` is the sprite file, e.g. `art/hero.aseprite`.", "invalid_arguments"
                )
        else:
            path = _as_the_kernel_reads(resolve_path(context.project_root, raw))
        if context.cancel.cancelled:
            return ToolResult.error("Stopped before anything was done.", "cancelled")
        try:
            if action == "write":
                return self._write(binary, path, arguments, context)
            if action == "read":
                return self._read(binary, path, arguments, context)
            if action == "export":
                return self._export(binary, path, arguments, context)
            if action == "script":
                return self._script(binary, path, arguments, context)
            return self._open(binary, path)
        except (job.JobError, grid.GridError, palettes.PaletteError) as exc:
            return ToolResult.error(str(exc), "invalid_arguments")

    # -- write ------------------------------------------------------------------------

    def _write(
        self, binary: str, path: Path, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        if path.suffix.lower() not in _SPRITES:
            return ToolResult.error(
                f"`path` must end in .aseprite; got `{path.name}`. Write the sprite there "
                "and make a png, gif or sheet from it with action export.",
                "invalid_arguments",
            )
        if (refused := _outside(path, context.project_root)) is not None:
            return refused
        canvas = job.size(arguments)
        source = arguments.get("source")
        existed = path.is_file()
        sprite: dict[str, Any]
        legend_note = ""
        if isinstance(source, str) and source.strip():
            origin = resolve_path(context.project_root, source)
            if not origin.is_file():
                return ToolResult.error(
                    f"The source {origin} does not exist.", "not_found"
                )
            if origin.suffix.lower() not in _READABLE:
                return ToolResult.error(
                    f"Aseprite does not open `{origin.suffix}` files. It opens: "
                    f"{', '.join(_READABLE)}.",
                    "invalid_arguments",
                )
            sprite = {"open": str(origin), "shown": str(origin)}
            new = True
        elif canvas is not None:
            mode = job.mode(arguments)
            given = arguments.get("palette")
            colours: list[list[int]] | None = None
            palette_file = None
            if given in (None, ""):
                preset = self._known_presets().get(palettes.key(palettes.DEFAULT))
                colours = palettes.load_gpl(preset.path) if preset else None
                legend_note = "DB32, Aseprite's default" if preset else "Aseprite's default"
            elif palettes.looks_like_file(given):
                palette_file = self._locate(context)(given)
                legend_note = Path(palette_file).name
            else:
                colours, legend_note = palettes.from_argument(given, self._known_presets())
            first = _first_layer(arguments.get("cels"))
            sprite = {"new": {
                "width": canvas[0], "height": canvas[1], "mode": mode,
                **({"palette": colours} if colours else {}),
                **({"palette_file": palette_file} if palette_file else {}),
                "layer": first or "Layer 1",
            }}
            new = True
        else:
            if not existed:
                return ToolResult.error(
                    f"{path} does not exist yet. A new sprite needs `width` and `height` "
                    "(and `palette`), with its `cels`.",
                    "invalid_arguments",
                )
            sprite = {"open": str(path), "shown": str(path)}
            new = False
        default_layer = sprite["new"]["layer"] if "new" in sprite else None
        steps = job.cels(arguments.get("cels"), default_layer) + job.steps(
            arguments.get("ops"), self._palette, self._locate(context)
        )
        if "new" in sprite and canvas is not None:
            job.within(canvas, steps)
        if not new and not steps:
            return ToolResult.error(
                "Nothing to change: give `cels` or `ops`. For a new sprite give `width` "
                "and `height`.",
                "invalid_arguments",
            )
        # A window with an older extension is sent no job, so the change is made on the
        # file. What the person left unsaved there goes to disk first, before the check:
        # it is unread, as before a script.
        first, window_saved = (
            self._saved_first(path) if not new and self._old_window() else ("", False)
        )
        read = self._seen.get(path) == _stamp(path)
        if existed and not read and self._seen_unsaved.get(path) != _stamp(path):
            return ToolResult.error(
                f"{path} exists and was not read in this conversation, or it changed since "
                "(the person may have edited it in Aseprite). Call aseprite with action "
                "read first, then send the change again"
                + (" (with `width` and `height` it is replaced by a new sprite)." if new else ".")
                + (f"\n{first}" if first else ""),
                "unread_sprite",
            )
        # The file as the call found it: checked again before the result replaces it.
        started = _stamp(path)
        report = {"frames": "touched", "max": _MAX_FRAMES}
        done: _Done | ToolResult | None = None
        undo_key = None
        window = ""
        unsaved = False
        if not new and self._window(jobs=True) is not None:
            # Asked once, for both checks below.
            state = self._unsaved(path)
            # Seen only in the window, with changes the person had not saved: when it has
            # the sprite open with none and the file is as it was, they dropped them, and
            # it shows the file, which was not read. When it does not say (busy, or the
            # sprite is not open there), the change is not sent either.
            if not read and state is not True:
                return ToolResult.error(
                    f"{path} was last read in the person's Aseprite window with changes "
                    "they had not saved, and the window does not show them now (it has "
                    "none, does not have the sprite open, or did not answer): the file was "
                    "not read in this conversation. Call aseprite with action read first, "
                    "then send the change again.",
                    "unread_sprite",
                )
            # Open in the person's window: changed there, on what they have not saved
            # too, and saved by the window. Their unsaved work goes to disk first, so
            # what is kept for undo before the window is asked has it.
            first, window_saved = self._saved_first(path, unsaved=state)
            entry = self._undo.preserve_overwrite(path) if self._undo is not None else None
            done = self._live(
                path, {"steps": steps, "report": report}, context, save=True,
                nothing=(
                    "none of the call's changes were made" if window_saved
                    else "nothing was changed"
                ),
            )
            kept = isinstance(done, _Done) and not done.report.get("modified")
            # No answer, or one that could not be read: the window may have saved the
            # change, or save it later. What the file was stays kept, with no hash of
            # what came after it, which is not known.
            unknown = isinstance(done, ToolResult) and done.error_kind in (
                "window_lost", "window_too_large",
            )
            unsaved = isinstance(done, _Done) and not kept
            if entry is not None:
                if kept:
                    self._undo.note_written(entry.key, path)
                    undo_key = entry.key
                elif unknown:
                    done = ToolResult.error(
                        f"{done.content} The file as it was is kept: "
                        f"`cogito undo {entry.key}`.",
                        done.error_kind,
                    )
                else:
                    self._undo.discard(entry.key)
            if isinstance(done, ToolResult):
                return _after(done, first)
            if done is not None:
                window = (
                    "Drawn in the person's open Aseprite window, as one action they undo "
                    "with Ctrl+Z, and saved there."
                    if kept else
                    "Drawn in the person's open Aseprite window, which could not save it: "
                    "the file on disk has their work as the window saved it first, without "
                    "this change, until they save."
                    if window_saved else
                    "Drawn in the person's open Aseprite window, which could not save it: "
                    "the file on disk is as before until they save."
                )
        if done is None:
            # Last seen in the window with changes not saved, and now made on the file:
            # the sprite was closed there, or this is a new sprite over it.
            if existed and not read:
                return _after(ToolResult.error(
                    _read_in_window(
                        path, ", and this change is made on the file",
                        "Call aseprite with action read first, then send the change again"
                        + (" (with `width` and `height` it is replaced by a new sprite)."
                           if new else "."),
                    ),
                    "unread_sprite",
                ), first)
            # Also when the window saved the person's work and then no longer had the
            # sprite open: each answer from here still says what that save did.
            with self._stage() as stage:
                saved = stage.out / path.name
                done = self._job(binary, stage, {
                    "sprite": sprite, "steps": steps, "save": str(saved), "report": report,
                }, context, timeout=program.BATCH_SECONDS, reads=_reads(sprite, steps),
                    nothing=(
                        "none of the call's changes were made" if window_saved
                        else "nothing was saved"
                    ))
                if isinstance(done, ToolResult):
                    return _after(done, first)
                if not saved.is_file():
                    return _after(ToolResult.error(
                        f"Aseprite did not write {path.name}. Its output:\n"
                        f"{done.output or '(none)'}",
                        "aseprite_failed",
                    ), first)
                if (changed := _changed_since(path, started)) is not None:
                    return _after(changed, first)
                try:
                    undo_key = self._install(saved, path)
                except OSError as exc:
                    return _after(ToolResult.error(
                        unwritable_message(path, exc, nothing_changed=not window_saved),
                        "unwritable",
                    ), first)
            window = self._shown(path) if existed else ""
        self._note_seen(path, unsaved=unsaved)
        view = done.report["sprite"]
        lines = [f"{'Wrote' if new else 'Changed'} {path}: {results.summary(view)}."]
        lines += [note for note in (window, first) if note]
        if new and "new" in sprite:
            made = sprite["new"]
            colours = made.get("palette")
            shifted = made["mode"] == "indexed" and palettes.shifts(colours or [])
            # The name and the shift note are about the palette the sprite was made with,
            # so both are said only while the call changed it in no way but `palette` ops
            # that add colours after it (and the result still starts with its colours). A
            # command, a color_mode op, or a palette op that sets colours or loads a file
            # drops both, whatever palette it leaves: the result cannot tell a rewrite in
            # place (HueSaturation, `colors`) from a cut and an add, and a missing note is
            # better than a wrong one. The commands that only move or crop pixels (trim and
            # rotate are two of them) leave the palette as it was.
            kept = not any(
                step["op"] == "color_mode"
                or (step["op"] == "command" and step.get("name") not in _PALETTE_KEPT)
                or (step["op"] == "palette" and step.keys() - {"op", "add"})
                for step in steps
            )
            if kept and colours:
                start = ([[0, 0, 0, 0]] if shifted else []) + [list(c) for c in colours]
                kept = [list(c) for c in view["palette"][: len(start)]] == start
            # A palette given as colours is named by its count, which colours added later
            # make wrong.
            named = kept and not (
                re.fullmatch(r"\d+ colours", legend_note)
                and any(step["op"] == "palette" for step in steps)
            )
            lines.append(results.palette_line(view, legend_note if named else ""))
            if kept and shifted:
                lines.append(
                    "The transparent entry 0 was put before the palette's colours, so each "
                    "is one symbol later than its place in the palette (1 is "
                    f"{grid.hex_text(made['palette'][0])}); this call's rows were read that way."
                )
        lines += done.report.get("notes", [])
        background = results.background(done, view)
        lines += background
        lines += results.left_out(done.report)
        shown = results.frames(done, view)
        lines += results.facts_beside(
            background, preview.facts(shown, view["palette"], view["mode"], view["tags"])
        )
        drew = any(step["op"] != "cel" for step in steps)
        images = self._attach(lines, shown, context)
        if drew:
            lines += results.rows(done, view, legend="new" not in sprite)
        if undo_key:
            lines.append(f"Undo with `cogito undo {undo_key}`.")
        result = ToolResult(
            content="\n".join(lines),
            metadata={
                "created": new, "frames": len(view["frames"]), "layers": len(view["layers"]),
                **({"undo_key": undo_key} if undo_key else {}),
            },
            files_touched=(str(path),),
            images=images,
        )
        if arguments.get("open") is True:
            opened = self._open(binary, path)
            return ToolResult(
                content=f"{result.content}\n{opened.content}", metadata=result.metadata,
                files_touched=result.files_touched, images=result.images,
            )
        return result

    # -- read -------------------------------------------------------------------------

    def _read(
        self, binary: str, path: Path, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        if (missing := _readable(path)) is not None:
            return missing
        wanted = job.frames(arguments.get("frame"), "`frame`") or "all"
        report: dict[str, Any] = {"frames": wanted, "max": _MAX_FRAMES}
        layer = arguments.get("layer")
        if isinstance(layer, str) and layer.strip():
            report["layer"] = layer.strip()
        region = arguments.get("region")
        if region not in (None, "", []):
            if isinstance(region, str):
                try:
                    region = json.loads(region)
                except ValueError:
                    region = None
            if (
                not isinstance(region, (list, tuple)) or len(region) != 4
                or not all(isinstance(part, int) and not isinstance(part, bool) for part in region)
                or region[2] < 1 or region[3] < 1
            ):
                return ToolResult.error(
                    "`region` is [x, y, w, h] in canvas pixels, e.g. [0, 0, 32, 32].",
                    "invalid_arguments",
                )
            report["region"] = list(region)
        # Open in the person's window: read there, with what they have not saved yet.
        done = self._live(path, {"report": dict(report)}, context, save=False)
        if isinstance(done, ToolResult):
            return done
        window = ""
        unsaved = False
        if done is not None:
            unsaved = bool(done.report.get("modified"))
            window = "Read from the person's open Aseprite window" + (
                ", which has changes they have not saved." if unsaved else "."
            )
        else:
            with self._stage() as stage:
                done = self._job(binary, stage, {
                    "sprite": {"open": str(path), "shown": str(path)}, "report": report,
                }, context, timeout=program.BATCH_SECONDS, reads=[path])
            if isinstance(done, ToolResult):
                return done
            # A window that is sent no job is not read: what the person left unsaved
            # there is not in this.
            old = self._old_window()
            if old:
                window = (
                    "The person's Aseprite window has this sprite open with changes they "
                    "have not saved, which this read of the file does not show. "
                    if self._unsaved(path) else ""
                ) + old
        self._note_seen(path, unsaved=unsaved)
        view = done.report["sprite"]
        background = results.background(done, view)
        lines = [
            f"{path}: {results.summary(view)}.", *([window] if window else []),
            *results.structure(view), results.palette_line(view, ""), *background,
        ]
        shown = results.frames(done, view)
        lines += results.facts_beside(
            background, preview.facts(shown, view["palette"], view["mode"], view["tags"])
        )
        if done.report.get("skipped"):
            lines.append(
                f"{done.report['skipped']} more frame(s) were not sent: one result shows "
                f"{_MAX_FRAMES}. Read the others with `frame`."
            )
        lines += results.left_out(done.report)
        images = self._attach(lines, shown, context)
        lines += results.rows(done, view, legend=False, layer=report.get("layer"))
        return ToolResult(
            content="\n".join(lines),
            metadata={"frames": len(view["frames"]), "layers": len(view["layers"])},
            files_touched=(str(path),),
            images=images,
        )

    # -- export -----------------------------------------------------------------------

    def _export(
        self, binary: str, path: Path, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        if (missing := _readable(path)) is not None:
            return missing
        targets: dict[str, Path] = {}
        for name in ("output", "sheet", "data"):
            raw = arguments.get(name)
            if isinstance(raw, str) and raw.strip():
                target = resolve_path(context.project_root, raw)
                if (refused := _outside(target, context.project_root)) is not None:
                    return refused
                targets[name] = target
        if "output" not in targets and "sheet" not in targets:
            return ToolResult.error(
                "export needs `output` (a file such as `art/hero.gif`) or `sheet` (a sprite "
                "sheet image, with `data` for its JSON). See help with the query `export`.",
                "invalid_arguments",
            )
        if "output" in targets and "sheet" in targets:
            return ToolResult.error(
                "Give `output` or `sheet`, one in each call.", "invalid_arguments"
            )
        if "data" in targets and "sheet" not in targets:
            return ToolResult.error(
                "`data` is the JSON of a `sheet`; give `sheet` too.", "invalid_arguments"
            )
        main = targets.get("output") or targets["sheet"]
        if main.suffix.lower() not in _WRITABLE:
            return ToolResult.error(
                f"Aseprite does not save `{main.suffix or main.name}`. It saves: "
                f"{', '.join(_WRITABLE)}.",
                "invalid_arguments",
            )
        if "data" in targets and targets["data"].suffix.lower() != ".json":
            return ToolResult.error("`data` ends in .json.", "invalid_arguments")
        options = arguments.get("options") or {}
        if isinstance(options, str):
            try:
                options = json.loads(options)
            except ValueError:
                options = None
        if not isinstance(options, Mapping):
            return ToolResult.error(
                "`options` is an object; see help with the query `export`.", "invalid_arguments"
            )
        before, after = export.flags(arguments, options, sheet="sheet" in targets)
        first, window_saved = self._saved_first(path)
        if export.names_needed(targets, options):
            # The program puts the sprite's own names into file names: one with a `/` in
            # it would carry a file out of the folder asked for.
            with self._stage() as stage:
                looked = self._job(binary, stage, {
                    "sprite": {"open": str(path), "shown": str(path)},
                }, context, timeout=program.BATCH_SECONDS, reads=[path],
                    nothing="nothing was exported")
            if isinstance(looked, ToolResult):
                return _after(looked, first)
            view = looked.report["sprite"]
            named = [
                (kind, item["name"])
                for kind in ("tags", "layers", "slices") for item in view[kind]
            ]
            for kind, name in named:
                if export.unsafe_name(name):
                    return _after(ToolResult.error(
                        f"The {kind[:-1]} `{results.name(name)}` cannot be part of a file "
                        "name. Rename it first (action write), or export without splitting "
                        "by its name.",
                        "invalid_arguments",
                    ), first)
        with self._stage() as stage:
            staged = {name: stage.out / name / target.name for name, target in targets.items()}
            for target in staged.values():
                target.parent.mkdir(parents=True, exist_ok=True)
            if "sheet" in staged:
                tail = ["--sheet", str(staged["sheet"])]
                if "data" in staged:
                    tail += ["--data", str(staged["data"])]
            else:
                tail = ["--save-as", str(staged["output"])]
            argv = [
                *self._prefix(stage, [Path(context.project_root), path]),
                *program.batch(binary, *before, str(path), *after, *tail),
            ]
            ran = self._runner(
                argv, timeout=program.BATCH_SECONDS, cancel=context.cancel, env=stage.env()
            )
            if ran.status == -1:
                return _after(ToolResult.error("The export was stopped.", "cancelled"), first)
            if ran.status == -2:
                return _after(ToolResult.error(
                    f"Aseprite did not finish in {int(program.BATCH_SECONDS)} s and was stopped.",
                    "aseprite_timeout",
                ), first)
            written: list[tuple[Path, Path]] = []
            for name, target in targets.items():
                folder = stage.out / name
                for made in sorted(p for p in folder.rglob("*") if _plain_file(p)):
                    if made.stat().st_size > 0:
                        written.append((made, target.parent / made.relative_to(folder)))
            # The CLI exits 0 whatever happened, and leaves an empty JSON behind a sheet
            # it could not make: the picture itself must be there.
            main_folder = stage.out / ("sheet" if "sheet" in targets else "output")
            pictured = any(made.is_relative_to(main_folder) for made, _ in written)
            if not pictured or ran.status not in (0, None):
                return _after(ToolResult.error(
                    f"Aseprite wrote nothing (exit status {ran.status}). Its output:\n"
                    f"{ran.output or '(none)'}\nSee help with the query `export`.",
                    "export_failed",
                ), first)
            sheet_size = export.sheet_size(staged.get("data"))
            lines: list[str] = []
            touched: list[str] = []
            for _, destination in written:
                # A name the program built from a tag or a layer is checked like the one
                # the call gave: it lands in the project or nowhere, and replaces nothing
                # the conversation has not seen unless the call said so.
                refused = _outside(destination, context.project_root) or self._replaces(
                    destination, allowed=options.get("overwrite") is True
                )
                if refused is not None:
                    return _after(refused, first)
            keys: list[str] = []
            stopped = ""
            for index, (made, destination) in enumerate(written):
                try:
                    size = made.stat().st_size
                    key = self._install(made, destination)
                except OSError as exc:
                    if not touched:
                        return _after(ToolResult.error(
                            unwritable_message(
                                destination, exc, nothing_changed=not window_saved
                            ),
                            "unwritable",
                        ), first)
                    stopped = _stopped_at(destination, exc, len(written) - index - 1)
                    break
                self._note_seen(destination)
                touched.append(str(destination))
                if key:
                    keys.append(key)
                undo = f", undo `cogito undo {key}`" if key else ""
                lines.append(f"{destination} ({size:,} bytes){undo}")
        head = f"Exported {len(lines)} file{'s' if len(lines) != 1 else ''} from {path}"
        if sheet_size:
            head += f" (the sheet is {sheet_size[0]}x{sheet_size[1]})"
        shown = lines[:20] + ([f"... and {len(lines) - 20} more"] if len(lines) > 20 else [])
        note = ""
        if (
            "output" in targets and len(lines) > 1 and main.suffix.lower() not in _ANIMATED
            and "{" not in main.name
        ):
            note = (
                f"\n{main.suffix} holds one picture, so each frame is its own file. For one "
                "file give `frame`, a gif, or `sheet`."
            )
        if first:
            note += f"\n{first}"
        if stopped:
            note += f"\n{stopped}"
        return ToolResult(
            content=f"{head}:\n" + "\n".join(f"- {line}" for line in shown) + note,
            metadata={"files": len(lines), **({"undo_keys": keys} if keys else {})},
            files_touched=tuple(touched),
            is_error=bool(stopped), error_kind="unwritable" if stopped else "",
        )

    # -- script -----------------------------------------------------------------------

    def _script(
        self, binary: str, path: Path | None, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        code = arguments.get("code")
        if not isinstance(code, str) or not code.strip():
            return ToolResult.error(
                "script needs `code`, the Lua to run. See help with the query `script`.",
                "invalid_arguments",
            )
        project = Path(context.project_root)
        #: Whether the sprite the script worked on is saved back to `path`.
        keeps = path is not None and path.suffix.lower() in _SPRITES
        if path is not None:
            if not keeps and (missing := _readable(path)) is not None:
                return missing
            if keeps and (refused := _outside(path, project)) is not None:
                return refused
        first, window_saved = "", False
        if path is not None and path.is_file():
            # Before the check, not after: what the window saves here is unread, and the
            # script must not run on it.
            first, window_saved = self._saved_first(path)
            if keeps and self._seen.get(path) != _stamp(path):
                again = "Call aseprite with action read first, then run the script again."
                return ToolResult.error(
                    (
                        _read_in_window(path, ", and a script runs on the file", again)
                        if self._seen_unsaved.get(path) == _stamp(path) else
                        f"{path} exists and was not read in this conversation, or it "
                        "changed since (the person may have edited it in Aseprite). " + again
                    )
                    + (f"\n{first}" if first else ""),
                    "unread_sprite",
                )
        # The sprite as the call found it: checked again before the result replaces it.
        started = _stamp(path) if keeps and path is not None else None
        with self._stage() as stage:
            files = stage.root / "files"
            files.mkdir()
            spec: dict[str, Any] = {
                "script": {
                    "code": code, "out": str(files), "project": str(project),
                    "harden": not self._confined(), "stage": str(stage.root),
                },
                "report": {"frames": "touched", "max": _MAX_FRAMES},
            }
            saved = None
            if path is not None:
                if keeps:
                    saved = stage.out / path.name
                    spec["save"] = str(saved)
                if path.is_file():
                    spec["sprite"] = {"open": str(path), "shown": str(path)}
            done = self._job(
                binary, stage, spec, context, timeout=program.SCRIPT_SECONDS,
                reads=[path] if path is not None else [],
                nothing=(
                    "nothing the script made was kept" if window_saved
                    else "nothing was saved"
                ),
            )
            if isinstance(done, ToolResult):
                return _after(done, first)
            lines: list[str] = []
            touched: list[str] = []
            undo_key = None
            view = done.report.get("sprite")
            folder = path.parent if keeps and path is not None else project
            extra = [
                (made, folder / made.relative_to(files))
                for made in sorted(p for p in files.rglob("*") if _plain_file(p))
            ]
            for _, destination in extra:
                refused = (
                    _outside(destination, project) or _not_kept(destination, project)
                    or self._replaces(destination)
                )
                if refused is not None:
                    return _after(ToolResult.error(
                        f"{refused.content}\nNothing the script made was kept.", refused.error_kind
                    ), first)
            if path is not None and saved is not None and saved.is_file() and (
                (changed := _changed_since(path, started)) is not None
            ):
                return ToolResult.error(
                    f"{changed.content}\nNothing the script made was kept.", changed.error_kind
                )
            if path is not None and saved is not None and saved.is_file():
                try:
                    undo_key = self._install(saved, path)
                except OSError as exc:
                    return ToolResult.error(
                        f"{unwritable_message(path, exc)}\nNothing the script made was kept.",
                        "unwritable",
                    )
                self._note_seen(path)
                touched.append(str(path))
                lines.append(f"Ran the script and saved {path}: {results.summary(view)}.")
                lines += [note for note in (first, self._shown(path)) if note]
            else:
                lines.append(
                    "Ran the script. It had no sprite to save." if view is None else
                    "Ran the script. The sprite it worked on was not saved: give a "
                    "`path` ending in .aseprite to keep it."
                )
                # A file that is not a sprite (a png) the window saved before the script.
                lines += [first] if first else []
            # Each file on its own: one that cannot be written leaves what is in place
            # already named, with its undo key, so the script is not run twice on it.
            stopped = ""
            keys: list[str] = []
            for index, (made, destination) in enumerate(extra):
                try:
                    size = made.stat().st_size
                    key = self._install(made, destination)
                except OSError as exc:
                    stopped = _stopped_at(destination, exc, len(extra) - index - 1)
                    if undo_key:
                        stopped += (
                            f"\n{path} is saved with the script's change: read it before "
                            "running the script again."
                        )
                    break
                self._note_seen(destination)
                touched.append(str(destination))
                if key:
                    keys.append(key)
                undo = f", undo `cogito undo {key}`" if key else ""
                lines.append(f"The script wrote {destination} ({size:,} bytes){undo}.")
            if stopped:
                lines.append(stopped)
        printed = (done.report.get("prints") or "").strip()
        if printed:
            if len(printed) > _PRINTED:
                printed = printed[:_PRINTED] + f"\n... ({len(printed) - _PRINTED} more characters)"
            lines.append(f"It printed:\n{printed}")
        images: tuple = ()
        if view is not None:
            lines += done.report.get("notes", [])
            lines += results.left_out(done.report)
            shown = results.frames(done, view)
            lines += preview.facts(shown, view["palette"], view["mode"], view["tags"])
            images = self._attach(lines, shown, context)
        if undo_key:
            # With the other files' keys on their lines, this one is said to be the sprite's.
            lines.append(f"Undo {f'{path} ' if keys else ''}with `cogito undo {undo_key}`.")
        return ToolResult(
            content="\n".join(lines), files_touched=tuple(touched), images=images,
            metadata={
                "files": len(touched), **({"undo_key": undo_key} if undo_key else {}),
                **({"undo_keys": keys} if keys else {}),
            },
            is_error=bool(stopped), error_kind="unwritable" if stopped else "",
        )

    # -- open -------------------------------------------------------------------------

    def _open(self, binary: str, path: Path) -> ToolResult:
        if not path.is_file():
            return ToolResult.error(
                f"{path} does not exist. Create it with action write.", "not_found"
            )
        if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")) and (
            sys.platform.startswith("linux")
        ):
            return ToolResult.error(
                f"There is no desktop session to open Aseprite in. The sprite is at {path}; "
                "the person can open it themselves.",
                "no_desktop",
            )
        old = self._old_window()
        answer = self._ask_window("open", path)
        if answer.get("open"):
            return ToolResult(content=f"The person's Aseprite window now shows {path}. " + (
                old or "A change you write while it is open there is drawn in the window "
                "and saved; what they change, a read shows."
            ))
        if self._window() is not None:
            # Another Aseprite would load the same extension, dial the core and take it
            # from the person's window, which then stays off until they restart it.
            said = (
                f"The person's Aseprite window was asked to open {path} and opened no "
                "sprite from it: Aseprite may not read that file."
                if answer else
                f"The person's Aseprite window did not answer when asked to open {path} "
                "(it may be showing a dialog the person must answer)."
            )
            return ToolResult.error(
                f"{said} Another Aseprite was not started beside it.", "open_failed"
            )
        ran = self._runner(program.window(binary, path), timeout=program.OPEN_WAIT, detach=True)
        if ran.status not in (None, 0):
            return ToolResult.error(
                f"Aseprite closed at once (exit status {ran.status}). Its output:\n"
                f"{ran.output or '(none)'}",
                "open_failed",
            )
        return ToolResult(
            content=(
                f"Aseprite is opening {path} for the person. What they change and save there "
                "is in the file: read it (action read) before you change it again. A change "
                "you write after this shows there once they reopen the file."
                + self._connect_hint()
            )
        )

    # -- help -------------------------------------------------------------------------

    def _help(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        query = arguments.get("query")
        query = query.strip() if isinstance(query, str) else ""
        words = query.lower().split()
        topic = words[0] if words else ""
        topic = {"op": "ops", "palette": "palettes", "command": "commands", "scripts": "script",
                 "exports": "export", "lua": "script"}.get(topic, topic)
        rest = " ".join(query.split()[1:])
        if topic not in reference.TOPICS:
            return self._overview(topic)
        if topic == "ops":
            return ToolResult(content=reference.OPS)
        if topic == "export":
            return ToolResult(content=reference.EXPORT)
        if topic == "script":
            return ToolResult(content=reference.SCRIPT)
        if topic == "palettes":
            known = self._known_presets()
            if rest:
                try:
                    colours, name = palettes.from_argument(rest, known)
                except palettes.PaletteError as exc:
                    return ToolResult.error(str(exc), "not_found")
                return ToolResult(content=palettes.describe(name, colours))
            return ToolResult(content=(
                f"{palettes.listing(known)}\nGive one by name as `palette` when creating a "
                "sprite (DB32 when left out), or as "
                '{"op": "palette", "colors": NAME}. `palettes NAME` shows its colours and '
                "their symbols. A palette can also be a list of #rrggbb."
            ))
        if topic == "commands":
            if self._commands is None:
                self._commands = reference.commands(self._data(self._find()))
            return ToolResult(content=reference.commands_text(self._commands, rest))
        if topic == "api":
            binary = self._find()
            if not binary:
                return ToolResult.error(program.MISSING, "no_aseprite")
            if self._api is None:
                with self._stage() as stage:
                    done = self._job(binary, stage, {"introspect": True}, context,
                                     timeout=program.BATCH_SECONDS)
                if isinstance(done, ToolResult):
                    return done
                self._api = done.report.get("api") or {}
            return ToolResult(content=reference.api_text(self._api, rest))
        return self._overview(topic)

    def _overview(self, topic: str) -> ToolResult:
        """The topics, after a word that is none of them, with the state of the window."""
        found = f"There is no help topic `{topic}`. " if topic else ""
        bridge = self._window(jobs=True)
        old = "" if bridge is not None else self._old_window()
        window = (
            f"\nThe person's Aseprite window is connected (Aseprite "
            f"{bridge.hello.get('aseprite', '?')}): a sprite open there is changed and read in "
            "the window."
            if bridge is not None else
            f"\n{old}" if old else
            "\nNo Aseprite window is connected: sprites are changed on disk."
            + self._connect_hint()
        )
        return ToolResult(content=found + reference.OVERVIEW + window)

    # -- running the program ----------------------------------------------------------

    def _job(
        self, binary: str, stage: _Stage, spec: dict[str, Any], context: ToolContext,
        *, timeout: float, reads: Sequence[Path] = (), nothing: str = "nothing was saved",
    ) -> _Done | ToolResult:
        """Run one job through the driver and read its report. `nothing` is what a job
        that failed or was stopped is said to have left."""
        result, pixels = stage.root / "result.json", stage.root / "pixels.bin"
        spec = {**spec, "result": str(result), "pixels": str(pixels)}
        described = stage.root / "job.json"
        try:
            described.write_text(json.dumps(spec, allow_nan=False), encoding="utf-8")
        except ValueError:
            return ToolResult.error(_NOT_FINITE, "invalid_arguments")
        driver = stage.root / "driver.lua"
        shutil.copyfile(Path(__file__).with_name("driver.lua"), driver)
        argv = [
            *self._prefix(stage, [Path(context.project_root), *reads]),
            *program.batch(
                binary, "--script-param", f"cogito_job={described}", "--script", str(driver)
            ),
        ]
        ran = self._runner(argv, timeout=timeout, cancel=context.cancel, env=stage.env())
        if ran.status == -1:
            return ToolResult.error(f"Stopped: {nothing}.", "cancelled")
        if ran.status == -2:
            return ToolResult.error(
                f"Aseprite did not finish in {int(timeout)} s and was stopped; {nothing}. "
                "A script that loops, or a very large sprite, does that.",
                "aseprite_timeout",
            )
        if ran.status == 127:
            return ToolResult.error(
                f"Aseprite could not be started: {ran.output}", "aseprite_failed"
            )
        try:
            report = json.loads(result.read_text("utf-8"))
        except (OSError, ValueError):
            return ToolResult.error(
                f"Aseprite ended without a result (exit status {ran.status}). Its output:\n"
                f"{ran.output or '(none)'}",
                "aseprite_failed",
            )
        if not report.get("ok"):
            where = f"op {report['step']}: " if report.get("step") else ""
            message = f"{where}{report.get('error', 'the job failed')}"
            message = message[:1].upper() + message[1:]
            printed = (report.get("prints") or "").strip()
            if printed:
                message += f"\nBefore that it printed:\n{printed[:_PRINTED]}"
            return ToolResult.error(
                f"{message}\n{nothing[:1].upper()}{nothing[1:]}.",
                "aseprite_failed" if report.get("internal") else "invalid_arguments",
            )
        try:
            blob = pixels.read_bytes()
        except OSError:
            blob = b""
        return _Done(report, blob, ran.output)

    def _install(self, made: Path, destination: Path) -> str | None:
        """Put a file the program wrote in its place, kept for undo first. Returns the
        undo key, or None with no undo store."""
        destination.parent.mkdir(parents=True, exist_ok=True)
        entry = None
        if self._undo is not None and destination.exists():
            entry = self._undo.preserve_overwrite(destination)
        # Made new under a name nobody could have put a link at, and never through one:
        # `shutil.copyfile` onto a planted `.NAME.cogito-tmp` link wrote wherever it led.
        scratch = destination.with_name(
            f".{destination.name}.{secrets.token_hex(6)}.cogito-tmp"
        )
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            with open(made, "rb") as source, os.fdopen(os.open(scratch, flags, 0o644), "wb") as out:
                shutil.copyfileobj(source, out)
            os.replace(scratch, destination)
        except OSError:
            scratch.unlink(missing_ok=True)
            if entry is not None:
                self._undo.discard(entry.key)
            raise
        if self._undo is None:
            return None
        if entry is None:
            entry = self._undo.preserve_create(destination)
        self._undo.note_written(entry.key, destination)
        return entry.key

    def _replaces(self, destination: Path, *, allowed: bool = False) -> ToolResult | None:
        """A refusal when installing at ``destination`` would replace a file this
        conversation neither read nor wrote: a sprite always, any other file unless the
        call said to (``allowed``)."""
        if not destination.exists() or self._seen.get(destination) == _stamp(destination):
            return None
        if destination.suffix.lower() in _SPRITES:
            then = "Call aseprite with action read on it first, or write to another name."
            return ToolResult.error(
                _read_in_window(destination, "", then)
                if self._seen_unsaved.get(destination) == _stamp(destination) else
                f"{destination} exists and was not read in this conversation, or it changed "
                "since (the person may have edited it in Aseprite). " + then,
                "unread_sprite",
            )
        if allowed:
            return None
        return ToolResult.error(
            f"{destination} exists and this conversation did not write it. Choose another "
            'name, or say it may be replaced: `"options": {"overwrite": true}` (what was '
            "there is kept for undo).",
            "would_replace",
        )

    def _attach(
        self, lines: list[str], frames: Sequence[preview.Frame], context: ToolContext
    ) -> tuple:
        """The frames as one image on the result, with its marker among the lines."""
        if not frames:
            return ()
        try:
            data = preview.sheet(frames)
        except Exception:  # noqa: BLE001 - a picture that cannot be drawn never fails a write
            return ()
        numbers = [frame.number for frame in frames]
        name = f"frame {numbers[0]}" if len(numbers) == 1 else f"frames {results.span(numbers)}"
        block, marker = result_image(context.artifacts, data, name=name)
        lines.append(marker)
        return (block,) if block is not None else ()

    def _connect_hint(self) -> str:
        """What to say when no window is connected: one this core replaced stays off, or
        the extension is missing or older in the person's Aseprite."""
        left_off = ""
        try:
            bridge = self._bridge()
            if getattr(bridge, "replaced", False) and not bridge.connected:
                left_off = (
                    " A window that another one replaced stays off until Aseprite is "
                    "restarted."
                )
        except OSError:
            pass
        if not self._needs_extension():
            return left_off
        return (
            " To have changes show in their window as you make them, call "
            "aseprite_connect once (the person is asked)." + left_off
        )

    def _needs_extension(self) -> bool:
        """Whether this Cogito's extension is missing from the person's Aseprite, or an
        older one is there: what aseprite_connect puts right."""
        installed = live.state(self._user())
        return installed is None or installed.version < live.VERSION

    def _note_seen(self, path: Path, *, unsaved: bool = False) -> None:
        """Note that the model saw ``path`` as it is now: the file, or with ``unsaved``
        the person's window with changes they had not saved, which is not the file."""
        stamp = _stamp(path)
        if stamp is None:
            return
        self._seen.pop(path, None)
        self._seen_unsaved.pop(path, None)
        (self._seen_unsaved if unsaved else self._seen)[path] = stamp


# -- arguments ------------------------------------------------------------------------


def _first_layer(raw: Any) -> str | None:
    """The layer the first cel names: a new sprite's own first layer takes that name."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if isinstance(raw, Mapping):
        raw = [raw]
    if isinstance(raw, (list, tuple)) and raw and isinstance(raw[0], Mapping):
        name = raw[0].get("layer") or raw[0].get("layer_name") or raw[0].get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


# -- files ----------------------------------------------------------------------------


class _Stage:
    """The one folder the program may write during a call, removed after it."""

    def __init__(self, base: Path) -> None:
        self._base = base

    def __enter__(self) -> _Stage:
        self.root = Path(tempfile.mkdtemp(prefix="job-", dir=self._base)).resolve()
        self.out = self.root / "out"
        self.out.mkdir()
        (self.root / "config").mkdir()
        return self

    def env(self) -> dict[str, str]:
        """The environment of a windowless run: a config folder of its own, in the
        stage. Aseprite makes its config folder when there is none, which the sandbox
        refuses (it then aborts: seen in the app on a machine where the window had never
        been opened), and the person's own would load their extensions, Cogito's bridge
        among them, into a run that has no window.

        Of the core's own environment it keeps only what a program needs to start and
        draw (`_KEPT`): the rest may hold keys and tokens, and a script can print it."""
        kept = {
            name: value for name, value in os.environ.items()
            if name in _KEPT or name.startswith(_KEPT_PREFIXES)
        }
        return {**kept, "HOME": str(self.root), "ASEPRITE_USER_FOLDER": str(self.root / "config")}

    def __exit__(self, *exc: object) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def _harness_sandbox() -> Confine | None:
    """The harness's bubblewrap prefix, or None where there is none (not Linux, no
    bwrap, no user namespaces)."""
    if not sys.platform.startswith("linux"):
        return None
    from cogito.guard import sandbox

    if not sandbox.available()[0]:
        return None
    return lambda writable, readable: sandbox.prefix(
        writable=list(writable), read_only=list(readable)
    )


def _hidden(reads: Sequence[Path], stage: Path) -> list[Path]:
    """The paths a run reads that the sandbox's empty `/tmp` would hide, to be bound back
    read-only. One above the stage is left out: bound last, it would cover the stage."""
    out: list[Path] = []
    for path in reads:
        try:
            resolved = Path(path).resolve()
        except OSError:
            continue
        if not resolved.exists() or resolved == stage or resolved in stage.parents:
            continue
        if Path("/tmp") in resolved.parents and resolved not in out:
            out.append(resolved)
    return out


def _reads(sprite: Mapping[str, Any], steps: Sequence[Mapping[str, Any]]) -> list[Path]:
    """The files a job names for the program to read."""
    found = [Path(sprite["open"])] if sprite.get("open") else []
    new = sprite.get("new") or {}
    if new.get("palette_file"):
        found.append(Path(new["palette_file"]))
    found += [Path(step["load"]) for step in steps if step.get("load")]
    return found


def _plain_file(path: Path) -> bool:
    """A file the program wrote, not a link it left: a link would be copied from wherever
    it leads."""
    return path.is_file() and not path.is_symlink()


def _readable(path: Path) -> ToolResult | None:
    if not path.is_file():
        return ToolResult.error(
            f"{path} does not exist. Create it with action write.", "not_found"
        )
    if path.suffix.lower() not in _READABLE:
        return ToolResult.error(
            f"Aseprite does not open `{path.suffix}` files. It opens: {', '.join(_READABLE)}.",
            "invalid_arguments",
        )
    return None


#: Where this tool may write: the rule `lmms` and `flstudio` use, in this tool's words. The
#: folder a name is in counts too, since a file is put in place at its name.
_outside = partial(
    project_writes.outside,
    scope="The aseprite tool writes inside it only, e.g. `art/hero.aseprite`.",
    example="art/",
)


def _not_kept(made: Path, project_root: Path) -> ToolResult | None:
    """A refusal when a file a script made may not be left in the project: one of a
    kind Aseprite does not save, or one in a folder git, CI or the editor runs from."""
    try:
        shown = made.resolve().relative_to(Path(project_root).resolve())
    except (OSError, ValueError):
        shown = made
    folder = next(
        (part for part in shown.parts[:-1] if part.lower() in _NOT_WRITTEN_IN), None
    )
    if folder is not None:
        return ToolResult.error(
            f"The script made {shown}, inside {folder}, where a script leaves nothing.",
            "outside_project",
        )
    if made.suffix.lower() not in _WRITABLE:
        return ToolResult.error(
            f"The script made {shown}. A script leaves in the project only what Aseprite "
            f"saves: {', '.join(_WRITABLE)}.",
            "invalid_arguments",
        )
    return None


def _changed_since(path: Path, started: tuple[int, int] | None) -> ToolResult | None:
    """A refusal when ``path`` is not the file the call started from: the person saved it
    in their Aseprite, or another call wrote it, while the program worked."""
    if _stamp(path) == started:
        return None
    return ToolResult.error(
        f"{path} changed while Aseprite worked on it (the person may have saved it in "
        "Aseprite), so the result was not put in its place. Call aseprite with action read "
        "first, then send the change again.",
        "unread_sprite",
    )


def _read_in_window(path: Path, why: str, then: str) -> str:
    """Why a sprite last seen in the person's window with changes they had not saved
    counts as unread, and when a read of it counts for the file."""
    return (
        f"{path} was last read in the person's Aseprite window, with changes they had not "
        f"saved that the file does not have{why}. {then} A read counts for the file once "
        "the sprite has nothing unsaved in the window, or is not open there."
    )


def _after(result: ToolResult, first: str) -> ToolResult:
    """A failure after the window was asked to save the person's unsaved work: `first`
    says what it did (saved it over the file, with the key that puts the file back, or
    could not), and the answer still says so."""
    if not first:
        return result
    return ToolResult.error(f"{result.content}\n{first}", result.error_kind)


def _stopped_at(destination: Path, exc: OSError, left: int) -> str:
    """What to say when files were being put in place and one could not be: the ones
    before it are, and are named with it; the ones after it are not. It does not say
    that nothing was changed: files were."""
    why = unwritable_message(destination, exc, nothing_changed=False)
    said = f"Then {destination} could not be written: {why}"
    if left:
        said += (
            f" {left} more file{'s' if left != 1 else ''} after it "
            f"{'was' if left == 1 else 'were'} not written."
        )
    return said


def _spelled(path: Path | str) -> str:
    """A path as text, for comparing with the one the window reports for a sprite."""
    return os.path.normcase(os.path.normpath(str(path)))


def _as_the_kernel_reads(path: Path) -> Path:
    """`path` with its folders resolved as the kernel follows them, the last part kept as a
    name (a link there is the rule's to refuse). The rule on where the tool writes follows
    links before `..`; the window and `_spelled` drop `..` as text, so past a link the two
    would name different files, and the window would write one outside the project."""
    if path.name in ("", ".", ".."):
        return path.resolve()
    return path.parent.resolve() / path.name
