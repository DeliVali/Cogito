"""`flstudio`: write and change FL Studio projects the person opens, hears and edits.

The model cannot hear, and FL Studio cannot be driven from outside: its scripts set steps
and knobs but cannot make a channel, a pattern's notes or a playlist clip (cogito-lab
research/2026-12-01-fl-studio). The project file can hold all of that, so the tool edits
the file and runs FL Studio only to open or render it:

    read    the tempo, the channels, each pattern's notes as text, the playlist
    write   make a project or change one: channels, patterns' notes, the playlist
    check   the notes read back as music, and what looks wrong (`lmms`'s review)
    sounds  FL Studio's own drums, synths, presets and samples, by words
    render  FL Studio renders a copy of it, and the audio is moved to NAME.<format>
    open    FL Studio opens it for the person

A new project starts from FL Studio's own empty template, found in the install. An
existing one is changed by splicing (`project`): what the call does not name stays byte
for byte, and the file as it was is kept as `NAME.flp.bak`. A project the person may have
changed is read before its notes are replaced, as `lmms` does.

It reads, writes and opens inside the project folder only, never under `.cogito`, and
writes through no link:
the project and the copy of it as it was are files made new and renamed into place.

The file and the project open in FL Studio are two writers of one file. The live link
names the open project only by its title, so a write is refused while a project titled
like this file (its name, or the title stored in it) is open with unsaved changes, and the
refusal says it may be this one. An untitled open project with unsaved changes is only
warned about, and the write goes ahead. A write that goes ahead says the open copy is
older, and `fl_live` holds a save once after it (`live.WRITES`).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shutil
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from cogito.config.paths import PROJECT_DIRNAME
from cogito.provider.base import PayloadShape, Provenance, Reproducibility, Retention, ToolSpec
from cogito.tools import programs
from cogito.tools.base import ToolContext, ToolResult, parameters
from cogito.tools.lmms import mmp, review, score
from cogito.tools.project_files import resolve_path, unwritable_message

from . import content, flp, install, live, notes, program, project, units
from .untrusted import NOTE, one_line, opened

_ACTIONS = ("read", "write", "check", "sounds", "render", "open")
_MAX_ITEMS = 128
#: The templates a new project starts from, the first found, under the install's `Data`.
_TEMPLATES = (
    "Templates/Minimal/Empty/Empty.flp", "Templates/Empty/Empty.flp", "System/Empty.flp",
)
#: A channel named this, with no sample and no notes, is the empty template's own: the
#: first channel a call adds takes its place.
_PLACEHOLDER = "sampler"
#: How this tool opens a file it writes: a new one, never one that was there and never
#: through a link at its name. `O_BINARY` keeps Windows from rewriting line ends.
_NEW_FILE = (
    os.O_WRONLY | os.O_CREAT | os.O_EXCL
    | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
)
#: A drum's word in a channel's name, to the piece `lmms`'s review counts it as. A
#: `prefix` word may be a plural or a compound (`hats`, `kickdrum`); the others must be
#: the whole word, since `ch`, `oh`, `tom` and `open` sit inside `Chord`, `Atom`, `Openwork`.
_PIECES = (
    ("kick", "kick", True), ("snare", "snare", True), ("clap", "clap", True),
    ("rim", "rim", False), ("rims", "rim", False), ("rimshot", "rim", False),
    ("openhat", "openhat", True), ("open", "openhat", False), ("oh", "openhat", False),
    ("hihat", "hat", True), ("hat", "hat", True), ("ch", "hat", False),
    ("ride", "ride", True), ("crash", "crash", True),
    ("tom", "tom", False), ("toms", "tom", False), ("shaker", "shaker", True),
    ("clav", "clave", True),
)

#: The last bar a pattern can start at.
_MAX_BAR = 9999
#: The most clips one call places. A playlist of a few hundred bars holds a few thousand;
#: past this a call is one that the file's size limit would refuse, after minutes of work.
_MAX_CLIPS = 20_000

_DESCRIPTION = (
    "Write music as an FL Studio project (.flp) the person opens in FL Studio to hear and "
    "edit. You cannot hear it: write, check, open or render it, and ask how it sounds.\n"
    "- write: create or change the project at `path`. `channels` adds instruments, each a "
    "`name` and an `instrument`: a drum (kick, snare, hat, openhat, clap, ride, crash, "
    "tom), a native synth (`3x Osc`, `FL Keys`, `Sytrus` ...), one of its presets "
    "(`Sytrus/Bass 1`) or a sample. `patterns` sets the notes one `channel` plays in the "
    "pattern called `name` (made if new); the other channels' notes in it stay. "
    "`arrangement` puts a `pattern` on a `track` of the playlist at `bars`: `1 5 9`, or "
    "`1-16` to repeat it across those bars; it replaces that pattern's clips on that "
    "track only, and empty `bars` takes them off. `remove` takes patterns out. What you "
    "do not name stays as the person left it.\n"
    "- read: tempo, channels, every pattern's notes and the playlist. Do it before "
    "changing a project the person may have edited.\n"
    "- check: reads the notes back as music (key, a chord a bar, each channel's range) and "
    "lists what looks wrong. Run it after writing.\n"
    "- sounds: FL Studio's drums, synths, presets and samples; with `query`, the ones "
    "whose name matches. It needs no `path`.\n"
    "- render: FL Studio writes an audio file beside the project. - open: FL Studio opens "
    "it; after a later write the person must reopen it.\n"
    "Notes are tokens in order, each starting where the last ended: `PITCH:BEATS` (a beat "
    "is a quarter note; `C4` is middle C, which FL Studio's piano roll calls C5). "
    "`[C4 E4 G4]:2` is a chord, `r:1` a rest, `>8` jumps to beat 8 for a second voice. On "
    "a drum or sample channel `x` is a hit: `x:1 x:1`. Drums can be `steps` instead, "
    "sixteen to a bar: `x...x...x...x...`.\n"
    "A pattern is written once and placed many times: write a 4-bar `Verse`, then "
    "`bars: \"1-16\"`."
)


class FlStudioTool:
    def __init__(
        self,
        *,
        find: Callable[[], install.Install | None] = install.find,
        runner: programs.Runner = programs.run,
        levels: Any = None,
        running: Callable[[install.Install], Mapping[str, Any] | None] | None = None,
    ) -> None:
        #: Injected so a test never starts FL Studio or depends on what is installed.
        self._find = find
        self._runner = runner
        #: What an FL Studio that is already open says of itself through the live link.
        self._running = running or _running
        #: Says how loud a rendered file is, since the model cannot hear that it clips.
        self._levels = levels
        self._library: content.Library | None = None
        #: What each project looked like when this session last read or wrote it.
        self._seen: dict[Path, tuple[int, int]] = {}
        #: Projects whose backup this session already wrote, and so never writes again,
        #: each with whether it holds this session's own first version of the file.
        self._backed: dict[Path, bool] = {}
        #: Projects this session made, as the file stood when it made them: the backup
        #: of one that still stands so is its own first version, else it is what the
        #: person (or another program) left.
        self._made: dict[Path, tuple[int, int] | None] = {}
        self.spec = ToolSpec(
            name="flstudio",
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
                        "description": "The project file, inside the project folder, "
                        "ending in .flp (e.g. `music/song.flp`).",
                    },
                    "tempo": {"type": "number", "description": "Beats per minute (write)."},
                    "time_signature": {
                        "type": "string",
                        "description": "Like `4/4` or `3/4` (write).",
                    },
                    "channels": {
                        "type": "array",
                        "description": "Instruments to add (write).",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "instrument": {"type": "string"},
                            },
                            "required": ["name", "instrument"],
                            "additionalProperties": False,
                        },
                    },
                    "patterns": {
                        "type": "array",
                        "description": "The notes one channel plays in one pattern (write).",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "channel": {"type": "string"},
                                "notes": {"type": "string"},
                                "steps": {"type": "string"},
                            },
                            "required": ["name", "channel"],
                            "additionalProperties": False,
                        },
                    },
                    "arrangement": {
                        "type": "array",
                        "description": "Where each pattern sits on the playlist (write).",
                        "items": {
                            "type": "object",
                            "properties": {
                                "pattern": {"type": "string"},
                                "track": {"type": "integer"},
                                "bars": {"type": "string"},
                            },
                            "required": ["pattern", "bars"],
                            "additionalProperties": False,
                        },
                    },
                    "remove": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Names of patterns to take out (write).",
                    },
                    "audio_format": {
                        "type": "string",
                        "enum": list(program.FORMATS),
                        "description": "render: the audio file's format. wav by default.",
                    },
                    "query": {
                        "type": "string",
                        "description": "sounds: words of a sound's name.",
                    },
                    "open": {
                        "type": "boolean",
                        "description": "write or render: also open the project in FL Studio.",
                    },
                },
                required=("action",),
            ),
            aliases={
                "path": ("file", "file_path", "filename", "project"),
                "tempo": ("bpm",),
                "time_signature": ("signature", "meter"),
                "audio_format": ("format",),
                "channels": ("tracks", "instruments"),
                "arrangement": ("playlist", "song"),
                "remove": ("delete", "remove_patterns"),
            },
            budget_tokens=2500,
            mutates=True,
            summary="write music as an FL Studio project; render or open it",
        )

    def _sounds(self, context: ToolContext) -> content.Library:
        if self._library is None:
            self._library = content.Library(self._find(), Path(context.project_root))
        return self._library

    # -- the call -------------------------------------------------------------------

    def forget(self) -> None:
        """A reset begins a conversation that has read no project, written no backup
        and made no file: drop what this one remembers of them."""
        self._seen.clear()
        self._backed.clear()
        self._made.clear()

    def run(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        action = str(arguments.get("action") or "").strip().lower()
        if action not in _ACTIONS:
            return ToolResult.error(
                f"`action` must be one of: {', '.join(_ACTIONS)}.", "invalid_arguments"
            )
        if action == "sounds":
            query = arguments.get("query")
            return ToolResult(
                content=self._sounds(context).listing(query if isinstance(query, str) else "")
            )
        raw = arguments.get("path")
        if not isinstance(raw, str) or not raw.strip():
            return ToolResult.error(
                "`path` is the project file, e.g. `music/song.flp`.", "invalid_arguments"
            )
        path = resolve_path(context.project_root, raw)
        if path.suffix.lower() != ".flp":
            return ToolResult.error(
                f"`path` must end in .flp (an FL Studio project); got `{raw}`. For the audio "
                "file, call render with the project's path.",
                "invalid_arguments",
            )
        if context.cancel.cancelled:
            return ToolResult.error("Stopped before anything was done.", "cancelled")
        if action in ("read", "check", "open") and (
            refused := _outside(path, context.project_root)
        ) is not None:
            return refused
        if action == "read":
            return self._read(path)
        if action == "check":
            return self._check(path)
        if action == "write":
            return self._write(path, arguments, context)
        if action == "render":
            return self._render(path, arguments, context)
        return self._open(path)

    def _load(self, path: Path) -> project.Project | ToolResult:
        if not path.is_file():
            return ToolResult.error(
                f"{path} does not exist. Create it with action write.", "not_found"
            )
        try:
            return project.Project.read(flp.read_file(path))
        except OSError as exc:
            return ToolResult.error(f"{path} could not be read: {exc}.", "unreadable")
        except (project.ProjectError, flp.FlpError) as exc:
            return ToolResult.error(f"{path}: {exc}", "bad_project")

    def _read(self, path: Path) -> ToolResult:
        loaded = self._load(path)
        if isinstance(loaded, ToolResult):
            return loaded
        self._note_seen(path)
        return ToolResult(content=_described(path, loaded))

    def _check(self, path: Path) -> ToolResult:
        loaded = self._load(path)
        if isinstance(loaded, ToolResult):
            return loaded
        self._note_seen(path)
        try:
            view = _review_view(loaded)
            found = review.review(view)
        except score.ScoreError as exc:
            return ToolResult.error(str(exc), "bad_project")
        lines = [
            NOTE,
            f"{path}: {view.tempo} bpm, {view.signature}, {view.bars} bars, "
            f"{_clock(view.seconds)}. Read from the notes as the playlist plays them, not "
            "heard.",
            *review.text(found),
        ]
        if not any(clip.pattern for clip in loaded.clips()):
            lines.append(
                "Nothing is on the playlist, so this is the open pattern alone. Place the "
                "patterns with `arrangement` to make the song."
            )
        return ToolResult(content="\n".join(lines))

    def _write(self, path: Path, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        if (refused := _outside(path, context.project_root)) is not None:
            return refused
        try:
            channels = _listed(arguments.get("channels"), "channels", ("name", "instrument"))
            patterns = _listed(arguments.get("patterns"), "patterns", ("name", "channel"))
            placements = _listed(arguments.get("arrangement"), "arrangement", ("pattern", "bars"))
            remove = _names(arguments.get("remove"))
            tempo, numerator, denominator = _head(arguments)
        except ValueError as exc:
            return ToolResult.error(str(exc), "invalid_arguments")
        existed = path.is_file()
        nothing = not (channels or patterns or placements or remove)
        if nothing and tempo is None and numerator is None:
            return ToolResult.error(
                "Nothing to write: give `channels`, `patterns`, `arrangement`, `remove`, "
                "`tempo` or `time_signature`.",
                "invalid_arguments",
            )
        #: Whether what is there is what this session last read or wrote. A write that
        #: finds otherwise must not vouch for the file, or the next one skips the read.
        key = _key(path)
        trusted = not existed or self._seen.get(key) == _stamp(path)
        if existed and not trusted and (patterns or placements or remove):
            return ToolResult.error(
                f"{path} exists and was not read in this conversation, or it changed since "
                "(the person may have edited it in FL Studio). Call flstudio with action "
                "read first, then send the change again with what you want kept.",
                "unread_project",
            )
        backup = path.with_name(path.name + ".bak")
        keeping = existed and key not in self._backed
        if keeping and backup.is_symlink():
            return _linked(backup, "the file as it was is kept under that name", "changed")
        if existed:
            loaded = self._load(path)
            if isinstance(loaded, ToolResult):
                return loaded
            song = loaded
        else:
            started = self._new()
            if isinstance(started, ToolResult):
                return started
            song = started
        if reason := song.writable():
            return ToolResult.error(f"{path}: {reason}", "unsupported_version")
        open_note = ""
        if existed:
            refused, open_note = self._open_copy(path, song)
            if refused is not None:
                return refused
        try:
            done = _apply(
                song, self._sounds(context), channels=channels, patterns=patterns,
                placements=placements, remove=remove, tempo=tempo, numerator=numerator,
                denominator=denominator, base=self._base(song) if channels else [],
            )
            data = song.data()
            if len(data) > flp.MAX_BYTES:
                raise project.ProjectError(
                    f"This change would make a {len(data) // (1024 * 1024)} MB file, over the "
                    f"{flp.MAX_BYTES // (1024 * 1024)} MB this tool can read back. Nothing was "
                    "written. Most of it is the playlist: place fewer clips with "
                    "`arrangement`."
                )
        except (
            project.ProjectError, score.ScoreError, content.ContentError, flp.FlpError,
        ) as exc:
            return ToolResult.error(str(exc), "invalid_arguments")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            replaced = keeping and backup.exists()
            if keeping:
                ours = self._made.get(key) == _stamp(path)
                _put(backup, path.read_bytes())
                self._backed[key] = ours
            _put(path, data)
        except OSError as exc:
            return ToolResult.error(unwritable_message(path, exc), "unwritable")
        if not existed:
            self._made[key] = _stamp(path)
        if trusted:
            self._note_seen(path)
        lines = [
            f"{'Changed' if existed else 'Wrote'} {path}: {_tempo(song)} bpm, "
            f"{'/'.join(str(part) for part in song.signature)}, {len(song.channels())} "
            f"channels, {len(song.patterns())} patterns, {_song_bars(song)} bars on the "
            "playlist."
        ]
        lines += done
        if not trusted:
            lines.append(
                "The file was not read in this conversation, or had changed since (the person "
                "may have edited it in FL Studio), and this change did not read its notes: "
                "read it before changing patterns, the arrangement or removing."
            )
        if existed:
            lines.append(_backup_said(path, keeping, replaced, made=self._backed[key]))
            live.WRITES.wrote(path, _stored_titles(song))
            if open_note:
                lines.append(open_note)
        result = ToolResult(
            content="\n".join(lines),
            metadata={"created": not existed, "channels": len(song.channels())},
            files_touched=(str(path),),
        )
        if arguments.get("open") is True:
            return _joined(result, self._open(path))
        lines.append("Check it (action check), then open it in FL Studio (action open).")
        return ToolResult(
            content="\n".join(lines), metadata=result.metadata, files_touched=result.files_touched
        )

    def _open_copy(self, path: Path, song: project.Project) -> tuple[ToolResult | None, str]:
        """How an FL Studio that is open now stands to the file about to be written: a
        refusal when it holds this project with unsaved changes (its save would put that
        copy over this write, or the write would hide the person's changes), else what to
        tell the model after the write. Asked through the live link, as `open` does."""
        found = self._find()
        about = self._running(found) if found is not None else None
        if not about:
            return None, ""
        title = str(about.get("title") or "").strip().casefold()
        unsaved = bool(about.get("changed"))
        if title:
            stored = (text.strip().casefold() for text in _stored_titles(song))
            if title not in {path.stem.casefold(), *stored}:
                return None, ""
            if unsaved:
                return ToolResult.error(
                    f"FL Studio has a project titled `{one_line(about.get('title'))}` open "
                    f"with unsaved changes, and that may be {path.name}: if it is, a write "
                    "now would be lost under them (its next save puts its copy over the "
                    "file) or would hide the person's work. Nothing was written. Ask the "
                    "person to save in FL Studio, then read the file and send the change "
                    "again, or make the change live with fl_live.",
                    "open_in_flstudio",
                ), ""
        older = (
            "The copy open in FL Studio is now older than the file: open the file again "
            "(action open) to load this version. A save in FL Studio before that puts the "
            "older copy over this one."
        )
        if not title and unsaved:
            return None, (
                "FL Studio is open with unsaved changes in a project it does not name; if "
                f"it is this one, they are not in the file. {older}"
            )
        return None, f"FL Studio is open. {older}"

    def _new(self) -> project.Project | ToolResult:
        """A new project: FL Studio's own empty template, from the install."""
        found = self._find()
        if found is None:
            return ToolResult.error(install.MISSING, "no_flstudio")
        for name in _TEMPLATES:
            template = found.factory / name
            if template.is_file():
                try:
                    return project.Project.read(flp.read_file(template))
                except (OSError, project.ProjectError, flp.FlpError):
                    continue
        return ToolResult.error(
            f"{found.label} has no empty template to start a project from (looked for "
            f"{_TEMPLATES[0]} under {found.factory}). Ask the person to save an empty "
            "project from FL Studio into the project folder, and change that one.",
            "no_template",
        )

    def _base(self, song: project.Project) -> list[flp.Event]:
        """The events a new channel starts from: the empty template's sampler, which no
        one has tuned, else the project's own first sampler. FL Studio does the same
        when it loads a preset saved by another version into a project."""
        started = self._new()
        for source in (started, song):
            if isinstance(source, ToolResult):
                continue
            sampler = next(
                (c for c in source.channels() if c.kind == project.SAMPLER and not c.plugin),
                None,
            )
            if sampler is not None:
                return project.transcoded(
                    project.channel_block(source.stream, sampler), source.stream, song.stream
                )
        return []

    def _render(self, path: Path, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        if not path.is_file():
            return ToolResult.error(
                f"{path} does not exist. Create it with action write.", "not_found"
            )
        if (refused := _outside(path, context.project_root)) is not None:
            return refused
        fmt = str(arguments.get("audio_format") or "wav").strip().lower().lstrip(".")
        if fmt not in program.FORMATS:
            return ToolResult.error(
                f"`audio_format` must be one of: {', '.join(program.FORMATS)}.", "invalid_arguments"
            )
        output = path.with_suffix(f".{fmt}")
        if output.is_symlink():
            return _linked(
                output, "FL Studio would write the audio through it", "rendered",
                otherwise=", and another `audio_format` works now",
            )
        found = self._find()
        if found is None:
            return ToolResult.error(install.MISSING, "no_flstudio")
        if (refused := _no_desktop(path, found)) is not None:
            return refused
        # FL Studio writes the audio beside the project it is given, over whatever is at that
        # name, in place, so through a hard link or a pipe too (tried on 2026-12-02, cogito-lab
        # remediation P2.6). It is given a copy of the project under a name made for this
        # call, and its audio is moved over the real name only once it finished.
        scratch = _scratch_project(path, fmt)
        audio = scratch.with_suffix(f".{fmt}")
        try:
            try:
                _copy_new(path, scratch)
            except OSError as exc:
                return ToolResult.error(unwritable_message(path.parent, exc), "unwritable")
            command = program.render_command(found, scratch, fmt)
            if isinstance(command, str):
                return ToolResult.error(command, "cannot_start")
            ran = self._runner(
                command.argv, timeout=program.RENDER_SECONDS, cancel=context.cancel, env=command.env
            )
            kept = (
                f" {output.name} is as it was." if os.path.lexists(output) else ""
            )
            if ran.stopped:
                return ToolResult.error(f"The render was stopped.{kept}", "cancelled")
            if ran.timed_out:
                return ToolResult.error(
                    f"FL Studio did not finish rendering in {int(program.RENDER_SECONDS)} s and "
                    "was closed. It renders in its own window: a dialog there (a missing "
                    "plugin or sample) waits for the person. Ask them to open the project in "
                    f"FL Studio and see what it says.{kept}",
                    "render_timeout",
                )
            size = _regular_size(audio)
            if ran.status != 0 or not size:
                return ToolResult.error(
                    f"FL Studio did not write {output} (exit status {ran.status}). Its last "
                    f"output:\n{ran.output or '(none)'}{kept}",
                    "render_failed",
                )
            replaced = os.path.lexists(output)
            try:
                os.replace(audio, output)
            except OSError as exc:
                return ToolResult.error(unwritable_message(output, exc), "unwritable")
        finally:
            for name in (scratch, audio):
                with contextlib.suppress(OSError):
                    os.unlink(name)
        after = _stamp(output)
        if after is None:
            return ToolResult.error(
                f"FL Studio did not write {output} (exit status {ran.status}). Its last "
                f"output:\n{ran.output or '(none)'}",
                "render_failed",
            )
        loud = (self._levels or _levels)(output, context.cancel)
        result = ToolResult(
            content=(
                f"Rendered {output} ({after[1]:,} bytes)."
                + (f" It replaced the {output.name} that was there." if replaced else "")
                + (f" {loud}" if loud else "")
                + " You cannot hear it: ask the person to play it and say what to change."
            ),
            metadata={"output": str(output), "bytes": after[1]},
            files_touched=(str(output),),
        )
        if arguments.get("open") is True:
            return _joined(result, self._open(path))
        return result

    def _open(self, path: Path) -> ToolResult:
        if not path.is_file():
            return ToolResult.error(
                f"{path} does not exist. Create it with action write.", "not_found"
            )
        found = self._find()
        if found is None:
            return ToolResult.error(install.MISSING, "no_flstudio")
        if (refused := _no_desktop(path, found)) is not None:
            return refused
        command = program.open_command(found, path)
        if isinstance(command, str):
            return ToolResult.error(command, "cannot_start")
        # Asked before the file reaches it: an FL Studio already open loads it there.
        about = self._running(found)
        ran = self._runner(command.argv, timeout=program.OPEN_WAIT, detach=True, env=command.env)
        if ran.status not in (None, 0):
            return ToolResult.error(
                f"FL Studio closed at once (exit status {ran.status}). Its output:\n"
                f"{ran.output or '(none)'}",
                "open_failed",
            )
        live.WRITES.opened(path)
        said = (
            f"FL Studio is opening {path} for the person. What they change and save "
            "there is in the file: read it (action read) before you change it again."
        )
        if about is not None and about.get("changed"):
            said += (
                " FL Studio was already open with unsaved changes, so it is asking the "
                "person whether to save them before it loads this file."
            )
            if str(about.get("program", "")).strip().lower().startswith("trial"):
                said += (
                    " It is a trial: a project it saves does not open again until FL "
                    "Studio is registered."
                )
        return ToolResult(content=said)

    def _note_seen(self, path: Path) -> None:
        stamp = _stamp(path)
        if stamp is not None:
            self._seen[_key(path)] = stamp


# -- the change -----------------------------------------------------------------------


def _apply(
    song: project.Project, library: content.Library, *, channels: list[dict[str, Any]],
    patterns: list[dict[str, Any]], placements: list[dict[str, Any]], remove: list[str],
    tempo: float | None, numerator: int | None, denominator: int | None,
    base: list[flp.Event],
) -> list[str]:
    """Make the call's changes to ``song``; what was done, as lines for the model.
    ``base`` is the events a new channel starts from."""
    lines: list[str] = []
    if tempo is not None:
        song.set_tempo(tempo)
    if numerator is not None and denominator is not None:
        song.set_signature(numerator, denominator)
    bar = song.bar
    added = [_add_channel(song, library, item, base) for item in channels]
    if added:
        lines.append("New channels: " + "; ".join(added) + ".")
    written: dict[str, list[str]] = {}
    for item in patterns:
        name, channel_name = _text(item, "name", "patterns"), _text(item, "channel", "patterns")
        channel = song.channel(channel_name)
        if channel is None:
            known = ", ".join(one_line(c.label) for c in song.channels()) or "none"
            raise project.ProjectError(
                f"Pattern `{name}`: there is no channel `{channel_name}`. Channels: {known}. "
                "Add it with `channels` in the same call."
            )
        if channel.kind not in (project.SAMPLER, project.PLUGIN, project.LAYER):
            raise project.ProjectError(
                f"`{one_line(channel.label)}` is an "
                f"{project.KINDS.get(channel.kind, 'audio')}, which plays no notes."
            )
        number = song.pattern(name)
        if number is None:
            number = song.new_pattern()
            song.name_pattern(number, name)
        grid, text = item.get("steps"), item.get("notes")
        if isinstance(text, list):
            text = " ".join(str(part) for part in text)
        if grid is not None and text is not None:
            raise project.ProjectError(f"Pattern `{name}`: give `notes` or `steps`, not both.")
        if isinstance(grid, str):
            made = notes.steps(grid, song.ppq, channel.iid)
        elif isinstance(text, str):
            made = notes.parse(text, song.ppq, channel.iid)
        else:
            raise project.ProjectError(
                f"Pattern `{name}`: give the channel's `notes` (`C4:1 E4:1`) or `steps` "
                "(`x...x...x...x...`); an empty `notes` clears them."
            )
        song.set_notes(number, channel.iid, made)
        written.setdefault(name, []).append(f"{one_line(channel.label)} ({len(made)} notes)")
    for name, parts in written.items():
        number = song.pattern(name)
        bars = song.pattern_length(number) // bar if number is not None else 0
        lines.append(f"Pattern `{name}` ({bars} bars): {', '.join(parts)}.")
    for name in remove:
        number = song.pattern(name)
        if number is None:
            raise project.ProjectError(opened(
                f"`remove`: there is no pattern `{name}`. Patterns: {_pattern_names(song)}. "
                "Channels are removed in FL Studio, not here."
            ))
        song.remove_pattern(number)
        lines.append(f"Removed pattern `{name}`.")
    placed = False
    seen: set[tuple[int, Any]] = set()
    total = 0
    for item in placements:
        name = _text(item, "pattern", "arrangement")
        number = song.pattern(name)
        if number is None:
            raise project.ProjectError(opened(
                f"`arrangement`: there is no pattern `{name}`. Patterns: "
                f"{_pattern_names(song)}."
            ))
        track = item.get("track", 1)
        if isinstance(track, bool) or not isinstance(track, int):
            raise project.ProjectError(f"`arrangement`: `track` is a whole number from 1 "
                                       f"to {project.TRACKS}.")
        if (number, track) in seen:
            raise project.ProjectError(
                f"`arrangement`: `{name}` is on track {track} in more than one item. Send one "
                f"`arrangement` item for `{name}` on track {track}, with all its bars."
            )
        seen.add((number, track))
        length = song.pattern_length(number)
        starts = _bars(item.get("bars"), length // bar, name)
        total += len(starts)
        if total > _MAX_CLIPS:
            raise project.ProjectError(
                f"`arrangement` places over {_MAX_CLIPS:,} clips in one call. Place fewer "
                "bars, or a longer pattern, so each clip covers more of the song."
            )
        removed = song.place(number, track, [(start - 1) * bar for start in starts], length)
        placed = placed or bool(starts)
        clips = f"{removed} clip{'s' if removed != 1 else ''}"
        if starts:
            line = (
                f"`{name}` on track {track} at bar{'s' if len(starts) != 1 else ''} "
                f"{_runs(starts)}"
            )
            if removed:
                line += (
                    f" (removed {removed} earlier clip{'s' if removed != 1 else ''} of "
                    f"`{name}` on track {track})"
                )
            lines.append(line + ".")
        else:
            lines.append(
                f"`{name}` taken off track {track} ({clips})." if removed
                else f"`{name}` had no clips on track {track}."
            )
    if placed:
        song.play_song()
    return lines


def _add_channel(
    song: project.Project, library: content.Library, item: dict[str, Any],
    base: list[flp.Event],
) -> str:
    name = _text(item, "name", "channels")
    asked = _text(item, "instrument", "channels")
    if song.channel(name) is not None and not _placeholder(song, song.channel(name)):
        raise project.ProjectError(
            f"There is already a channel `{name}`. This tool adds channels; it does not "
            "change one's instrument. Give the new one another name, or have the person "
            "change it in FL Studio."
        )
    sound = library.sound(asked)
    replace = next((c for c in song.channels() if _placeholder(song, c)), None)
    missing = (
        "There is no sampler channel to model a new one on: FL Studio's empty template "
        "was not found and this project has none. Have the person add one sampler in FL "
        "Studio first."
    )
    if sound.kind == "sample":
        if not base:
            raise project.ProjectError(missing)
        block = project.with_sample(song.stream, base, library.stored(sound.path))
    else:
        try:
            preset = flp.parse(flp.read_file(sound.path))
        except (OSError, flp.FlpError) as exc:
            raise content.ContentError(f"The preset `{sound.name}` could not be read: {exc}") \
                from None
        events = project.transcoded(preset.events, preset, song.stream)
        if any(event.id == flp.CHANNEL for event in events):
            block = project.preset_block(flp.Stream(
                preset.format, preset.channels, preset.ppq, events, song.stream.version
            ))
        elif not base:
            raise project.ProjectError(missing)
        else:
            block = project.with_plugin(base, events)
    song.add_channel(name, block, replace=replace)
    return f"{name} ({sound.name})"


def _placeholder(song: project.Project, channel: project.Channel | None) -> bool:
    """Whether ``channel`` is the empty template's own: named `Sampler`, playing no
    sample, and with no notes anywhere."""
    if channel is None or channel.kind != project.SAMPLER or channel.sample or channel.plugin:
        return False
    if channel.label.lower() != _PLACEHOLDER:
        return False
    return not any(
        note.channel == channel.iid for number in song.patterns() for note in song.notes(number)
    )


# -- arguments ------------------------------------------------------------------------


def _listed(raw: Any, what: str, needed: tuple[str, ...]) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ValueError(f"`{what}` is a list of objects.") from None
    if isinstance(raw, Mapping):
        raw = [raw]
    if not isinstance(raw, list) or len(raw) > _MAX_ITEMS:
        raise ValueError(f"`{what}` is a list of at most {_MAX_ITEMS} objects.")
    items = []
    for number, item in enumerate(raw, start=1):
        if not isinstance(item, Mapping):
            raise ValueError(f"`{what}` item {number} must be an object.")
        for key in needed:
            if item.get(key) in (None, ""):
                raise ValueError(f"`{what}` item {number} needs `{key}`.")
        items.append(dict(item))
    return items


def _text(item: Mapping[str, Any], key: str, what: str) -> str:
    value = item.get(key)
    if not isinstance(value, (str, int)) or isinstance(value, bool) or not str(value).strip():
        raise project.ProjectError(f"`{what}`: `{key}` is a name.")
    text = str(value).strip()
    if len(text) > 80:
        raise project.ProjectError(f"`{what}`: `{key}` is at most 80 characters.")
    return text


def _names(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not all(isinstance(name, str) for name in raw):
        raise ValueError("`remove` is a list of pattern names.")
    return [name.strip() for name in raw if name.strip()]


def _head(arguments: Mapping[str, Any]) -> tuple[float | None, int | None, int | None]:
    tempo = None
    low, high = units.TEMPO_RANGE
    raw = arguments.get("tempo")
    if raw not in (None, ""):
        try:
            tempo = float(raw)
        except (TypeError, ValueError):
            raise ValueError(f"`tempo` is a number from {low} to {high}.") from None
        if isinstance(raw, bool) or not low <= tempo <= high:
            raise ValueError(f"`tempo` is a number from {low} to {high}.")
    signature = arguments.get("time_signature")
    if signature in (None, ""):
        return tempo, None, None
    top, _, bottom = str(signature).partition("/")
    if not (top.strip().isdigit() and bottom.strip().isdigit()):
        raise ValueError("`time_signature` is two numbers, like `4/4` or `6/8`.")
    numerator, denominator = int(top), int(bottom)
    if not units.valid_signature(numerator, denominator):
        raise ValueError("`time_signature`: 1-16 over 2, 4, 8 or 16.")
    return tempo, numerator, denominator


def _bars(raw: Any, every: int, name: str) -> list[int]:
    """The bars a pattern starts at. `1 5 9`, a list, or `1-16`: every ``every`` bars
    (the pattern's own length) from the first through the last."""
    if isinstance(raw, int) and not isinstance(raw, bool):
        raw = [raw]
    if isinstance(raw, list):
        parts = [str(part) for part in raw]
    elif isinstance(raw, str):
        parts = raw.replace(",", " ").split()
    else:
        parts = []
    starts: list[int] = []
    for part in parts:
        first, dash, last = part.partition("-")
        if not _digits(first) or (dash and not _digits(last)):
            raise project.ProjectError(
                f"`arrangement` for `{name}`: `bars` is where it starts, e.g. `1 5 9`, or "
                "`1-16` to repeat it across those bars."
            )
        # Checked before the range is built: `1-99999999999` must not make a list.
        ends = [_bar(first), _bar(last)] if dash else [_bar(first)]
        if any(not 1 <= bar <= _MAX_BAR for bar in ends):
            raise project.ProjectError(
                f"`arrangement` for `{name}`: bars count from 1 to {_MAX_BAR}."
            )
        if dash and ends[0] > ends[1]:
            raise project.ProjectError(
                f"`arrangement` for `{name}`: `bars` `{one_line(part)}` runs backwards. Write "
                "the first bar first, e.g. `1-16`; an empty `bars` is what takes the "
                "pattern off the track."
            )
        if dash:
            starts += range(ends[0], ends[1] + 1, max(1, every))
        else:
            starts.append(ends[0])
    return sorted(set(starts))


def _digits(text: str) -> bool:
    """Whether ``text`` is ASCII digits only: `str.isdigit` also takes `²` and other
    scripts' digits, and `int` refuses the first."""
    return text.isascii() and text.isdigit()


def _bar(text: str) -> int:
    """A bar number from ASCII digits; one with more than four significant digits is a
    number past the last bar, with no huge integer made (`int` stops at 4,300 digits)."""
    text = text.lstrip("0")
    return int(text or "0") if len(text) <= len(str(_MAX_BAR)) else _MAX_BAR + 1


# -- results --------------------------------------------------------------------------


def _tempo(song: project.Project) -> str:
    tempo = song.tempo
    return "?" if tempo is None else f"{tempo:g}"


def _song_bars(song: project.Project) -> int:
    end = max((clip.position + clip.length for clip in song.clips()), default=0)
    return -(-end // song.bar)


def _pattern_names(song: project.Project) -> str:
    names = [one_line(name) or f"Pattern {number}" for number, name in song.patterns().items()]
    return ", ".join(names) or "none"


def _runs(bars: list[int]) -> str:
    return " ".join(str(bar) for bar in bars) if len(bars) <= 12 else (
        " ".join(str(bar) for bar in bars[:10]) + f" ... {bars[-1]} ({len(bars)} places)"
    )


def _kind(channel: project.Channel) -> str:
    if channel.kind == project.PLUGIN:
        return one_line(channel.plugin) or "plugin"
    if channel.sample:
        file = channel.sample.replace("\\", "/").rsplit("/", 1)[-1]
        return f"{project.KINDS.get(channel.kind, 'sample')}: {one_line(file)}"
    return project.KINDS.get(channel.kind, "channel")


def _described(path: Path, song: project.Project) -> str:
    channels = song.channels()
    patterns = song.patterns()
    clips = song.clips()
    lines = [
        NOTE,
        f"{path}: saved by FL Studio {song.version}, {_tempo(song)} bpm, "
        f"{'/'.join(str(part) for part in song.signature)}, {len(channels)} channels, "
        f"{len(patterns)} patterns, {_song_bars(song)} bars on the playlist."
    ]
    if reason := song.writable():
        lines.append(reason)
    lines.append(
        "Channels: "
        + ("; ".join(f"{one_line(c.label)} ({_kind(c)})" for c in channels) or "none")
    )
    by_id = {channel.iid: channel for channel in channels}
    bar = song.bar
    for number, name in patterns.items():
        found = song.notes(number)
        bars = song.pattern_length(number) // bar
        lines.append(
            f"\n## {one_line(name) or f'Pattern {number}'} ({bars} bars, {len(found)} notes)"
        )
        for iid in sorted({note.channel for note in found}):
            mine = [note for note in found if note.channel == iid]
            channel = by_id.get(iid)
            label = one_line(channel.label) if channel else f"channel {iid + 1}"
            grid = notes.as_steps(mine, song.ppq)
            sampler = channel is not None and channel.kind != project.PLUGIN
            lines.append(
                f"{label}: steps {grid}" if grid
                else f"{label}: {notes.write(mine, song.ppq, sampler=sampler)}"
            )
    placed: dict[tuple[int, int], list[int]] = {}
    other = 0
    for clip in clips:
        if clip.pattern:
            placed.setdefault((clip.pattern, clip.track), []).append(clip.position // bar + 1)
        else:
            other += 1
    if placed:
        lines.append("\nPlaylist:")
        for (number, track), starts in sorted(placed.items(), key=lambda item: item[0][::-1]):
            name = one_line(patterns.get(number)) or f"Pattern {number}"
            lines.append(f"- track {track}: {name} at bars {_runs(sorted(starts))}")
    elif patterns:
        lines.append("\nNothing is on the playlist yet: place patterns with `arrangement`.")
    if other:
        lines.append(f"{other} audio and automation clips on the playlist are left as they are.")
    if inserts := song.inserts():
        lines.append("Mixer tracks: " + ", ".join(one_line(name) for name in inserts[:24]))
    return "\n".join(lines)


def _review_view(song: project.Project) -> mmp.ProjectView:
    """The song as `lmms`'s review reads one: each channel's notes on one timeline, in its
    text and its ticks. Drums go to one kit by the drum each channel's name says."""
    lines, end = song.played()
    scale = score.TICKS_PER_BEAT / song.ppq
    by_id = {channel.iid: channel for channel in song.channels()}
    tracks: list[mmp.TrackView] = []
    kit: list[score.Note] = []
    for iid, played in sorted(lines.items()):
        channel = by_id.get(iid)
        label = channel.label if channel else f"channel {iid + 1}"
        piece = _piece(label) if channel is None or channel.kind != project.PLUGIN else ""
        step = max(1, song.ppq // notes.STEPS_PER_BEAT)
        made = [
            score.Note(
                round(note.position * scale), max(1, round((note.length or step) * scale)),
                max(0, min(note.key - score.MIDI_OFFSET, score.KEYS - 1)),
                max(0, min(note.velocity, score.MAX_VOLUME)), piece,
            )
            for note in played
        ]
        if piece:
            kit += made
            continue
        pitched = channel is not None and channel.kind == project.PLUGIN
        tracks.append(mmp.TrackView(
            name=one_line(label),
            instrument=one_line((channel.plugin if channel else "") or "sample"),
            volume="100", pan="0", muted=False, notes=score.write(made), count=len(made),
            pitched=pitched,
        ))
    if kit:
        tracks.append(mmp.TrackView(
            name="Drums", instrument=mmp.DRUM_KIT, volume="100", pan="0", muted=False,
            notes=score.write(kit), count=len(kit),
        ))
    numerator, denominator = song.signature
    tempo = song.tempo or 120.0
    beats = end / song.ppq
    return mmp.ProjectView(
        tempo=f"{tempo:g}", signature=f"{numerator}/{denominator}",
        bars=-(-end // song.bar), seconds=beats * 60 / tempo, tracks=tuple(tracks), other=(),
    )


def _piece(name: str) -> str:
    words = re.findall(r"[a-z]+|\d+", name.lower())
    return next(
        (
            piece for key, piece, prefix in _PIECES
            if any(word.startswith(key) if prefix else word == key for word in words)
        ),
        "",
    )


def _outside(path: Path, project_root: Path) -> ToolResult | None:
    """A refusal when ``path`` is not a file this tool may use, else None. The file
    and the folder its name is in must both be inside the project: that folder is where
    the copy of the file as it was, the new file and a render are made, and FL Studio is
    only started on a file the project holds."""
    try:
        resolved = path.resolve()
        folder = path.parent.resolve()
        root = Path(project_root).resolve()
    except OSError as exc:
        return ToolResult.error(unwritable_message(path, exc), "unwritable")
    if root not in resolved.parents or root not in (folder, *folder.parents):
        return ToolResult.error(
            f"{path} is outside the project folder ({root}). The flstudio tool works "
            "inside it only, e.g. `music/song.flp`: copy the file there to use it.",
            "outside_project",
        )
    if PROJECT_DIRNAME in (*resolved.relative_to(root).parts, *folder.relative_to(root).parts):
        return ToolResult.error(
            f"{path} is inside {PROJECT_DIRNAME}, which holds the session's own record. "
            "Choose another folder, e.g. `music/`.",
            "outside_project",
        )
    return None


def _stored_titles(song: project.Project) -> tuple[str, ...]:
    """The title fields stored in a project's file."""
    return tuple(song.stream.text(event) for event in song.stream.events if event.id == flp.TITLE)


def _backup_said(path: Path, written: bool, replaced: bool, *, made: bool) -> str:
    """Which version the backup holds. It is written once a conversation, at the first
    change, so a later change must not be read as having saved the file as it was."""
    holds = (
        "the first version this conversation wrote"
        if made
        else "the file as it was before this conversation's first change to it"
    )
    name = f"{path.name}.bak"
    if not written and not os.path.lexists(path.with_name(name)):
        return (
            f"No {name} is kept: it was removed after this conversation's first change, "
            "and this change did not write one."
        )
    if not written:
        return f"{name} still holds {holds}; this change did not touch it."
    said = f"{name} holds {holds}."
    if replaced:
        said += " It replaced the backup an earlier conversation left."
    return said


def _linked(path: Path, use: str, undone: str, *, otherwise: str = "") -> ToolResult:
    """The refusal for a name this tool would write at that is a link."""
    return ToolResult.error(
        f"{path} is a link to somewhere else, and {use}. This tool writes through no "
        f"link, so nothing was {undone}. Tell the person: once that link is renamed or "
        f"removed, the same call works{otherwise}.",
        "linked_file",
    )


def _put(path: Path, data: bytes) -> None:
    """Write ``data`` as ``path``: into a file made new beside it, then renamed over it.
    Nothing is written through a name that was already there. A link at ``path`` is
    replaced, not followed, and the new file's name is made for the call, so no link can
    wait at it. open(2): with O_CREAT and O_EXCL no link is followed; rename(2): a link
    at the new name is overwritten, not what it points to."""
    scratch = path.with_name(f".{path.name}.{secrets.token_hex(8)}.cogito-tmp")
    descriptor = os.open(scratch, _NEW_FILE, 0o666)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.replace(scratch, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(scratch)
        raise


def _scratch_project(path: Path, fmt: str) -> Path:
    """A free name beside ``path`` for the copy FL Studio renders. Its audio comes back
    under the same name with the format's extension. Made for one render, so nothing can
    wait at either name."""
    while True:
        name = path.with_name(f".{secrets.token_hex(8)}.cogito-render.flp")
        if not any(os.path.lexists(name.with_suffix(ext)) for ext in (".flp", f".{fmt}")):
            return name


def _copy_new(path: Path, scratch: Path) -> None:
    """``path``'s bytes as a file made new at ``scratch``, through no link."""
    descriptor = os.open(scratch, _NEW_FILE, 0o666)
    try:
        with os.fdopen(descriptor, "wb") as target, path.open("rb") as source:
            shutil.copyfileobj(source, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(scratch)
        raise


def _regular_size(path: Path) -> int:
    """The size of a plain file at ``path``; 0 for nothing, a link or anything else."""
    try:
        status = os.lstat(path)
    except OSError:
        return 0
    return status.st_size if stat.S_ISREG(status.st_mode) else 0


def _running(found: install.Install) -> Mapping[str, Any] | None:
    """What an open FL Studio answers through the live link (`live`), or None when none
    is open or the link is not set up."""
    if live.supported(found) or not live.running():
        return None
    try:
        about = live.Link(found).call([{"op": "ping"}], timeout=2.0)[0]
    except live.LinkError:
        return None
    return about if isinstance(about, Mapping) else None


def _no_desktop(path: Path, found: install.Install) -> ToolResult | None:
    if found.system != "wine" or os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"):
        return None
    return ToolResult.error(
        f"There is no desktop session to run FL Studio in. The project is at {path}; the "
        "person can open it themselves.",
        "no_desktop",
    )


def _levels(path: Path, cancel: Any = None) -> str:
    """How loud a rendered file is, in a sentence, or "" where it cannot be measured
    (no ffmpeg, no numpy). A mix that clips or is silent is a mistake the model cannot
    hear and the notes do not show."""
    try:
        import numpy as np

        from cogito.tools.songstudy import audio
    except ImportError:
        return ""
    ffmpeg = audio.find()
    if not ffmpeg:
        return ""
    decoded = audio.decode(
        ffmpeg, path, 22_050, start=0.0, seconds=audio.MAX_SECONDS, cancel=cancel
    )
    if decoded.status != 0 or not decoded.samples:
        return ""
    samples = np.abs(np.frombuffer(decoded.samples, dtype="<i2").astype(np.float32)) / 32768.0
    peak = float(samples.max())
    clipped = float((samples >= 0.97).mean())
    if peak < 0.01:
        return (
            "It is silent: check that the patterns are on the playlist and that the "
            "channels have notes and sounds that play."
        )
    if clipped >= 0.001:
        return (
            f"It is too loud: {clipped:.1%} of it is at full scale and distorts. Tell the "
            "person to lower the loudest channels in FL Studio's mixer."
        )
    if peak < 0.2:
        return f"It is quiet (its peak is {peak:.0%} of full scale)."
    return f"Its level is fine (peak {peak:.0%} of full scale, nothing clips)."


def _joined(first: ToolResult, second: ToolResult) -> ToolResult:
    """``first`` with what opening the project said after it."""
    return ToolResult(
        content=f"{first.content}\n{second.content}",
        metadata=first.metadata,
        files_touched=first.files_touched,
    )


def _key(path: Path) -> Path:
    """One name for a file however it was spelled (`a/../a/x`, a link to its folder), for
    what the session remembers of it. Called once ``_outside`` has passed."""
    try:
        return path.resolve()
    except OSError:
        return path


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        status = path.stat()
    except OSError:
        return None
    return status.st_mtime_ns, status.st_size


def _clock(seconds: float) -> str:
    whole = round(seconds)
    return f"{whole // 60}:{whole % 60:02d}"
