"""`fl_live`: see and change the project open in a running FL Studio.

`flstudio` writes the project file. This tool talks to the FL Studio the person has open
(`live`): a change is heard and seen at once, and FL Studio's own undo takes it back. Each
does what the other cannot, so both exist:

    the file (`flstudio`)   channels, a pattern's notes, the playlist
    live (`fl_live`)        tempo, the rack's and the mixer's knobs, steps, plugin
                            parameters, patterns' names, markers, the transport

    connect   put the link's script in FL Studio's settings and set it on a MIDI input
    state     the open project: tempo, patterns, channels, the mixer tracks in use
    track     one mixer track in full: equalizer, effects, sends
    steps     the steps one channel plays in one pattern
    params    a plugin's parameters, by words
    set       change things, in the units a person mixes in
    do        play, stop, record, song or pattern mode, undo, redo, save

There is no `disconnect`. `connect` leaves a script in FL Studio's settings and sets it on
a MIDI input; the person takes it off in FL Studio (Options > MIDI settings > Input, set the
device's controller type to none or disable it) and may delete the script's folder. The
tool warns, and does not refuse, when FL Studio's scripting API is not the version the
operations were tried against (`live.API_VERSION`).

What the model asks for in decibels and hertz is turned into FL Studio's knob positions
(`units`); what it is told back is read from FL Studio after the change, in FL Studio's
own figures. Some changes show only once the script's call has returned (a mixer track's
mute, the transport), so the reading is a second request, a moment later.
"""

from __future__ import annotations

import dataclasses
import json
import re
import string
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from cogito.provider.base import PayloadShape, Provenance, Reproducibility, Retention, ToolSpec
from cogito.tools import programs
from cogito.tools.base import ToolContext, ToolResult, parameters
from cogito.tools.lmms import score

from . import install, live, notes, units
from .untrusted import NOTE, one_line

_ACTIONS = ("connect", "state", "track", "steps", "params", "set", "do")
#: The actions that change FL Studio's settings or the open project: the person is asked.
CHANGING = ("connect", "set", "do")
_TRANSPORT = ("play", "stop", "record", "song", "pattern")
_COMMANDS = (*_TRANSPORT, "undo", "redo", "save")
_MAX_ITEMS = 64
#: How long after a change FL Studio is read: it applies some only once the script's call
#: has returned.
_SETTLE_SECONDS = 0.25
#: A save takes longer than a knob.
_SAVE_SECONDS = 1.0
_SLOTS = 10
#: Read first in every change: FL Studio's undo level before it.
_LEVEL_OP = {"op": "state", "channels": [], "tracks": []}
_PLAYLIST_TRACKS = 500
_SHOWN_PATTERNS = 60

#: What the card adds to a changing call: the approval is once a session, so it names
#: everything it lets through.
_COVERS = (
    "Allowing it covers every later fl_live call in this conversation: connect (the link's "
    "script and a MIDI input in FL Studio's settings), set (tempo, time signature, swing, "
    "channels, the mixer, patterns, plugin parameters, playlist tracks, markers) and do "
    "(play, stop, record, song or pattern mode, undo, redo, save the project to disk)."
)

_NOT_LIVE = (
    "Not reachable live: a new channel or instrument, notes with a length (the piano "
    "roll) and playlist clips. Write those to the project file with flstudio, then open "
    "it (flstudio, action open)."
)

_DESCRIPTION = (
    "See and change the project open in FL Studio, live: the person hears and sees each "
    "change at once, and FL Studio's undo takes it back. You cannot hear it: change, then "
    "ask.\n"
    "- connect: once, before the rest. It sets the link up in FL Studio.\n"
    "- state: tempo, patterns, channels and the mixer tracks in use. Read it first.\n"
    "- track: one mixer `track` in full (equalizer, effects, sends). - steps: the steps "
    "`channel` plays in `pattern`. - params: a plugin's parameters (`channel`, or `track` "
    "and `slot`), narrowed by `query`.\n"
    "- set: any of `tempo`, `time_signature`, `swing` (0-100) and these lists. `channels`: "
    "a `channel` by name or number, with `volume` in dB (0 at most), `pan` -100 to 100, "
    "`mute`, `solo`, `mixer` (the track it plays through), `rename`, `color` (#rrggbb). "
    "`mixer`: a `track` (0 is the master), with `volume` in dB, `pan`, `mute`, `solo`, "
    "`rename`, `eq` (bands 1-3: `gain` dB, `freq` Hz, `width` 0-100), `sends` (`to` a "
    "track, `level` 0-125 or `off`), `effects` (a `slot` and its `mix` 0-100), "
    "`effects_on`. `patterns`: a `pattern` by name or number, or `new`, with `rename`, "
    "`steps` for a `channel` (`x...x...x...x...`, sixteen to a bar, `X` louder), `length` "
    "in steps, `select`, `clone`. `params`: a plugin's `param` by name, `value` 0 to 1. "
    "`playlist`: a `track` number, with `rename`, `mute`, `solo`. `markers`: a `name` at "
    "a `bar`.\n"
    "- do: `command` play, stop, record, song, pattern, undo, redo or save; `bar` moves "
    "the play position.\n"
    + _NOT_LIVE
)


class _Asked(ValueError):
    """What is wrong with what was asked, worded for the model."""


def _schema() -> dict[str, Any]:
    text, number = {"type": "string"}, {"type": "number"}

    def rows(key: str, kind: dict[str, Any]) -> dict[str, Any]:
        # Only the key that says which thing is declared: the rest are named in the
        # description and checked when the call is read (`_items`), which keeps the
        # definition a few hundred tokens smaller on every step.
        return {
            "type": "array",
            "items": {"type": "object", "properties": {key: kind}, "required": [key]},
        }

    return parameters(
        {
            "action": {"type": "string", "enum": list(_ACTIONS)},
            "track": {"type": "string", "description": "track, params: a mixer track."},
            "channel": {"type": "string", "description": "steps, params: a channel."},
            "pattern": {"type": "string", "description": "steps: a pattern."},
            "slot": {"type": "integer", "description": "params: the effect slot, 1 to 10."},
            "query": {"type": "string", "description": "params: words of a parameter."},
            "tempo": number,
            "time_signature": text,
            "swing": number,
            "channels": rows("channel", text),
            "mixer": rows("track", text),
            "patterns": rows("pattern", text),
            "params": rows("param", text),
            "playlist": rows("track", {"type": "integer"}),
            "markers": rows("name", text),
            "command": {"type": "string", "enum": list(_COMMANDS)},
            "bar": {"type": "integer", "description": "do: the bar to move to."},
        },
        required=("action",),
    )


