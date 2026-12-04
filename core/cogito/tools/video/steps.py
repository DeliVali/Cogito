"""The model's steps, as the batch of commands OpenShot applies.

OpenShot's `edit apply` takes an ordered list of its own edits, checks all of them on a
copy of the project before touching it, and applies them as one undo step (its guide,
"Applying a batch of edits"). A step here is one of those edits written flat:

    {"method": "clip.add", "as": "c", "file_id": "$v", "track": 1, "position": 0}

and this module turns it into OpenShot's `{"method", "params", "as"}` without changing
what it means. What it does for the model, each a thing it would otherwise get wrong:

- `"$v"` (or the bare name) where an id goes is the result of the earlier step named `v`,
  written as OpenShot's `{"$ref": "v.id"}`;
- `track` 1, 2, 3... counted from the bottom is the project's layer number;
- a path is read from the project folder;
- `clip.set` may give its properties beside `id` instead of inside `values`.

One step is not OpenShot's: `cut` takes stretches out of the timeline and closes the gaps
(`_cut`). OpenShot has split, remove and move; taking out ten silences with them is forty
commands whose ids and positions depend on each other, which is arithmetic, so it is done
here, from the timeline as it is.
"""

from __future__ import annotations

import difflib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from cogito.tools.project_files import resolve_path

__all__ = [
    "CUT", "EDITS", "GUIDE", "Item", "StepError", "Timeline", "batches", "build", "number",
    "prepared", "resolved", "timeline_of",
]

#: OpenShot's bound on one batch (service.py, "Provide 1..256 commands").
MAX_COMMANDS = 256
CUT = "cut"

_KEYFRAME_OPS = ("set", "remove", "clear", "transform", "copy", "paste")
#: The edits a batch may hold: OpenShot's own set (service.py MUTATIONS at v4.1.1).
EDITS = frozenset(
    {
        "file.import", "file.remove",
        "clip.add", "clip.set", "clip.remove", "clip.adjust", "clip.fade", "clip.split",
        "clip.motion", "clip.look", "clip.speed", "clip.repeat", "clip.waveform",
        "transition.add", "transition.set", "transition.remove",
        "effect.add", "effect.set", "effect.remove",
        "text.add", "text.set", "text.reset",
        "project.profile.set",
    }
    | {
        f"{kind}.keyframe.{op}"
        for kind in ("clip", "transition", "effect")
        for op in _KEYFRAME_OPS
    }
)

#: Other names a model writes for an edit.
_METHODS = {
    "import": "file.import", "file.add": "file.import", "file.delete": "file.remove",
    "clip.delete": "clip.remove", "clip.cut": "clip.split", "clip.move": "clip.set",
    "clip.trim": "clip.set", "clip.volume": "clip.set",
    "effect.delete": "effect.remove", "transition.delete": "transition.remove",
    "text.create": "text.add", "title.add": "text.add", "text.style": "text.set",
    "project.profile": "project.profile.set", "profile.set": "project.profile.set",
    "timeline.cut": CUT, "ripple": CUT, "ripple.delete": CUT, "ripple.cut": CUT,
}

#: What is asked for with another action, by the start of its name.
_ELSEWHERE = (
    ("project.save", "the project is saved after the steps; there is nothing to call"),
    ("project.open", "`path` names the project; there is nothing to open"),
    ("export", "exporting is action export"),
    ("history", "undoing is action undo"),
    ("timeline", "the timeline is read with action read and seen with action look"),
    ("session", "sessions are the tool's own business"),
    ("profile", "profiles are listed with action help, query `profiles`"),
)

_STYLE = {
    "size": "font_size", "font": "font_family", "bold": "font_bold", "italic": "font_italic",
    "align": "alignment",
}
#: Other names a model writes for an edit's parameters, by edit.
_PARAMS: dict[str, dict[str, str]] = {
    "file.import": {"file": "path", "file_path": "path", "source": "path"},
    "clip.add": {"file": "file_id", "at": "position", "time": "position"},
    "clip.fade": {"in": "fade_in", "out": "fade_out"},
    "clip.split": {"time": "at", "position": "at"},
    "text.add": {**_STYLE, "at": "position", "time": "position"},
    "text.set": dict(_STYLE),
    "effect.add": {"clip": "clip_id", "effect": "type", "name": "type"},
    "transition.add": {"at": "position", "time": "position"},
}
#: Edits whose properties go in `values`, and may be written beside `id` instead.
_VALUED = ("clip.set", "effect.set", "transition.set", "clip.adjust")
#: Parameters that hold an id, where a step's name may stand for what it made.
_ID_KEYS = ("id", "file_id", "clip_id", "source_id", "from_file")
#: Parameters that are a file's path.
_PATH_KEYS = {"file.import": "path", "transition.add": "mask"}
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")

GUIDE = """\
Steps for action edit. Each is {"method": ..., "as": NAME, ...parameters}; "$NAME" where an \
id goes is what that earlier step made. Seconds everywhere. `position` is on the timeline; \
`start` and `end` are in the source file, end not included. `track` 1 is the bottom track \
and higher tracks draw on top.
- file.import {path}: a video, audio or image file, once; its result is the file to place.
- clip.add {file_id, track, position, start, end, volume, audio_only}: place part of a file.
- clip.split {id, at}: cut a clip in two at a timeline second; "$NAME.left" keeps the id, \
"$NAME.right" is the new clip.
- clip.set {id, ...properties}: position, start, end, track, volume (0 mutes), scale_x, \
scale_y, location_x, location_y, rotation, alpha. A number sets it for the whole clip.
- clip.remove {id} · clip.fade {id, fade_in, fade_out, property: alpha|volume}
- clip.speed {id, mode: forward|backward|reverse|freeze|reset, factor, at, duration}
- clip.motion {id, preset} · clip.look {id, effect, preset}: the editor's menu presets \
(help motions, help looks).
- text.add {text, track, position, duration, place, font_size, font_family, color, \
background, stroke, stroke_width}: a title; place is center, top, bottom, lower-third or a \
corner. text.set {id, ...} changes it.
- effect.add {clip_id, type} then effect.set {id, ...properties} (help effects, help effect \
Blur).
- clip.keyframe.set {id, property, space: "clip", unit: "seconds", at, value, easing}: a \
value that moves over time (help clip keyframe set).
- project.profile.set {id} or {from_file, create_custom: true}: the project's size and \
frame rate, from a profile (help profiles 1080) or from an imported file, before animating.
- cut {ranges: [[from, to], ...]}: take those stretches of the timeline out of every track \
and close the gaps, so what came after moves earlier. `keep` instead of `ranges` keeps \
only those stretches. With `clip`: ID the seconds are that clip's source seconds, as \
action study reports them. `margin` leaves that many seconds of each stretch at both \
ends. `track` limits it to one track; `ripple: false` leaves the gaps. A transition that \
reaches into a stretch is removed. A cut is the only step of its call.
A crossfade: put the second clip on the track above, overlapping the end of the first, \
and give it a fade_in as long as the overlap. Music: clip.add the audio file on its own \
track and set its volume. Vertical video: project.profile.set a 1080x1920 profile, then \
scale and place the clips.
More on any command: action help with its name, e.g. `clip speed`."""


class StepError(ValueError):
    """A step that cannot be sent as written; the message says how to write it."""


@dataclass(frozen=True, slots=True)
class Item:
    """A clip or a transition on the timeline, as much of it as a cut needs."""

    #: Its id; "" for a piece a split of this batch makes, which `ref` names.
    id: str
    kind: str
    layer: int
    start: float
    end: float
    #: Where in its source file its first visible moment is.
    source_start: float = 0.0
    #: Whether source time runs at the timeline's pace (no speed change or freeze).
    linear: bool = True
    name: str = ""
    #: For a piece made in this batch: where its id is among the batch's results.
    ref: str = ""
    #: The file it shows, and where in that file its last visible moment is.
    file_id: str = ""
    source_end: float = 0.0