class FlLiveTool:
    def __init__(
        self,
        *,
        find: Callable[[], install.Install | None] = install.find,
        link: Callable[[install.Install], live.Link] = live.Link,
        runner: programs.Runner = programs.run,
        is_running: Callable[[], bool] = live.running,
        ports: Callable[[], list[live.Port]] = live.alsa_ports,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        #: Injected so a test never touches FL Studio, the registry or the sequencer.
        self._find = find
        self._link = link
        self._runner = runner
        self._running = is_running
        self._ports = ports
        self._sleep = sleep
        #: What FL Studio's undo history holds of this tool's last change; None when it is
        #: not known or nothing was changed from here. `do undo` goes only from that level
        #: and only through the steps that change made, so it never takes back a step the
        #: person made, before or after it.
        self._history: _Mark | None = None
        #: Counts resets, rewinds and redos. Each keeps the window's session id but leaves a
        #: conversation that may not have heard a held save's warning, so it is part of the key.
        self._conversations = 0
        self.spec = ToolSpec(
            name="fl_live",
            #: A program the person works in between calls.
            provenance=Provenance(
                reproducibility=Reproducibility.MUTABLE,
                retention=Retention.EVIDENCE,
                shape=PayloadShape.COMPACT,
            ),
            description=_DESCRIPTION,
            parameters=_schema(),
            aliases={
                "tempo": ("bpm",),
                "time_signature": ("signature", "meter"),
                "command": ("do", "transport"),
                "channels": ("rack",),
                "mixer": ("tracks", "mixer_tracks"),
                "query": ("search", "words"),
            },
            budget_tokens=2000,
            #: It acts on a program the person is using, and changes no file the loop tracks.
            operates=True,
            summary="see and change the project open in FL Studio, live",
        )

    def describe(self, arguments: Mapping[str, Any]) -> str:
        """What the card says before the person allows the tool for the conversation. The
        one approval covers every changing action, so a card for one lists them all."""
        action = str(arguments.get("action") or "").strip().lower()
        if action == "connect":
            return (
                "Put Cogito's link script in FL Studio's settings and set it on a MIDI "
                "input, so FL Studio runs it when it starts. " + _COVERS
            )
        if action == "do":
            parts = [str(arguments.get("command") or "").strip().lower()]
            if arguments.get("bar") is not None:
                parts.append(f"move to bar {arguments.get('bar')}")
            return (
                "In the project open in FL Studio: " + (_joined(parts) or "(nothing)")
                + " " + _COVERS
            )
        if action != "set":
            return "Read the project open in FL Studio."
        try:
            _ops, labels = _changes(arguments)
        except _Asked as exc:
            # Still asked about, and allowing it grants the session: say what that covers.
            return f"(not valid: {exc}) " + _COVERS
        return (
            "Change in the project open in FL Studio: " + (", ".join(labels) or "(nothing)")
            + " " + _COVERS
        )

    # -- the call -------------------------------------------------------------------

    def forget(self) -> None:
        """A reset begins a conversation that made no change in FL Studio: an undo is
        refused until it makes one, and a save held in the old one is held again."""
        self._history = None
        self._conversations += 1

    def rewound(self) -> None:
        """A rewind or redo changed what the conversation holds: a held save's warning may
        be hidden from it now, so a save is held again."""
        self._conversations += 1

    def run(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        action = str(arguments.get("action") or "").strip().lower()
        if action not in _ACTIONS:
            return ToolResult.error(
                f"`action` is one of: {', '.join(_ACTIONS)}.", "invalid_arguments"
            )
        if context.cancel.cancelled:
            return ToolResult.error("Stopped before anything was done.", "cancelled")
        found = self._find()
        if found is None:
            return ToolResult.error(install.MISSING, "no_flstudio")
        if reason := live.supported(found):
            return ToolResult.error(reason, "unsupported")
        try:
            if action == "connect":
                return self._connect(found, context)
            link = self._link(found)
            if (stale := self._stale(link)) is not None:
                return stale
            if action == "state":
                state = link.call([{"op": "state"}], cancel=context.cancel)[0]
                text = _state_text(state)
                if warning := live.api_warning((link.hello() or {}).get("api")):
                    text += "\n" + warning
                return ToolResult(content=text)
            if action == "track":
                return self._track(link, arguments, context)
            if action == "steps":
                return self._steps(link, arguments, context)
            if action == "params":
                return self._params(link, arguments, context)
            if action == "set":
                return self._set(link, arguments, context, live.undo_capacity(found))
            return self._do(link, arguments, context)
        except _Asked as exc:
            return ToolResult.error(str(exc), "invalid_arguments")
        except live.Refused as exc:
            return ToolResult.error(f"FL Studio refused it: {exc.reason}.", "refused")
        except live.LinkError as exc:
            return ToolResult.error(str(exc), "no_link")

    def _stale(self, link: live.Link) -> ToolResult | None:
        """An FL Studio that loaded the script before this copy was installed runs the
        older one until it starts again. A hello with no FL Studio running is a dead one's:
        the call says that."""
        hello = link.hello()
        if hello is None or hello.get("build") == live.build() or not self._running():
            return None
        return ToolResult.error(
            "FL Studio is running an older copy of the link's script. It loads the new "
            "one when it starts: ask the person to close FL Studio and open the project "
            "again (flstudio, action open), or to press Reload script in FL Studio's "
            "View > Script output.",
            "old_script",
        )

    # -- connect --------------------------------------------------------------------

    def _connect(self, found: install.Install, context: ToolContext) -> ToolResult:
        done: list[str] = []
        if not live.script_installed(found):
            path = live.install_script(found)
            done.append(f"The link's script is in FL Studio's settings ({path}).")
        running = self._running()
        device = live.device_for(found)
        ports = self._ports()
        if not device:
            if running:
                wanted = live.choose_device(found, ports) or "a MIDI input"
                return ToolResult.error(
                    " ".join(done) + (" " if done else "")
                    + "FL Studio is running, and it writes its MIDI settings again when it "
                    "closes, so the link cannot be set from here now. Ask the person to "
                    "close FL Studio, then call connect again. Or the person sets it in FL "
                    f"Studio: Options > MIDI settings > Input > `{wanted}` > Controller "
                    f"type: {live.SCRIPT_NAME} > Enable.",
                    "flstudio_running",
                )
            device = live.choose_device(found, ports)
            if not device:
                return ToolResult.error(
                    "No MIDI port was found to reach FL Studio through. The link uses the "
                    "kernel's own `Midi Through` port (the `snd-seq-dummy` module): once "
                    "the person has it loaded, call connect again. An input that runs "
                    "another controller's script is never taken over.",
                    "no_midi_port",
                )
            live.assign(found, device, runner=self._runner)
            done.append(f"FL Studio runs it for the MIDI input `{device}` from its next start.")
        if live.port_for(device, ports) is None:
            wanted = live.choose_device(found, ports)
            if wanted:
                if running:
                    return ToolResult.error(
                        " ".join(done) + (" " if done else "")
                        + f"The link is set on the MIDI input `{device}`, which is not on "
                        "this machine now, and FL Studio writes its MIDI settings again "
                        "when it closes, so it cannot be moved from here now. Ask the "
                        "person to close FL Studio, then call connect again. Or the "
                        f"person sets it in FL Studio: Options > MIDI settings > Input > "
                        f"`{wanted}` > Controller type: {live.SCRIPT_NAME} > Enable.",
                        "flstudio_running",
                    )
                live.assign(found, wanted, runner=self._runner)
                live.release(found, device, runner=self._runner)
                done.append(
                    f"The MIDI input `{device}` is not on this machine now: FL Studio runs "
                    f"the link's script for `{wanted}` from its next start."
                )
                device = wanted
        if live.port_for(device, ports) is None:
            return ToolResult.error(
                " ".join(done) + (" " if done else "")
                + f"The link is set on the MIDI input `{device}`, which is not on this "
                "machine now, so FL Studio cannot be reached. Once it is back, call "
                "connect again.",
                "no_midi_port",
            )
        if not running:
            done.append(
                "FL Studio is not running: open the project with flstudio (action open). "
                "The link starts with FL Studio."
            )
            return ToolResult(content=" ".join(done))
        link = self._link(found)
        if (stale := self._stale(link)) is not None:
            return stale
        try:
            about = link.call([{"op": "ping"}], cancel=context.cancel)[0]
        except live.LinkError as exc:
            return ToolResult.error(" ".join([*done, str(exc)]), "no_link")
        done.append(
            f"Connected: FL Studio ({about.get('program', '?')}) answers. Read the open "
            "project with action state."
        )
        if str(about.get("program", "")).strip().lower().startswith("trial"):
            done.append(_TRIAL)
        if warning := live.api_warning(about.get("api")):
            done.append(warning)
        done.append(_NOT_LIVE)
        return ToolResult(content=" ".join(done))

    # -- reading --------------------------------------------------------------------

    def _track(
        self, link: live.Link, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        track = _ident(arguments, "track", "track")
        row = link.call([{"op": "track_get", "track": track}], cancel=context.cancel)[0]
        return ToolResult(content=f"{NOTE}\n{_track_text(row)}")

    def _steps(
        self, link: live.Link, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        op: dict[str, Any] = {
            "op": "steps_get", "channel": _ident(arguments, "channel", "steps"),
        }
        if arguments.get("pattern") not in (None, ""):
            op["pattern"] = _ident(arguments, "pattern", "steps")
        return ToolResult(
            content=f"{NOTE}\n"
            + _steps_text(link.call([op], cancel=context.cancel)[0]).strip()
        )

    def _params(
        self, link: live.Link, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        op: dict[str, Any] = {"op": "params_get", **_plugin(arguments, "params")}
        query = str(arguments.get("query") or "").strip()
        if query:
            op["query"] = query
        found = link.call([op], cancel=context.cancel)[0]
        lines = [
            NOTE,
            f"{one_line(found.get('plugin', 'The plugin'))} has {found.get('named', 0)} parameters"
            + (f"; these match `{query}`:" if query else "; the first of them:")
        ]
        lines += [
            f"  {one_line(param['name'])} = {one_line(param['shown']) or '(no figure)'} "
            f"(value {param['value']:g})"
            for param in found.get("params") or []
        ]
        if len(lines) == 1:
            lines.append("  none. Try one word of its name.")
        lines.append("Set one with action set: `params`, its `param` by name and a `value` 0 to 1.")
        return ToolResult(content="\n".join(lines))

    # -- changing -------------------------------------------------------------------

    def _set(
        self, link: live.Link, arguments: Mapping[str, Any], context: ToolContext,
        capacity: int = live.UNDO_CAPACITY,
    ) -> ToolResult:
        ops, labels = _changes(arguments)
        if not ops:
            raise _Asked(
                "Nothing to change: give `tempo`, `time_signature`, `swing`, `channels`, "
                "`mixer`, `patterns`, `params`, `playlist` or `markers`."
            )
        hint = "Cogito: " + ", ".join(labels)
        sent = [*ops, {"op": "hint", "text": hint[:117] + ("..." if len(hint) > 117 else "")}]
        loaded = _loaded(link)
        try:
            # The level before goes in the same request, so nothing can come between it and
            # the change.
            results = link.call([_LEVEL_OP, *sent], cancel=context.cancel)
        except live.Refused as exc:
            if exc.index == 0:
                return ToolResult.error(
                    f"FL Studio refused to read its undo level: {exc.reason}.", "refused"
                )
            if exc.index > 1:
                # Some of it was made: the level it left is the one to undo from.
                done = exc.done[1:]
                self._sleep(_SETTLE_SECONDS)
                try:
                    _lines, reads, answers = _read_back(link, ops[: len(done)], done, context)
                except live.LinkError:
                    self._history = None
                else:
                    self._history = None if _unseen(ops, done, reads, answers) else _mark(
                        _undo_level(exc.done[0]) if exc.done else None,
                        _undo_level(answers[0]), loaded, capacity, reads, answers,
                    )
            return _refused(live.Refused(exc.index - 1, exc.reason, exc.done[1:]), labels)
        except live.NotAnswered as exc:
            self._history = None
            return _maybe_applied(exc)
        before = _undo_level(results[0]) if isinstance(results[0], Mapping) else None
        results = results[1:]
        self._sleep(_SETTLE_SECONDS)
        lines = [f"Changed in FL Studio: {', '.join(labels)}.", NOTE]
        after, reads, answers = None, [], []
        try:
            read, reads, answers = _read_back(link, ops, results, context)
            lines += read
            after = _undo_level(answers[0])
        except live.LinkError as exc:
            lines.append(f"The result could not be read back: {exc}")
        unseen = _unseen(ops, results, reads, answers)
        self._history = None if unseen else _mark(before, after, loaded, capacity, reads, answers)
        lines.append(self._undo_said(before, after, capacity, unseen, ops))
        return ToolResult(content="\n".join(lines))

    def _undo_said(
        self, before: str | None, after: str | None, capacity: int, unseen: str = "",
        ops: list[dict[str, Any]] | None = None,
    ) -> str:
        """How the change can be taken back, said by what FL Studio's history holds of it."""
        if self._history is not None:
            return (
                "The person takes a change back with Ctrl+Z in FL Studio, or you with do "
                "undo while the person has changed nothing since. FL Studio does not tell "
                "the link when the project is saved and opened again, or reverted: do undo "
                "is not safe after either."
            )
        if before is None or after is None:
            return (
                "FL Studio's undo level could not be read, so do undo is not offered for "
                "this change. The person takes a change back with Ctrl+Z in FL Studio."
            )
        no_step = before == after and bool(ops) and all(map(_makes_no_step, ops or []))
        if _full(after, capacity) and not no_step:
            return (
                f"FL Studio's undo history is full ({capacity} steps): it drops its oldest "
                "step for each new one, so its level no longer shows whether this change "
                "made a step, or whether the person makes one after it. So do undo is not "
                "offered for this change. The person takes a change back with Ctrl+Z in FL "
                "Studio; or change it back with set."
            )
        if unseen and before != after:
            return (
                f"This change set {unseen}, which the link cannot read back, so a later do "
                "undo could not check that the change is still as it left it: do undo is "
                "not offered for it. The person takes a change back with Ctrl+Z in FL "
                "Studio; or change it back with set."
            )
        return (
            f"FL Studio kept no undo step for this change ({_NO_STEP_KINDS} make none), "
            "so neither do undo nor Ctrl+Z takes it back: change it back with set."
        )

    def _do(
        self, link: live.Link, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        command = str(arguments.get("command") or "").strip().lower()
        bar = arguments.get("bar")
        if command and command not in _COMMANDS:
            raise _Asked(f"`command` is one of: {', '.join(_COMMANDS)}.")
        if bar is not None and (isinstance(bar, bool) or not isinstance(bar, int) or bar < 1):
            raise _Asked("`bar` is a whole number, counted from 1.")
        if not command and bar is None:
            raise _Asked(f"Give a `command` ({', '.join(_COMMANDS)}) or a `bar` to move to.")
        if command in ("undo", "redo", "save"):
            if bar is not None:
                raise _Asked(f"`bar` moves the play position: it does not go with {command}.")
            ops: list[dict[str, Any]] = [{"op": command}]
        else:
            op: dict[str, Any] = {"op": "transport", "do": command}
            if bar is not None:
                op["bar"] = bar
            ops = [op]
        refusal = self._undo_refusal(link, context) if command == "undo" else None
        if refusal is not None:
            return refusal
        title = ""
        conversation = f"{context.session_id}#{self._conversations}"
        if command == "save" and live.WRITES.waiting(conversation):
            title = self._open_title(link, context)
            if held := live.WRITES.hold(title, conversation):
                return _save_held(held, title)
        redoing = self._redo_is_ours(link, context) if command == "redo" else False
        try:
            link.call(ops, cancel=context.cancel)
        except live.NotAnswered as exc:
            self._history = None
            return _maybe_applied(exc)
        self._sleep(_SAVE_SECONDS if command == "save" else _SETTLE_SECONDS)
        try:
            state = link.call(
                [{"op": "state", "channels": [], "tracks": []}], cancel=context.cancel
            )[0]
        except live.LinkError as exc:
            if command in ("undo", "redo"):
                self._history = None
            return ToolResult(
                content=f"{_done_without_state(command)} "
                f"The state could not be read afterwards: {exc}"
            )
        if command in ("undo", "redo"):
            mark = self._history
            expected = mark.redo_seen[-1] if redoing and mark and mark.redo_seen else None
            self._history = self._reseen(
                link, self._moved(command, redoing, _undo_level(state)), context
            )
            if expected is not None and self._history is not None and (
                self._history.seen != expected
            ):
                return self._not_ours_redone(link, context)
        if command == "save":
            live.WRITES.saved(title)
            said = (
                "FL Studio was asked to save and still shows unsaved changes: it may be "
                "asking the person something (a project never saved needs a name)."
                if state.get("changed") else
                "FL Studio saved the project. Read the file (flstudio, action read) "
                "before you change it there."
            )
        elif command in ("undo", "redo"):
            said = (
                f"FL Studio stepped {'back' if command == 'undo' else 'forward'} in its "
                f"history, now at {state.get('undo', '?')}. It keeps no step for "
                f"{_NO_STEP_KINDS}: read the state to see what changed."
            )
        else:
            said = "Done."
        return ToolResult(content=f"{said}\n{_head_text(state)}")

    @staticmethod
    def _open_title(link: live.Link, context: ToolContext) -> str:
        """The title of the project open in FL Studio now, "" when it has none or cannot be
        asked."""
        try:
            about = link.call([{"op": "ping"}], cancel=context.cancel)[0]
        except live.LinkError:
            return ""
        return str(about.get("title") or "").strip() if isinstance(about, Mapping) else ""

    def _redo_is_ours(self, link: live.Link, context: ToolContext) -> bool:
        """Whether a redo now brings back a step of this tool's change: the history and the
        project stand where that change's undos left them."""
        mark = self._history
        if mark is None or mark.undone <= 0 or _loaded(link) != mark.loaded:
            return False
        level, seen, _why = self._looked(link, mark, context)
        return level == mark.level and seen == mark.seen

    def _not_ours_redone(self, link: live.Link, context: ToolContext) -> ToolResult:
        """A redo that was to bring back a step of the tool's change brought back
        something else: the person made a change after the tool's undo and took it back.
        That step is taken back again at once, and nothing is credited to the tool."""
        self._history = None
        try:
            link.call([{"op": "undo"}], cancel=context.cancel)
        except live.LinkError as exc:
            return ToolResult.error(
                "The redo brought back a step that is not your change (the person changed "
                "something after your undo and took it back), and taking it back again "
                f"failed: {exc}. Read the state (action state) and tell the person: they "
                "take it back with Ctrl+Z in FL Studio.",
                "refused",
            )
        return ToolResult.error(
            "Not redone: the step FL Studio had to redo was not your change (the person "
            "changed something after your undo and took it back), so it was taken back "
            "again at once. Your undone step can no longer be redone: set it again with "
            "set. Read the state (action state).",
            "refused",
        )

    def _moved(self, command: str, ours: bool, level: str | None) -> _Mark | None:
        """The mark after an undo or a redo: the same change, one step further back or
        forward, or nothing known when the step was not one of this tool's."""
        mark = self._history
        if mark is None or level is None:
            return None
        if command == "undo":
            return dataclasses.replace(
                mark, level=level, steps=mark.steps - 1, undone=mark.undone + 1,
                redo_seen=(*mark.redo_seen, mark.seen),
            )
        if not ours:
            return None
        return dataclasses.replace(
            mark, level=level, steps=mark.steps + 1, undone=mark.undone - 1,
            redo_seen=mark.redo_seen[:-1],
        )

    @staticmethod
    def _looked(
        link: live.Link, mark: _Mark, context: ToolContext
    ) -> tuple[str | None, str, str]:
        """FL Studio's undo level now, what the mark's reads show now, and why there is no
        level when it cannot be read. The level is in the first read's answer. A later read
        FL Studio refuses (a channel or track the change touched is gone) shows a project
        that is no longer as the change left it."""
        try:
            answers = link.call(list(mark.reads) or [_LEVEL_OP], cancel=context.cancel)
        except live.Refused as exc:
            first = exc.done[0] if exc.index > 0 and exc.done else None
            if not isinstance(first, Mapping):
                return None, "", one_line(str(exc))
            level = _undo_level(first)
            return level, _GONE, "" if level else "FL Studio gave no undo level."
        except live.LinkError as exc:
            return None, "", one_line(str(exc))
        level = _undo_level(answers[0]) if answers and isinstance(answers[0], Mapping) else None
        return level, _seen(answers), "" if level else "FL Studio gave no undo level."

    def _reseen(
        self, link: live.Link, mark: _Mark | None, context: ToolContext
    ) -> _Mark | None:
        """The mark after an undo or a redo, holding what the project shows now: the next
        undo or redo checks against that."""
        if mark is None:
            return None
        level, seen, _why = self._looked(link, mark, context)
        if level != mark.level:
            return None
        return dataclasses.replace(mark, seen=seen)

    def _undo_refusal(self, link: live.Link, context: ToolContext) -> ToolResult | None:
        """An undo takes back the last step of FL Studio's history, whoever made it: it
        goes only while the history is where this tool's last change left it."""
        if self._history is None:
            return ToolResult.error(
                "Not undone: nothing was changed from here that is known to be the last "
                "step, so an undo could take back the person's own work. Read the state "
                "(action state). The person takes back a step with Ctrl+Z in FL Studio.",
                "refused",
            )
        if self._history.steps <= 0:
            return ToolResult.error(
                "Not undone: every step your last change made is already taken back, and "
                "another undo would take back the person's own work, not yours. Read the "
                "state (action state). The person takes a step back with Ctrl+Z in FL Studio.",
                "refused",
            )
        if _loaded(link) != self._history.loaded:
            return ToolResult.error(
                "Not undone: FL Studio loaded another project (or was restarted) since your "
                "last change, and its history is not the one that change is in. Read the "
                "state (action state). The person takes a step back with Ctrl+Z in FL Studio.",
                "refused",
            )
        now, seen, why = self._looked(link, self._history, context)
        if now is None:
            return ToolResult.error(
                "Not undone: FL Studio's undo history could not be read to check that it is "
                f"where your last change left it ({why}). Read the state (action state) and "
                "try again. The person takes a step back with Ctrl+Z in FL Studio.",
                "refused",
            )
        if now == self._history.level:
            if self._history.seen and seen == self._history.seen:
                return None
            return ToolResult.error(
                "Not undone: the project is no longer as your last change left it, though "
                "FL Studio's undo level reads the same: the person may have changed "
                "something since, even with no undo step (FL Studio keeps none for some "
                "changes, such as a mute or a name), taken your change back and made one "
                "of their own, or opened another project. An undo would take back their "
                "work, or not yours alone. Read the state (action state). The person takes "
                "a step back with Ctrl+Z in FL Studio.",
                "refused",
            )
        return ToolResult.error(
            "Not undone: FL Studio's undo history is not where your last change left it "
            f"(it was {self._history.level}, it is {now}), so the person has "
            "changed or undone something since, and an undo would take back their work, not "
            "yours. Read the state (action state). The person takes a step back with Ctrl+Z "
            "in FL Studio.",
            "refused",
        )


# -- what was asked ----------------------------------------------------------------------

def _maybe_applied(exc: live.NotAnswered) -> ToolResult:
    """The request went out and FL Studio did not answer: it may have run it, so the
    model reads before it sends the same change again."""
    return ToolResult.error(
        f"{exc.reason} The change may already be applied in FL Studio: read the state "
        "(action state) before you send it again, or it is made twice.",
        "no_link",
    )


def _save_held(held: list[str], title: str) -> ToolResult:
    """A save is held once after `flstudio` wrote a file the open project may be. FL Studio
    names its project only by title, so what it is open on is said as a possibility."""
    names = ", ".join(held)
    if title:
        which = (
            f"and the project open in FL Studio is titled `{one_line(title)}`, which may be "
            "that file. If it is,"
        )
    else:
        which = "and FL Studio does not say which project is open. If it is that file,"
    return ToolResult.error(
        f"Not saved yet: `flstudio` changed {names} after FL Studio last loaded it, {which} "
        "FL Studio's copy is older, and saving it would put that copy over the file. Load "
        "the file again first (flstudio, action open, which asks the person about unsaved "
        "changes). If saving FL Studio's copy is what is wanted, send do save again.",
        "stale_file",
    )


@dataclasses.dataclass(frozen=True, slots=True)
class _Mark:
    """What FL Studio's undo history holds of this tool's last change."""

    #: Where the history stands while nobody else has touched it.
    level: str
    #: The steps of that change an undo may still take back.
    steps: int
    #: The steps of it already taken back, which a redo brings back.
    undone: int = 0
    #: When the script last told Cogito it loaded a project (hello.json's `time`). FL
    #: Studio 2026.2 under Wine calls the script only when it starts, never on a project
    #: load (2026-12-02), so this tells a restart only.
    loaded: Any = None
    #: The reads that show what the change set, and what they showed (`_seen`). Another
    #: project, or the person's undo of the change and a new edit, can bring back the
    #: level's text; these then read differently. A change that set something these cannot
    #: read (a colour) leaves no mark. Not seen: the same project saved and opened again,
    #: or reverted, which reads as before and restarts the history.
    reads: tuple[dict[str, Any], ...] = ()
    seen: str = ""
    #: What the reads showed before each of its undone steps was taken back, the last
    #: first to redo: a redo of the tool's step must show it again. The person's own
    #: change, made and taken back after the tool's undo, reads as the undo left it.
    redo_seen: tuple[str, ...] = ()


#: FL Studio words its undo level "N/M": M is how long the history is, N counts back from
#: the newest step (1). As FL Studio 2026.2 answered on 2026-12-02.
_POSITION = re.compile(r"(\d+)\s*/\s*(\d+)")


def _steps_made(before: str | None, after: str) -> int | None:
    """How many undo steps a change added, from the level before and the level after it:
    the history grows by one entry for each. 0 when FL Studio kept none (see
    `_makes_no_step`), None when the levels cannot be compared."""
    if before is None:
        return None
    if before == after:
        return 0
    then, now = _POSITION.search(before), _POSITION.search(after)
    if then is None or now is None:
        return 1
    # A new step drops the steps there were to redo: of "N/M", M - N + 1 entries stay.
    kept = int(then.group(2)) - int(then.group(1)) + 1
    return max(int(now.group(2)) - kept, 1)


def _full(level: str, capacity: int) -> bool:
    """Whether the history is as long as FL Studio keeps it. Then a new step drops the
    oldest and the level reads the same ("1/100" stays "1/100"), so the level shows no
    step made after it, by the tool or by the person."""
    position = _POSITION.search(level)
    return position is not None and int(position.group(2)) >= capacity


def _mark(
    before: str | None, after: str | None, loaded: Any, capacity: int,
    reads: list[dict[str, Any]], answers: list[Any],
) -> _Mark | None:
    """The mark a change leaves, or None when it left no step to undo, the levels are not
    known, or the history is full after it."""
    if after is None or _full(after, capacity):
        return None
    steps = _steps_made(before, after)
    if not steps:
        return None
    return _Mark(
        level=after, steps=steps, loaded=loaded, reads=tuple(reads), seen=_seen(answers)
    )


#: What a state answer holds that stays as it is until someone changes the project: not
#: the play position, the selection, the undo level or the unsaved flag.
_KEPT = (
    "tempo", "ppq", "bar", "swing", "channel_count", "track_count", "patterns", "markers",
    "channels", "mixer",
)


#: What a check sees when a read of the change can no longer be made: never a mark's `seen`.
_GONE = "(gone)"


def _seen(answers: list[Any]) -> str:
    """What a change's reads show, as text to compare: the first is a state answer, the
    rest whole (a mixer track in full, a channel's steps)."""
    first = answers[0] if answers and isinstance(answers[0], Mapping) else {}
    kept = {key: first.get(key) for key in _KEPT}
    return json.dumps([kept, list(answers[1:])], sort_keys=True, default=str)


def _loaded(link: live.Link) -> Any:
    """When the script last said FL Studio loaded a project, or None."""
    return (link.hello() or {}).get("time")


def _undo_level(state: Mapping[str, Any]) -> str | None:
    level = state.get("undo")
    return None if level in (None, "") else str(level)


def _done_without_state(command: str) -> str:
    if command == "save":
        return "FL Studio was asked to save; whether it finished is not known."
    if command in ("undo", "redo"):
        return f"FL Studio stepped {'back' if command == 'undo' else 'forward'} in its history."
    return "Done."


_TRIAL = (
    "This FL Studio is a trial: a project it saves does not open again until FL Studio is "
    "registered, so nothing is saved from here."
)


def _ident(item: Mapping[str, Any], key: str, what: str) -> int | str:
    """A thing named by its number or its name."""
    value = item.get(key)
    if isinstance(value, bool) or value in (None, ""):
        raise _Asked(f"`{what}`: say which with `{key}` (its name or its number).")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return str(value).strip()


def _number(
    item: Mapping[str, Any], key: str, what: str, low: float, high: float
) -> float | None:
    value = item.get(key)
    if value is None or value == "":
        return None
    try:
        if isinstance(value, bool):
            raise ValueError
        number = float(value)
    except (TypeError, ValueError):
        raise _Asked(f"`{what}`: `{key}` is a number from {low:g} to {high:g}.") from None
    if not low <= number <= high:
        raise _Asked(f"`{what}`: `{key}` is from {low:g} to {high:g}; {number:g} is not.")
    return number


def _whole(item: Mapping[str, Any], key: str, what: str, low: int, high: int) -> int | None:
    number = _number(item, key, what, low, high)
    if number is None:
        return None
    if not number.is_integer():
        raise _Asked(f"`{what}`: `{key}` is a whole number from {low} to {high}.")
    return int(number)


def _flag(item: Mapping[str, Any], key: str, what: str) -> bool | None:
    value = item.get(key)
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    word = str(value).strip().lower()
    if word in ("true", "yes", "on", "1"):
        return True
    if word in ("false", "no", "off", "0"):
        return False
    raise _Asked(f"`{what}`: `{key}` is true or false.")


def _color(item: Mapping[str, Any], what: str) -> int | None:
    value = item.get("color")
    if value in (None, ""):
        return None
    text = str(value).strip().lstrip("#")
    if len(text) != 6 or any(character not in string.hexdigits for character in text):
        raise _Asked(f"`{what}`: `color` is six hex digits, like `#3a86ff`.")
    return int(text, 16)


def _volume(item: Mapping[str, Any], what: str, top: float) -> float | None:
    """`volume` in decibels; `off` closes the fader."""
    value = item.get("volume")
    if value is None or value == "":
        return None
    if isinstance(value, str):
        word = value.strip().lower().removesuffix("db").strip()
        if word in ("off", "-inf", "-infinity", "silent"):
            return units.SILENT_DB
        value = word
    try:
        if isinstance(value, bool):
            raise ValueError
        number = float(value)
    except (TypeError, ValueError):
        raise _Asked(f"`{what}`: `volume` is in dB, like -6, or `off`.") from None
    if number > top + 0.05:
        raise _Asked(
            f"`{what}`: `volume` is in dB and goes up to {top:.1f} here (0 is unity); "
            f"{number:g} is above that."
        )
    return max(number, units.SILENT_DB)


def _name(item: Mapping[str, Any], key: str, what: str) -> str | None:
    value = item.get(key)
    if value in (None, ""):
        return None
    text = str(value).strip()
    if not text or len(text) > 80:
        raise _Asked(f"`{what}`: `{key}` is a name of at most 80 characters.")
    return text


#: What each list's items may hold. The definition declares only the first of each.
_KEYS: dict[str, tuple[str, ...]] = {
    "channels": ("channel", "volume", "pan", "mute", "solo", "mixer", "rename", "color"),
    "mixer": (
        "track", "volume", "pan", "mute", "solo", "rename", "color", "effects_on", "eq",
        "sends", "effects",
    ),
    "eq": ("band", "gain", "freq", "width"),
    "sends": ("to", "level", "off"),
    "effects": ("slot", "mix"),
    "patterns": (
        "pattern", "rename", "channel", "steps", "length", "select", "clone", "color",
    ),
    "params": ("param", "value", "channel", "track", "slot"),
    "playlist": ("track", "rename", "mute", "solo", "color"),
    "markers": ("bar", "name"),
}
#: Other words a model writes for a key.
_ALSO = {"name": "rename", "colour": "color", "frequency": "freq", "mixer_track": "mixer"}


def _items(raw: Any, what: str) -> list[Mapping[str, Any]]:
    """The items of one list, each holding only keys that list takes."""
    if raw in (None, ""):
        return []
    if isinstance(raw, Mapping):
        raw = [raw]
    if not isinstance(raw, list) or not all(isinstance(item, Mapping) for item in raw):
        raise _Asked(f"`{what}` is a list of objects.")
    if len(raw) > _MAX_ITEMS:
        raise _Asked(f"`{what}` holds {len(raw)} items; {_MAX_ITEMS} at most in one call.")
    allowed = _KEYS[what]
    items = []
    for item in raw:
        named: dict[str, Any] = {}
        for key, value in item.items():
            key = key if key in allowed else _ALSO.get(str(key), str(key))
            if key not in allowed:
                raise _Asked(
                    f"`{what}`: `{key}` is not something to set there. It takes: "
                    f"{', '.join(allowed)}."
                )
            named.setdefault(key, value)
        items.append(named)
    return items


def _plugin(item: Mapping[str, Any], what: str) -> dict[str, Any]:
    """Where a plugin is: a channel's own, or an effect slot of a mixer track."""
    if item.get("channel") not in (None, ""):
        if item.get("track") not in (None, ""):
            raise _Asked(f"`{what}`: give a `channel`, or a `track` and a `slot`, not both.")
        return {"channel": _ident(item, "channel", what)}
    if item.get("track") in (None, ""):
        raise _Asked(
            f"`{what}`: say where the plugin is: a `channel` (its instrument), or a mixer "
            "`track` and the effect's `slot`."
        )
    return {
        "track": _ident(item, "track", what),
        "slot": _whole(item, "slot", what, 1, _SLOTS) or 1,
    }


def _signature(raw: Any) -> tuple[int, int]:
    parts = str(raw).replace(" ", "").split("/")
    try:
        numerator, denominator = int(parts[0]), int(parts[1])
        if len(parts) != 2 or not units.valid_signature(numerator, denominator):
            raise ValueError
    except (ValueError, IndexError):
        raise _Asked("`time_signature` is like `4/4`: 1 to 16 over 2, 4, 8 or 16.") from None
    return numerator, denominator


def _changes(arguments: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """The script's operations for a `set`, and what each is called in the answer."""
    ops: list[dict[str, Any]] = []
    labels: list[str] = []

    def add(op: dict[str, Any], label: str) -> None:
        ops.append(op)
        labels.append(label)

    tempo = _number(arguments, "tempo", "set", *units.TEMPO_RANGE)
    if tempo is not None:
        add({"op": "tempo", "bpm": tempo}, f"tempo {tempo:g}")
    if arguments.get("time_signature") not in (None, ""):
        numerator, denominator = _signature(arguments["time_signature"])
        add(
            {"op": "signature", "numerator": numerator, "denominator": denominator},
            f"time signature {numerator}/{denominator}",
        )
    swing = _number(arguments, "swing", "set", 0, 100)
    if swing is not None:
        add({"op": "swing", "amount": swing / 100.0}, f"swing {swing:g}%")
    for item in _items(arguments.get("patterns"), "patterns"):
        _pattern_ops(item, add)
    for item in _items(arguments.get("channels"), "channels"):
        add(_channel_op(item), f"channel `{_ident(item, 'channel', 'channels')}`")
    for item in _items(arguments.get("mixer"), "mixer"):
        add(_mixer_op(item), f"mixer track `{_ident(item, 'track', 'mixer')}`")
    for item in _items(arguments.get("params"), "params"):
        value = _number(item, "value", "params", 0, 1)
        if value is None or item.get("param") in (None, ""):
            raise _Asked("`params`: each needs a `param` (its name) and a `value` from 0 to 1.")
        add(
            {"op": "param", **_plugin(item, "params"), "param": _ident(item, "param", "params"),
             "value": value},
            f"parameter `{item['param']}`",
        )
    for item in _items(arguments.get("playlist"), "playlist"):
        add(_playlist_op(item), f"playlist track {item.get('track')}")
    for item in _items(arguments.get("markers"), "markers"):
        bar, name = _whole(item, "bar", "markers", 1, 9999), _name(item, "name", "markers")
        if bar is None or name is None:
            raise _Asked("`markers`: each needs a `bar` and a `name`.")
        add({"op": "marker", "bar": bar, "name": name}, f"marker `{name}`")
    return ops, labels


def _keep(op: dict[str, Any], key: str, value: Any) -> None:
    if value is not None:
        op[key] = value


def _channel_op(item: Mapping[str, Any]) -> dict[str, Any]:
    what = "channels"
    op: dict[str, Any] = {"op": "channel", "channel": _ident(item, "channel", what)}
    volume = _volume(item, what, units.CHANNEL_MAX_DB)
    _keep(op, "volume", None if volume is None else round(units.channel_fader(volume), 5))
    pan = _number(item, "pan", what, -100, 100)
    _keep(op, "pan", None if pan is None else pan / 100.0)
    _keep(op, "mute", _flag(item, "mute", what))
    _keep(op, "solo", _flag(item, "solo", what))
    _keep(op, "route", _whole(item, "mixer", what, 0, 999))
    _keep(op, "name", _name(item, "rename", what))
    _keep(op, "color", _color(item, what))
    if len(op) == 2:
        raise _Asked(
            f"`channels`: nothing to change for `{op['channel']}`. Give `volume`, `pan`, "
            "`mute`, `solo`, `mixer`, `rename` or `color`."
        )
    return op


def _mixer_op(item: Mapping[str, Any]) -> dict[str, Any]:
    what = "mixer"
    op: dict[str, Any] = {"op": "mixer", "track": _ident(item, "track", what)}
    volume = _volume(item, what, units.MIXER_MAX_DB)
    _keep(op, "volume", None if volume is None else round(units.mixer_fader(volume), 5))
    pan = _number(item, "pan", what, -100, 100)
    _keep(op, "pan", None if pan is None else pan / 100.0)
    _keep(op, "mute", _flag(item, "mute", what))
    _keep(op, "solo", _flag(item, "solo", what))
    _keep(op, "effects_on", _flag(item, "effects_on", what))
    _keep(op, "name", _name(item, "rename", what))
    _keep(op, "color", _color(item, what))
    bands = []
    for band in _items(item.get("eq"), "eq"):
        number = _whole(band, "band", "eq", 1, 3)
        if number is None:
            raise _Asked("`eq`: each band says which with `band`, 1 to 3.")
        row: dict[str, Any] = {"band": number}
        gain = _number(band, "gain", "eq", -units.EQ_GAIN_DB, units.EQ_GAIN_DB)
        _keep(row, "gain", None if gain is None else round(units.eq_gain(gain), 5))
        freq = _number(band, "freq", "eq", units.EQ_LOW_HZ, units.EQ_HIGH_HZ)
        _keep(row, "freq", None if freq is None else round(units.eq_frequency(freq), 5))
        width = _number(band, "width", "eq", 0, 100)
        _keep(row, "width", None if width is None else width / 100.0)
        if len(row) == 1:
            raise _Asked(f"`eq`: band {number} needs a `gain` (dB), a `freq` (Hz) or a `width`.")
        bands.append(row)
    if bands:
        op["eq"] = bands
    sends = []
    for send in _items(item.get("sends"), "sends"):
        row = {"to": _ident(send, "to", "sends"), "on": not _flag(send, "off", "sends")}
        level = _number(send, "level", "sends", 0, 125)
        if level is not None and row["on"]:
            row["level"] = round(units.send_level(level), 5)
        sends.append(row)
    if sends:
        op["sends"] = sends
    effects = []
    for effect in _items(item.get("effects"), "effects"):
        slot, mix = _whole(effect, "slot", "effects", 1, _SLOTS), _number(
            effect, "mix", "effects", 0, 100
        )
        if slot is None or mix is None:
            raise _Asked("`effects`: each needs its `slot` (1 to 10) and a `mix` from 0 to 100.")
        effects.append({"slot": slot, "mix": mix / 100.0})
    if effects:
        op["effects"] = effects
    if len(op) == 2:
        raise _Asked(
            f"`mixer`: nothing to change for track `{op['track']}`. Give `volume`, `pan`, "
            "`mute`, `solo`, `rename`, `color`, `eq`, `sends`, `effects` or `effects_on`."
        )
    return op


def _pattern_ops(item: Mapping[str, Any], add: Callable[[dict[str, Any], str], None]) -> None:
    what = "patterns"
    which = _ident(item, "pattern", what)
    new = isinstance(which, str) and which.lower() == "new"
    op: dict[str, Any] = {"op": "pattern", "pattern": "new" if new else which}
    _keep(op, "name", _name(item, "rename", what))
    _keep(op, "length", _whole(item, "length", what, 0, 512))
    _keep(op, "color", _color(item, what))
    if _flag(item, "clone", what):
        op["clone"] = True
    grid = item.get("steps")
    hits: list[int | None] = []
    if grid not in (None, ""):
        if item.get("channel") in (None, ""):
            raise _Asked("`patterns`: `steps` are one channel's: say which with `channel`.")
        try:
            hits = notes.grid(str(grid))
        except score.ScoreError as exc:
            raise _Asked(str(exc)) from None
        if not hits:
            raise _Asked("`patterns`: `steps` is empty. Write `................` to clear a bar.")
    # Steps are written into the selected pattern, so a pattern with steps is selected.
    if _flag(item, "select", what) or hits:
        op["select"] = True
    shown = op.get("name") or ("a new pattern" if new else which)
    if new or any(key not in ("op", "pattern", "select") for key in op):
        add(op, f"pattern `{shown}`")
    elif "select" in op:
        add(op, f"pattern `{which}` selected")
    else:
        raise _Asked(
            f"`patterns`: nothing to change for `{which}`. Give `rename`, `steps` with a "
            "`channel`, `length`, `select` or `clone`."
        )
    if not hits:
        return
    channel = _ident(item, "channel", what)
    add(
        {
            # No `pattern`: the one the operation before this selected.
            "op": "steps_set", "channel": channel, "count": len(hits),
            "cells": [
                [step, None, velocity] for step, velocity in enumerate(hits)
                if velocity is not None
            ],
        },
        f"steps of `{channel}` in `{shown}`",
    )


def _playlist_op(item: Mapping[str, Any]) -> dict[str, Any]:
    what = "playlist"
    track = _whole(item, "track", what, 1, _PLAYLIST_TRACKS)
    if track is None:
        raise _Asked("`playlist`: each says which with `track`, its number from 1.")
    op: dict[str, Any] = {"op": "playlist", "playlist": track}
    _keep(op, "name", _name(item, "rename", what))
    _keep(op, "mute", _flag(item, "mute", what))
    _keep(op, "solo", _flag(item, "solo", what))
    _keep(op, "color", _color(item, what))
    if len(op) == 2:
        raise _Asked(
            f"`playlist`: nothing to change for track {track}. Give `rename`, `mute`, "
            "`solo` or `color`."
        )
    return op


#: The kinds of change FL Studio 2026.2 kept no undo step for, in words.
_NO_STEP_KINDS = (
    "the time signature, a mixer track's equalizer, mute and name, a pattern's name and "
    "selection and a playlist track's name and mute"
)


def _makes_no_step(op: Mapping[str, Any]) -> bool:
    """Whether FL Studio 2026.2 kept no undo step for this operation (2026-12-02): the
    time signature, a mixer track's equalizer, mute and name, a pattern's name, a playlist
    track's name and mute. A pattern's selection was not measured alone: a steps write that
    selected its pattern made one step in all, the steps' own (2026-12-02). Taken as none,
    the worst said is to set it back with set, never a Ctrl+Z that could take another step."""
    keys = set(op) - {"op"}
    kind = op["op"]
    if kind == "signature":
        return True
    if kind == "mixer":
        return keys - {"track"} <= {"eq", "mute", "name"}
    if kind == "pattern":
        return op.get("pattern") != "new" and keys - {"pattern"} <= {"name", "select"}
    if kind == "playlist":
        return keys - {"playlist"} <= {"name", "mute"}
    return False


def _unseen(
    ops: list[dict[str, Any]], results: list[Any],
    reads: Sequence[Mapping[str, Any]] = (), answers: Sequence[Any] = (),
) -> str:
    """What a change set that no read of the link shows, "" when it can all be read back.
    The link reads no colour, no playlist track (its name, mute or solo), no parameter
    without a name, and no parameter its read by name did not reach (it lists 200)."""
    done = list(zip(ops, results, strict=False))
    if any("color" in op for op, _result in done):
        return "a colour"
    if any(op["op"] == "playlist" for op, _result in done):
        return "a playlist track's name, mute or solo"
    if any(
        op["op"] == "param" and not (isinstance(result, Mapping) and result.get("param"))
        for op, result in done
    ):
        return "a plugin parameter with no name"
    for read, answer in zip(reads, answers, strict=False):
        if read.get("op") != "params_get":
            continue
        found = answer.get("params") if isinstance(answer, Mapping) else None
        if not any(
            isinstance(row, Mapping) and row.get("name") == read.get("query")
            for row in found or []
        ):
            return "a plugin parameter its read by name does not reach"
    return ""


def _refused(exc: live.Refused, labels: list[str]) -> ToolResult:
    index = exc.index
    which = labels[index] if index < len(labels) else "the request"
    lines = [f"FL Studio refused {which}: {exc.reason}."]
    if index:
        lines.append(f"Made before it: {', '.join(labels[:index])}.")
    if labels[index + 1:]:
        lines.append(f"Not run: {', '.join(labels[index + 1:])}.")
    return ToolResult.error(" ".join(lines), "refused")


# -- what FL Studio shows after ----------------------------------------------------------


def _read_back(
    link: live.Link, ops: list[dict[str, Any]], results: list[Any], context: ToolContext
) -> tuple[list[str], list[dict[str, Any]], list[Any]]:
    """Read from FL Studio what the changes left, in FL Studio's own figures: the lines
    said, the reads made and their answers (the first a state answer)."""
    channels: list[int] = []
    tracks: list[int] = []
    detailed: list[int] = []
    #: Each (channel, pattern) a change wrote steps in, and the most steps it wrote there:
    #: a write can run past the pattern's length.
    stepped: dict[tuple[int, int], int] = {}
    params: list[dict[str, Any]] = []
    said: list[str] = []
    patterns = False
    for op, result in zip(ops, results, strict=False):
        result = result if isinstance(result, dict) else {}
        kind = op["op"]
        if kind == "channel" and result.get("channel") not in channels:
            channels.append(result.get("channel"))
        elif kind == "mixer":
            index = result.get("track")
            if index not in tracks:
                tracks.append(index)
            if any(key in op for key in ("eq", "sends", "effects", "effects_on")):
                detailed.append(index)
        elif kind == "pattern":
            patterns = True
        elif kind == "steps_set":
            pair = (result.get("channel"), result.get("pattern"))
            stepped[pair] = max(stepped.get(pair, 0), int(op.get("count") or 0))
        elif kind == "param":
            where = {key: op[key] for key in ("channel", "track", "slot") if key in op}
            if result.get("param"):
                params.append({
                    "op": "params_get", **where, "query": str(result["param"]), "limit": 200,
                })
            said.append(
                f"{one_line(result.get('plugin', 'Plugin'))}: "
                f"{one_line(result.get('param'))} = "
                f"{one_line(result.get('shown')) or '(no figure)'} "
                f"(value {result.get('value', 0):g})"
            )
        elif kind == "playlist":
            flags = [word for word in ("muted", "solo") if result.get(word)]
            said.append(
                f"Playlist track {result.get('playlist')} {one_line(result.get('name', ''))}"
                + (f", {', '.join(flags)}" if flags else "")
            )
        elif kind == "marker":
            said.append(f"Markers: {_marker_names(result.get('markers'))}")
    reads: list[dict[str, Any]] = [
        {"op": "state", "channels": [n for n in channels if isinstance(n, int)],
         "tracks": [n for n in tracks if isinstance(n, int) and n not in detailed]},
    ]
    reads += [{"op": "track_get", "track": index} for index in detailed if isinstance(index, int)]
    reads += [
        {"op": "steps_get", "channel": channel, "pattern": pattern, "count": count}
        for (channel, pattern), count in stepped.items() if isinstance(channel, int)
    ]
    reads += params
    answers = link.call(reads, cancel=context.cancel)
    state, rest = answers[0], answers[1:]
    lines = [_head_text(state)]
    if patterns:
        lines.append(_patterns_text(state))
    lines += [_channel_text(row) for row in state.get("channels") or []]
    lines += [_mixer_text(row) for row in state.get("mixer") or []]
    for answer in rest:
        if "params" in answer:
            continue  # said from the change's own answer
        lines.append(_steps_text(answer) if "cells" in answer else _track_text(answer))
    return lines + said, reads, answers


def _db(value: Any) -> str:
    return "closed" if value is None else f"{value:.1f} dB"


def _pan(value: Any) -> str:
    percent = round(float(value or 0.0) * 100)
    if not percent:
        return ""
    return f"pan {abs(percent)}% {'left' if percent < 0 else 'right'}"


def _joined(parts: list[str]) -> str:
    return ", ".join(part for part in parts if part)


def _channel_text(row: Mapping[str, Any]) -> str:
    kind = row.get("plugin") or row.get("kind") or "channel"
    return f"  Channel {row.get('number')} {one_line(row.get('name'))}: " + _joined([
        one_line(kind), _db(row.get("db")), _pan(row.get("pan")),
        "muted" if row.get("muted") else "", "solo" if row.get("solo") else "",
        f"through mixer track {row.get('mixer')}",
    ])


def _mixer_text(row: Mapping[str, Any]) -> str:
    effects = ", ".join(
        f"{effect.get('slot')} {one_line(effect.get('name'))}"
        for effect in row.get("effects") or []
    )
    return f"  Mixer track {row.get('track')} {one_line(row.get('name'))}: " + _joined([
        _db(row.get("db")), _pan(row.get("pan")),
        "muted" if row.get("muted") else "", "solo" if row.get("solo") else "",
        f"effects: {effects}" if effects else "",
    ])


def _track_text(row: Mapping[str, Any]) -> str:
    lines = [_mixer_text({**row, "effects": []}).strip()]
    bands = [
        f"band {band.get('band')} {band.get('gain_db', 0):+.1f} dB at "
        f"{band.get('freq_hz', 0):.0f} Hz (width {round(float(band.get('width', 0)) * 100)}%)"
        for band in row.get("eq") or []
    ]
    if bands:
        lines.append("  Equalizer: " + ", ".join(bands))
    effects = [
        f"{effect.get('slot')} {one_line(effect.get('name'))} (mix "
        f"{round(float(effect.get('mix', 1.0)) * 100)}%)"
        for effect in row.get("effects") or []
    ]
    if effects or row.get("effects_on") is False:
        switched = "" if row.get("effects_on", True) else " (all switched off)"
        lines.append("  Effects" + switched + ": " + (", ".join(effects) or "none"))
    # A send at level 0 carries nothing: FL Studio's older projects have four on every track.
    sends = [
        f"to {send.get('to')} {one_line(send.get('name'))} (level "
        f"{round(units.send_percent(float(send.get('level', 0))))}%)"
        for send in row.get("sends") or [] if float(send.get("level", 0)) > 0
    ]
    lines.append("  Sends: " + (", ".join(sends) or "none"))
    return "\n".join(lines)


def _steps_text(found: Mapping[str, Any]) -> str:
    count = int(found.get("count") or 16)
    cells = ["."] * count
    pitched = []
    for step, pitch, velocity in found.get("cells") or []:
        if 0 <= step < count:
            cells[step] = "X" if velocity > notes.LOUD else "x"
            if pitch != notes.HIT:
                pitched.append(f"step {step + 1} {score.name_of(pitch - score.MIDI_OFFSET)}")
    text = (
        f"  Steps of channel {found.get('number')} {one_line(found.get('channel'))} in "
        f"pattern {found.get('pattern')} {one_line(found.get('name'))}: `{''.join(cells)}`"
    )
    if pitched:
        text += f" (pitches: {', '.join(pitched)}; the rest play the sound as it is)"
    return text


def _patterns_text(state: Mapping[str, Any]) -> str:
    rows = state.get("patterns") or []
    shown = ", ".join(
        f"{row.get('number')} {one_line(row.get('name'))} ({row.get('length')} steps)"
        for row in rows[:_SHOWN_PATTERNS]
    )
    more = f" and {len(rows) - _SHOWN_PATTERNS} more" if len(rows) > _SHOWN_PATTERNS else ""
    return f"Patterns (selected: {state.get('pattern')}): {shown or 'none'}{more}"


def _head_text(state: Mapping[str, Any]) -> str:
    ppq = float(state.get("ppq") or 96)
    beats = float(state.get("bar") or ppq * 4) / ppq
    swing = round(float(state.get("swing") or 0.0) * 100)
    moving = "Recording" if state.get("recording") and state.get("playing") else (
        "Playing" if state.get("playing") else "Stopped"
    )
    return (
        f"FL Studio ({state.get('program', '?')}): {float(state.get('tempo') or 0):g} bpm, "
        f"{beats:g} beats a bar" + (f", swing {swing}%" if swing else "") + ". "
        f"{moving} at {state.get('position', '?')}, "
        f"{'song' if state.get('song_mode') else 'pattern'} mode, "
        f"{state.get('length_bars', '?')} bars long. "
        f"{'Unsaved changes' if state.get('changed') else 'Nothing unsaved'}; undo history "
        f"at {state.get('undo', '?')}."
    )


def _marker_names(markers: Any) -> str:
    return ", ".join(one_line(name) for name in markers or ()) or "none"


def _state_text(state: Mapping[str, Any]) -> str:
    lines = [NOTE, _head_text(state)]
    if state.get("trial"):
        lines.append(_TRIAL)
    lines.append(_patterns_text(state))
    rack = state.get("channels") or []
    total = int(state.get("channel_count") or len(rack))
    lines.append(f"Channels ({total}):" if rack else "Channels: none")
    lines += [_channel_text(row) for row in rack]
    if total > len(rack):
        lines.append(f"  ... and {total - len(rack)} more.")
    tracks = state.get("mixer") or []
    lines.append(
        f"Mixer ({state.get('track_count', '?')} tracks; the ones nothing uses are left out):"
    )
    lines += [_mixer_text(row) for row in tracks]
    markers = state.get("markers") or []
    if markers:
        lines.append(f"Markers: {_marker_names(markers)}")
    lines.append(
        "FL Studio does not tell which file this is: the one last opened with flstudio, "
        "or ask the person."
    )
    return "\n".join(lines)