@dataclass(frozen=True, slots=True)
class Timeline:
    fps: float
    duration: float
    #: The project's layer numbers, the bottom track first.
    layers: tuple[int, ...]
    items: tuple[Item, ...]
    #: How long each file with a length of its own is, by its id (not images or texts).
    lengths: Mapping[str, float] = field(default_factory=dict)


def timeline_of(
    overviews: Sequence[Mapping[str, Any]], files: Sequence[Any] = ()
) -> Timeline:
    """A `Timeline` from the pages of OpenShot's `timeline overview`, and the lengths of
    the files from its `file list`."""
    first = overviews[0] if overviews else {}
    profile = first.get("profile") if isinstance(first.get("profile"), Mapping) else {}
    rate = profile.get("fps") if isinstance(profile.get("fps"), Mapping) else {}
    try:
        fps = float(rate.get("num", 30)) / float(rate.get("den", 1) or 1)
    except (TypeError, ValueError):
        fps = 30.0
    layers = sorted(
        int(track["layer"])
        for track in first.get("tracks") or ()
        if isinstance(track, Mapping) and isinstance(track.get("layer"), int)
    )
    items: list[Item] = []
    for page in overviews:
        for raw in page.get("items") or ():
            if not isinstance(raw, Mapping):
                continue
            span = raw.get("timeline") if isinstance(raw.get("timeline"), Mapping) else {}
            source = raw.get("source") if isinstance(raw.get("source"), Mapping) else {}
            trim = source.get("trim") if isinstance(source.get("trim"), Mapping) else {}
            try:
                items.append(Item(
                    id=str(raw["id"]),
                    kind=str(raw.get("kind") or "clip"),
                    layer=int(raw["layer"]),
                    start=float(span["start"]),
                    end=float(span["end"]),
                    source_start=float(trim.get("start", 0.0) or 0.0),
                    linear=source.get("mapping", "linear") == "linear",
                    name=str(raw.get("name") or ""),
                    file_id=str(raw.get("file_id") or ""),
                    source_end=float(trim.get("end", 0.0) or 0.0),
                ))
            except (KeyError, TypeError, ValueError):
                continue
    try:
        duration = float(first.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    lengths: dict[str, float] = {}
    for entry in files:
        if not isinstance(entry, Mapping) or entry.get("media_type") == "image":
            continue
        length = number(entry.get("duration"))
        if entry.get("path") and entry.get("type") != "QtTextReader" and length:
            lengths[str(entry.get("id"))] = length
    return Timeline(
        fps=fps or 30.0, duration=duration, layers=tuple(layers), items=tuple(items),
        lengths=lengths,
    )


# -- steps -----------------------------------------------------------------------------


def build(raw: Any, timeline: Timeline, project_root: Path) -> list[dict[str, Any]]:
    """OpenShot's commands for the model's ``raw`` steps, or a `StepError` that says which
    step is wrong and how to write it."""
    return prepared(raw, timeline, project_root)[0]


def prepared(
    raw: Any, timeline: Timeline, project_root: Path
) -> tuple[list[dict[str, Any]], list[int]]:
    """The commands for ``raw``, and for each the number of the step it came from (0 for
    one the harness added itself)."""
    steps = _listed(raw)
    methods = [_method(step, number) for number, step in enumerate(steps, start=1)]
    if CUT in methods:
        if len(steps) != 1:
            raise StepError(
                "A `cut` is worked out from the timeline as it is, so it is the only step "
                "of its call: give all the stretches in its `ranges`, and send other steps "
                "in another call."
            )
        commands = _cut(_merged(steps[0], CUT), timeline)
        origins = [1] * len(commands)
    else:
        commands = []
        made: dict[str, str] = {}
        for number, (step, method) in enumerate(zip(steps, methods, strict=True), start=1):
            commands.append(_command(step, method, number, made, timeline, project_root))
        origins = list(range(1, len(commands) + 1))
    trims = _trims(commands, timeline)
    commands, origins = [*trims, *commands], [0] * len(trims) + origins
    if CUT not in methods and len(commands) > MAX_COMMANDS:
        raise StepError(
            f"That needs {len(commands)} commands and OpenShot takes {MAX_COMMANDS} in one "
            "call. Send fewer steps at a time."
        )
    batches(commands, origins)
    return commands, origins


def _trims(commands: Sequence[Mapping[str, Any]], timeline: Timeline) -> list[dict[str, Any]]:
    """A trim for each clip the batch changes that ends past the end of its file.

    OpenShot puts a clip's end on the project's frame grid when it loads a project, so a
    clip that used its whole 8 s file ends at 8.008 in a 29.97 project. It then refuses
    every change to that clip (a move, a fade), since its end is past the file's 8 s
    (seen on 4.1.1, 2026-12-02). Setting the end back to the file's length first costs
    less than a frame of nothing, and the change goes through.

    A clip whose speed was changed keeps its timeline length where a plain clip keeps its
    source out-point, so a slowed clip "ends" past its file by seconds, and OpenShot
    refuses every change to it for the same reason. Trimming it would cut seconds off it,
    so such a step is refused here, saying why, before anything is sent.
    """
    grid = 1.5 / timeline.fps
    over: dict[str, tuple[Item, float]] = {
        item.id: (item, timeline.lengths[item.file_id])
        for item in timeline.items
        if item.kind == "clip" and item.file_id in timeline.lengths
        and item.source_end > timeline.lengths[item.file_id] + 1e-6
    }
    if not over:
        return []
    trims: list[dict[str, Any]] = []
    done: set[str] = set()
    for command in commands:
        method = str(command.get("method") or "")
        target = command.get("params", {}).get("id")
        params = command.get("params", {})
        resets = method == "clip.speed" and str(params.get("mode", "")).lower() == "reset"
        if not (
            isinstance(target, str) and target in over and target not in done
            and method.startswith("clip.") and method != "clip.remove" and not resets
        ):
            continue
        item, length = over[target]
        if item.source_end - length > grid:
            raise StepError(
                f"Clip {item.id} ({item.name or 'a clip'}) plays slower than its file (its "
                f"speed was changed), so on the timeline it runs past the end of its file "
                f"({length:g} s), and OpenShot refuses to move, fade, cut or set anything "
                "on such a clip: it checks the clip's end against the file's length. "
                'A speed reset ({"method": "clip.speed", "id": ..., "mode": "reset"}) '
                "still works, and makes the clip play its file at normal speed again; or "
                "leave it as it is."
            )
        done.add(target)
        trims.append({
            "method": "clip.set",
            "params": {"id": target, "values": {"end": length}},
        })
    return trims


def batches(
    commands: list[dict[str, Any]], origins: list[int]
) -> list[tuple[list[dict[str, Any]], list[int]]]:
    """The commands in batches OpenShot takes, each at most `MAX_COMMANDS`.

    Only a cut can need more than one: its splits and removals go first, together, and the
    moves that close the gaps after them go in batches of their own. A later batch names a
    piece by an earlier batch's result, filled in with `resolved` once that batch has run.
    """
    if len(commands) <= MAX_COMMANDS:
        return [(commands, origins)]
    first = next(
        (index for index, command in enumerate(commands) if _moves(command)), len(commands)
    )
    if first > MAX_COMMANDS or not all(_moves(command) for command in commands[first:]):
        raise StepError(
            f"That needs {len(commands)} commands and OpenShot takes {MAX_COMMANDS} in one "
            "call. Send fewer stretches at a time, the last ones first, so the earlier "
            "seconds stay true; or give a `track` and cut one track at a time."
        )
    found = [(commands[:first], origins[:first])]
    for start in range(first, len(commands), MAX_COMMANDS):
        found.append((
            commands[start:start + MAX_COMMANDS], origins[start:start + MAX_COMMANDS],
        ))
    return found


def _moves(command: Mapping[str, Any]) -> bool:
    """Whether ``command`` is a cut's move of a piece to close a gap."""
    values = command.get("params", {}).get("values")
    return (
        command.get("method") in ("clip.set", "transition.set")
        and isinstance(values, Mapping) and set(values) == {"position"}
    )


def resolved(commands: list[dict[str, Any]], refs: Mapping[str, Any]) -> list[dict[str, Any]]:
    """``commands`` with each `{"$ref": "name.path"}` replaced by what an earlier batch's
    result `refs` holds there."""

    def value(raw: Any) -> Any:
        if isinstance(raw, Mapping) and set(raw) == {"$ref"}:
            found: Any = refs
            for part in str(raw["$ref"]).split("."):
                if not isinstance(found, Mapping) or part not in found:
                    raise StepError(
                        "OpenShot did not report the piece a split made, so the gaps "
                        "could not be closed. Read the project and close them with "
                        "clip.set position."
                    )
                found = found[part]
            return found
        if isinstance(raw, Mapping):
            return {key: value(item) for key, item in raw.items()}
        if isinstance(raw, list):
            return [value(item) for item in raw]
        return raw

    return [value(command) for command in commands]


def _listed(raw: Any) -> list[Mapping[str, Any]]:
    if isinstance(raw, str) and raw.strip().startswith(("[", "{")):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise StepError("`steps` is a list of objects, each with a `method`.") from None
    if isinstance(raw, Mapping):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise StepError(
            "`steps` is a list of objects, each with a `method`, e.g. "
            '[{"method": "file.import", "as": "v", "path": "clips/a.mp4"}, '
            '{"method": "clip.add", "file_id": "$v", "track": 1, "position": 0}].'
        )
    steps: list[Mapping[str, Any]] = []
    for number, step in enumerate(raw, start=1):
        if isinstance(step, str) and step.strip().startswith("{"):
            try:
                step = json.loads(step)
            except ValueError:
                step = None
        if not isinstance(step, Mapping):
            raise StepError(f"Step {number} must be an object with a `method`.")
        steps.append(step)
    return steps


def _method(step: Mapping[str, Any], number: int) -> str:
    raw = next(
        (step[key] for key in ("method", "do", "command", "op", "action") if key in step), None
    )
    if not isinstance(raw, str) or not raw.strip():
        raise StepError(
            f"Step {number} has no `method`. It names the edit, e.g. `clip.add`, "
            "`clip.split`, `text.add`, `cut`; action help lists them."
        )
    name = raw.strip().lower().replace(" ", ".").replace("_", ".")
    name = _METHODS.get(name, name)
    if name.startswith("effects."):
        name = "effect." + name[len("effects."):]
    name = _METHODS.get(name, name)
    if name == CUT or name in EDITS:
        return name
    for prefix, where in _ELSEWHERE:
        if name == prefix or name.startswith(prefix + "."):
            raise StepError(f"Step {number}: `{raw}` is not an edit: {where}.")
    if name.endswith((".get", ".list", ".properties", ".instances", ".preview")):
        raise StepError(
            f"Step {number}: `{raw}` reads and does not edit. Steps only change the "
            "project; read it with action read."
        )
    close = difflib.get_close_matches(name, sorted(EDITS | {CUT}), n=4, cutoff=0.5)
    raise StepError(
        f"Step {number}: there is no edit called `{raw}`."
        + (f" Close: {', '.join(close)}." if close else "")
        + " Action help lists the edits."
    )


def _merged(step: Mapping[str, Any], method: str) -> dict[str, Any]:
    """A step's parameters: what is beside `method`, over what is under `params`."""
    params: dict[str, Any] = {}
    nested = step.get("params")
    if isinstance(nested, str) and nested.strip().startswith("{"):
        try:
            nested = json.loads(nested)
        except ValueError:
            nested = None
    if isinstance(nested, Mapping):
        params.update(nested)
    for key, value in step.items():
        if key not in ("method", "do", "command", "op", "action", "as", "params"):
            params[key] = value
    for other, name in _PARAMS.get(method, {}).items():
        if other in params and name not in params:
            params[name] = params.pop(other)
    return params


def _layer(value: Any, timeline: Timeline, where: str) -> int:
    """The layer number of track ``value``, counted from the bottom."""
    found = number(value)
    if found is None or found != int(found):
        raise StepError(f"{where}: `track` is a whole number; 1 is the bottom track.")
    track = int(found)
    if track in timeline.layers:
        # A layer number where a track goes: it is the track it names.
        return track
    if not 1 <= track <= len(timeline.layers):
        raise StepError(
            f"{where}: there is no track {track}; the project has {len(timeline.layers)} "
            "(1 is the bottom, higher ones draw on top). Use one of them; the person can "
            "add a track in OpenShot."
        )
    return timeline.layers[track - 1]


def _command(
    step: Mapping[str, Any], method: str, number: int, made: dict[str, str],
    timeline: Timeline, project_root: Path,
) -> dict[str, Any]:
    where = f"Step {number} ({method})"
    params = _merged(step, method)
    if method in _VALUED:
        values = params.get("values")
        if isinstance(values, str) and values.strip().startswith("{"):
            try:
                values = json.loads(values)
            except ValueError:
                raise StepError(f"{where}: `values` is an object of properties.") from None
        if values is not None and not isinstance(values, Mapping):
            raise StepError(f"{where}: `values` is an object of properties.")
        # The properties written beside `id` count as much as the ones under `values`.
        beside = {
            key: params[key] for key in params if key not in _ID_KEYS and key != "values"
        }
        values = {**beside, **(values or {})}
        if not values:
            raise StepError(
                f"{where}: give the properties to change, e.g. "
                '{"method": "clip.set", "id": "ID", "position": 4, "volume": 0.5}.'
            )
        values = dict(values)
        if "track" in values and "layer" not in values:
            values["layer"] = _layer(values.pop("track"), timeline, where)
        for key, given in list(values.items()):
            # A setting that names a file (a LUT's `lut_path`): read from the project
            # folder, where OpenShot would read it from wherever it was started, and only
            # a file that is there, since a project naming a missing one cannot be opened
            # again.
            if isinstance(given, str) and key.lower().endswith("path") and given.strip():
                found = resolve_path(project_root, given)
                try:
                    there = found.is_file()
                except (OSError, ValueError):
                    there = False
                if not there:
                    raise StepError(
                        f"{where}: `{key}` names {found}, which is not a file. Give the "
                        "path of a file that is there, from the project folder."
                    )
                values[key] = str(found)
        params = {**{key: params[key] for key in params if key in _ID_KEYS}, "values": values}
    elif "track" in params and "layer" not in params:
        params["layer"] = _layer(params.pop("track"), timeline, where)
    path_key = _PATH_KEYS.get(method)
    if path_key is not None:
        raw_path = params.get(path_key)
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise StepError(f"{where}: `{path_key}` is the file's path.")
        params[path_key] = str(resolve_path(project_root, raw_path))
    for key in _ID_KEYS:
        value = params.get(key)
        if isinstance(value, str):
            params[key] = _reference(value, key, made, where)
    name = step.get("as")
    command: dict[str, Any] = {"method": method, "params": params}
    if name is not None:
        if not isinstance(name, str) or not _NAME.match(name):
            raise StepError(
                f"{where}: `as` is a short name of letters, digits and `_`, e.g. `a`."
            )
        if name in made:
            raise StepError(f"{where}: the name `{name}` is already an earlier step's.")
        made[name] = method
        command["as"] = name
    return command


def _reference(value: str, key: str, made: Mapping[str, str], where: str) -> Any:
    """``value`` as OpenShot's reference when it names an earlier step, else as it is."""
    text = value.strip()
    marked = text.startswith("$")
    expression = text[1:] if marked else text
    name, _, rest = expression.partition(".")
    if name not in made:
        if marked:
            known = ", ".join(f"${each}" for each in made) or "none yet"
            raise StepError(
                f"{where}: `{value}` names no earlier step of this call (named so far: "
                f"{known}). Give the step that makes it an `as`, or use the id from "
                "action read."
            )
        return value
    method = made[name]
    if rest:
        tail = rest.rsplit(".", 1)[-1]
        path = rest if tail in ("id", "file_id") else f"{rest}.id"
    elif method == "text.add":
        path = "file_id" if key == "file_id" else "clip.id"
    elif method == "clip.split":
        raise StepError(
            f"{where}: `${name}` is a split, which makes two clips: write `${name}.left` "
            f"or `${name}.right`."
        )
    else:
        path = "id"
    return {"$ref": f"{name}.{path}"}


# -- cut -------------------------------------------------------------------------------


def number(value: Any) -> float | None:
    """``value`` as a number, when it is one that can be counted with: the one reader of
    numbers the model or OpenShot gave, for the steps and the tool alike."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if isinstance(value, (int, float)) and math.isfinite(value) and abs(value) < 1e9:
        return float(value)
    return None


def _ranges(raw: Any, what: str) -> list[tuple[float, float]]:
    if isinstance(raw, str) and raw.strip().startswith("["):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    if isinstance(raw, list) and len(raw) == 2 and all(number(v) is not None for v in raw):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise StepError(
            f"cut: `{what}` is a list of [from, to] pairs in seconds, e.g. "
            "[[10, 17], [30.5, 32]]."
        )
    found: list[tuple[float, float]] = []
    for pair in raw:
        if isinstance(pair, Mapping):
            pair = [
                pair.get("start", pair.get("from")), pair.get("end", pair.get("to")),
            ]
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise StepError(f"cut: each of `{what}` is a [from, to] pair in seconds.")
        low, high = number(pair[0]), number(pair[1])
        if low is None or high is None or low < 0 or high <= low:
            raise StepError(
                f"cut: `{what}` holds {pair!r}; a pair is [from, to] in seconds with to "
                "after from."
            )
        found.append((low, high))
    return found


def _flag(value: Any, name: str) -> bool:
    """A yes or no a model may write several ways; missing is yes."""
    if value is None or value is True:
        return True
    if value is False:
        return False
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise StepError(f"cut: `{name}` is true or false; got {value!r}.")


def _joined(ranges: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """``ranges`` in order, with the ones that touch or overlap made one."""
    joined: list[tuple[float, float]] = []
    for low, high in sorted(ranges):
        if joined and low <= joined[-1][1]:
            joined[-1] = (joined[-1][0], max(joined[-1][1], high))
        else:
            joined.append((low, high))
    return joined


def _cut(params: Mapping[str, Any], timeline: Timeline) -> list[dict[str, Any]]:
    """The splits, removals and moves that take stretches out of the timeline.

    Every stretch is put on the frame grid first, as OpenShot puts a split. Clips are
    split at each stretch's ends and what falls inside is removed; then every clip that
    came after a stretch is moved earlier by the length of the stretches before it, once.
    The pieces a split makes have no id yet, so they are named by the split that makes
    them (`cut_3.right.id`), which OpenShot resolves as the batch runs.
    """
    frame = 1.0 / timeline.fps
    half = frame / 2.0

    def snap(seconds: float) -> float:
        # As OpenShot puts a split on the grid: the nearest frame, a half going up.
        return round(math.floor(round(seconds * timeline.fps, 6) + 0.5) / timeline.fps, 6)

    given = params.get("ranges")
    if given is None and "start" in params and "end" in params:
        given = [[params["start"], params["end"]]]
    keeping = params.get("keep")
    if (given is None) == (keeping is None):
        raise StepError(
            "cut: give `ranges`, the stretches to take out, or `keep`, the stretches to "
            "keep, as [from, to] pairs in seconds."
        )
    ranges = _ranges(
        given if given is not None else keeping, "ranges" if given is not None else "keep"
    )
    if params.get("margin") is not None and given is None:
        raise StepError(
            "cut: `margin` goes with `ranges`, the stretches taken out. With `keep`, "
            "widen the stretches you keep instead."
        )
    margin = 0.0
    if params.get("margin") is not None:
        found = number(params["margin"])
        if found is None or not 0 <= found <= 10:
            raise StepError(
                "cut: `margin` is seconds left at each end of a stretch, 0 to 10."
            )
        margin = found
    if margin and given is not None:
        # What is left of each stretch once a little is kept at both ends.
        ranges = [(low + margin, high - margin) for low, high in ranges]
        ranges = [(low, high) for low, high in ranges if high - low > half]
        if not ranges:
            raise StepError(
                f"cut: with a margin of {margin:g} s at each end nothing is left of those "
                "stretches to take out. Use a smaller margin."
            )
    low_bound, high_bound = 0.0, timeline.duration
    clip_id = params.get("clip", params.get("clip_id"))
    if clip_id is not None:
        clip = next(
            (item for item in timeline.items if item.id == clip_id and item.kind == "clip"),
            None,
        )
        if clip is None:
            raise StepError(
                f"cut: there is no clip with the id {clip_id!r}; action read lists them."
            )
        if not clip.linear:
            raise StepError(
                f"cut: clip {clip.id} has its speed changed, so its source seconds are "
                "not its timeline seconds. Give the stretches in timeline seconds, "
                "without `clip`."
            )
        offset = clip.start - clip.source_start
        ranges = [
            (max(clip.start, low + offset), min(clip.end, high + offset))
            for low, high in ranges
        ]
        ranges = [(low, high) for low, high in ranges if high - low > half]
        if not ranges:
            raise StepError(
                f"cut: none of those seconds is in the part of {clip.name or clip.id} on "
                f"the timeline (its source {clip.source_start:g}-"
                f"{clip.source_start + clip.end - clip.start:g} s)."
            )
        low_bound, high_bound = clip.start, clip.end
    if keeping is not None and given is None:
        kept = _joined(ranges)
        ranges, cursor = [], low_bound
        for low, high in kept:
            if low > cursor:
                ranges.append((cursor, min(low, high_bound)))
            cursor = max(cursor, high)
        if cursor < high_bound:
            ranges.append((cursor, high_bound))
    ranges = _joined([
        (snap(low), snap(min(high, max(timeline.duration, low))))
        for low, high in ranges if low < timeline.duration
    ])
    ranges = [(low, high) for low, high in ranges if high - low > half]
    if not ranges:
        raise StepError(
            "cut: nothing to take out: the stretches are empty or past the end of the "
            f"timeline, which is {timeline.duration:g} s long."
        )
    layers = set(timeline.layers) | {item.layer for item in timeline.items}
    if params.get("track") is not None:
        layers = {_layer(params["track"], timeline, "cut")}
    ripple = _flag(params.get("ripple"), "ripple")

    pieces = sorted(
        (item for item in timeline.items if item.layer in layers),
        key=lambda item: (item.start, item.layer),
    )
    commands: list[dict[str, Any]] = []
    names = 0

    def ident(piece: Item) -> Any:
        return {"$ref": piece.ref} if piece.ref else piece.id

    def split(piece: Item, at: float) -> tuple[Item, Item]:
        nonlocal names
        names += 1
        name = f"cut_{names}"
        commands.append(
            {"method": "clip.split", "as": name, "params": {"id": ident(piece), "at": at}}
        )
        left = replace(piece, end=at)
        right = replace(
            piece, id="", ref=f"{name}.right.id", start=at,
            source_start=piece.source_start + (at - piece.start),
        )
        return left, right

    for low, high in ranges:
        after: list[Item] = []
        for piece in pieces:
            if piece.end <= low + half or piece.start >= high - half:
                after.append(piece)
                continue
            if piece.kind != "clip":
                # A transition that reaches into a stretch goes with it.
                commands.append({"method": "transition.remove", "params": {"id": piece.id}})
                continue
            current = piece
            if current.start < low - half:
                left, current = split(current, low)
                after.append(left)
            if current.end > high + half:
                current, right = split(current, high)
                after.append(right)
            commands.append({"method": "clip.remove", "params": {"id": ident(current)}})
        pieces = after
    if not commands:
        raise StepError(
            "cut: there is nothing on the timeline in those seconds, so nothing was taken "
            "out. Action read shows where the clips are."
        )
    if ripple:
        for piece in sorted(pieces, key=lambda item: item.start):
            shift = sum(high - low for low, high in ranges if high <= piece.start + half)
            if shift <= 0:
                continue
            position = max(0.0, round(piece.start - shift, 6))
            method = "clip.set" if piece.kind == "clip" else "transition.set"
            commands.append({
                "method": method,
                "params": {"id": ident(piece), "values": {"position": position}},
            })
    return commands
