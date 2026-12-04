"""What a media file holds, measured through the person's ffmpeg.

The model cannot watch or hear. Where a picture cuts and where the sound stops are the
two things an edit is most often asked to follow ("take out the silences", "split it at
each scene"), and both can be measured:

- hard cuts, with ffmpeg's `scdet` filter at its default threshold of 10 (ffmpeg-filters,
  "scdet": good values are 8 to 14). A fade or a dissolve is not a hard cut and is not
  found.
- silences, with `silencedetect`. Its floor is set from the file: 30 dB under the loudest
  moment `volumedetect` finds, kept between -60 and -20 dB, and half a second or longer.
  Those three numbers are choices, not measurements; the result states the floor it used.

Tried on ffmpeg 9.0.2 with a clip made to hold two cuts and one silence: both cuts and the
silence were found to the frame (2026-12-02). How well the floor fits real recordings is
not measured.

ffmpeg is the person's install: Cogito ships none. Only local files are opened
(`-protocol_whitelist file`), so a playlist that names an address fetches nothing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from cogito.cancel import CancelToken
from cogito.config import paths

from . import program

__all__ = ["SUFFIXES", "Facts", "Studied", "facts", "find", "study", "text"]

VIDEO = (
    ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mpg", ".mpeg", ".ts", ".mts",
    ".m2ts", ".flv", ".wmv", ".ogv", ".3gp",
)
AUDIO = (
    ".mp3", ".wav", ".ogg", ".oga", ".opus", ".flac", ".m4a", ".aac", ".wma", ".aiff",
    ".aif",
)
IMAGE = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff")
#: What ffmpeg is asked to read. A file of another kind is refused before it is opened.
SUFFIXES = (*VIDEO, *AUDIO, *IMAGE)

#: The longest stretch measured in one call: decoding every frame of more takes minutes.
MAX_SECONDS = 1200.0
_PASS_SECONDS = 300.0
#: Under the loudest moment, in dB: speech sits 20 to 30 dB over a room's own noise.
_FLOOR_UNDER_PEAK = 30.0
_FLOOR_RANGE = (-60.0, -20.0)
_SILENCE_SECONDS = 0.5
_SCENE_THRESHOLD = 10
#: The most of each list a result shows; more is said as a count.
_SHOWN = 120


@dataclass(frozen=True, slots=True)
class Facts:
    """A file's streams, as ffprobe reports them."""

    seconds: float = 0.0
    size: int = 0
    video: str = ""
    width: int = 0
    height: int = 0
    fps: float = 0.0
    audio: str = ""
    sample_rate: int = 0
    channels: int = 0


@dataclass(frozen=True, slots=True)
class Studied:
    facts: Facts
    #: The stretch measured, in the file's seconds.
    start: float = 0.0
    end: float = 0.0
    cuts: tuple[float, ...] = ()
    silences: tuple[tuple[float, float], ...] = ()
    #: The level under which sound counted as silence, in dB; None when not measured.
    floor: float | None = None
    #: How far the picture and the sound were measured, in the file's seconds: `end`
    #: when a pass ran to its end, less when its time ran out, None when not measured.
    picture_until: float | None = None
    sound_until: float | None = None
    #: What could not be measured, each a sentence.
    notes: tuple[str, ...] = field(default_factory=tuple)


def find(env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """The `ffmpeg` and `ffprobe` programs on PATH, each "" when missing."""
    path = (os.environ if env is None else env).get("PATH")
    return shutil.which("ffmpeg", path=path) or "", shutil.which("ffprobe", path=path) or ""


def _rate(text: object) -> float:
    top, _, bottom = str(text or "").partition("/")
    try:
        return float(top) / float(bottom or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


def _whole(value: object) -> int:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return 0


def _real(value: object) -> float:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return 0.0


def facts(
    ffprobe: str, path: Path, *, cancel: CancelToken | None = None,
    caller: program.Caller = program.call,
) -> Facts | str:
    """The file's length and streams, or a sentence saying why they could not be read."""
    called = caller(
        [
            ffprobe, "-v", "error", "-protocol_whitelist", "file",
            "-show_entries",
            "format=duration,size:stream=codec_type,codec_name,width,height,"
            "avg_frame_rate,r_frame_rate,sample_rate,channels,duration"
            ":stream_tags=rotate:stream_side_data=rotation",
            "-of", "json", str(path),
        ],
        env=paths.user_environment(), timeout=60.0, cancel=cancel,
    )
    if called.status == -1:
        return "It was stopped."
    if called.status != 0:
        return (called.err.strip() or "ffprobe could not read it.")[-600:]
    try:
        parsed = json.loads(called.out)
    except ValueError:
        return "ffprobe's answer could not be read."
    shape = parsed.get("format") if isinstance(parsed.get("format"), dict) else {}
    found = Facts(seconds=_real(shape.get("duration")), size=_whole(shape.get("size")))
    values: dict[str, object] = {}
    for stream in parsed.get("streams") or ():
        if not isinstance(stream, dict):
            continue
        kind = stream.get("codec_type")
        if kind == "video" and "video" not in values:
            width, height = _whole(stream.get("width")), _whole(stream.get("height"))
            turned = _whole((stream.get("tags") or {}).get("rotate"))
            for side in stream.get("side_data_list") or ():
                if isinstance(side, dict) and "rotation" in side:
                    turned = _whole(side.get("rotation"))
            if abs(turned) % 180 == 90:
                # A phone's upright video is stored on its side and shown turned.
                width, height = height, width
            values.update(
                video=str(stream.get("codec_name") or "video"), width=width, height=height,
                fps=_rate(stream.get("avg_frame_rate")) or _rate(stream.get("r_frame_rate")),
            )
            if not found.seconds:
                values["seconds"] = _real(stream.get("duration"))
        elif kind == "audio" and "audio" not in values:
            values.update(
                audio=str(stream.get("codec_name") or "audio"),
                sample_rate=_whole(stream.get("sample_rate")),
                channels=_whole(stream.get("channels")),
            )
            if not found.seconds and "seconds" not in values:
                values["seconds"] = _real(stream.get("duration"))
    return Facts(**{**{name: getattr(found, name) for name in ("seconds", "size")}, **values})


_MAX_VOLUME = re.compile(r"max_volume:\s*(-?[\d.]+|-inf)\s*dB")
_SILENCE_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
_SILENCE_END = re.compile(r"silence_end:\s*(-?[\d.]+)")
_SCENE = re.compile(r"lavfi\.scd\.time:\s*(-?[\d.]+)")
#: ffmpeg's progress line: how far into the stretch it has read.
_PROGRESS = re.compile(r"time=\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)")


def study(
    ffmpeg: str,
    path: Path,
    known: Facts,
    *,
    start: float = 0.0,
    end: float | None = None,
    cancel: CancelToken | None = None,
    caller: program.Caller = program.call,
) -> Studied:
    """The hard cuts and the silences of ``path`` between ``start`` and ``end``."""
    length = known.seconds
    last = end if end is not None else length
    if length and (not last or last > length):
        last = length
    if not last or last <= start:
        # A length ffprobe did not give: measure what the limit allows.
        last = start + MAX_SECONDS
    notes: list[str] = []
    if last - start > MAX_SECONDS:
        last = start + MAX_SECONDS
        notes.append(
            f"Only {_clock(MAX_SECONDS)} from {start:g} s were measured, of "
            f"{_clock(length)}; give `start` and `end` to measure another stretch."
        )
    head = [
        ffmpeg, "-hide_banner", "-nostdin", "-v", "info", "-protocol_whitelist", "file",
        "-ss", f"{start:.3f}", "-t", f"{max(0.1, last - start):.3f}", "-i", str(path),
    ]
    env = paths.user_environment()

    def run(extra: list[str]) -> program.Called:
        return caller([*head, *extra, "-f", "null", "-"], env=env, timeout=_PASS_SECONDS,
                      cancel=cancel)

    def measured(called: program.Called, what: str, partial: bool = True) -> float | None:
        """The second of the file a pass measured up to: the stretch's end when it ran to
        its end, where it had got when its time ran out (ffmpeg prints what it finds as
        it goes), or None when what it printed cannot be used."""
        if called.status == 0:
            return last
        if called.status == -2:
            reached = _reached(called.err) if partial else None
            if reached is not None and reached > 0:
                until = min(last, start + reached)
                notes.append(
                    f"The {what} took too long to measure: it was measured up to "
                    f"{_seconds(until)} s only; give `start` {_seconds(until)} to measure "
                    "the rest."
                )
                return until
            notes.append(f"The {what} took too long to measure; give a shorter stretch.")
        elif called.status != -1:
            notes.append(f"The {what} could not be measured: {called.err.strip()[-300:]}")
        return None

    cuts: list[float] = []
    picture_until: float | None = None
    sound_until: float | None = None
    if known.video and path.suffix.lower() not in IMAGE:
        called = run([
            "-an", "-sn", "-dn",
            "-vf", f"scale=320:-2,scdet=threshold={_SCENE_THRESHOLD}",
        ])
        picture_until = measured(called, "picture")
        if picture_until is not None:
            cuts = sorted({
                round(start + float(found), 3) for found in _SCENE.findall(called.err)
            })
    silences: list[tuple[float, float]] = []
    floor: float | None = None
    if known.audio and not (cancel is not None and cancel.cancelled):
        called = run(["-vn", "-sn", "-dn", "-af", "volumedetect"])
        # It prints the loudest moment only at its end: a stopped pass has none.
        if measured(called, "sound", partial=False) is not None:
            peak = _MAX_VOLUME.search(called.err)
            if peak is None or peak.group(1) == "-inf":
                # Nothing but digital silence.
                silences, floor = [(round(start, 3), round(last, 3))], _FLOOR_RANGE[0]
                sound_until = last
            else:
                floor = min(
                    _FLOOR_RANGE[1],
                    max(_FLOOR_RANGE[0], float(peak.group(1)) - _FLOOR_UNDER_PEAK),
                )
                called = run([
                    "-vn", "-sn", "-dn",
                    "-af", f"silencedetect=noise={floor:.1f}dB:d={_SILENCE_SECONDS}",
                ])
                until = sound_until = measured(called, "sound")
                if until is not None:
                    opened: float | None = None
                    for line in called.err.splitlines():
                        if (begun := _SILENCE_START.search(line)) is not None:
                            opened = max(0.0, float(begun.group(1)))
                            continue
                        ended = _SILENCE_END.search(line)
                        if ended is not None and opened is not None:
                            silences.append(
                                (round(start + opened, 3), round(start + float(ended.group(1)), 3))
                            )
                            opened = None
                    if opened is not None and start + opened < until:
                        # It was still silent where the measurement ended.
                        silences.append((round(start + opened, 3), round(until, 3)))
    elif not known.audio:
        notes.append("It has no sound.")
    return Studied(
        facts=known, start=start, end=last, cuts=tuple(cuts), silences=tuple(silences),
        floor=floor, picture_until=picture_until, sound_until=sound_until, notes=tuple(notes),
    )


def _reached(err: str) -> float | None:
    """How far into its stretch a pass read, in seconds, from what ffmpeg printed: the
    later of its last progress line and the last time it reported a cut or a silence at.
    The progress line comes only every stats period, so a silence can start after it."""
    found = [
        float(each)
        for pattern in (_SCENE, _SILENCE_START, _SILENCE_END)
        for each in pattern.findall(err)
    ]
    progress = _PROGRESS.findall(err)
    if progress:
        hours, minutes, seconds = progress[-1]
        found.append(int(hours) * 3600 + int(minutes) * 60 + float(seconds))
    return max(found) if found else None


# -- as text ---------------------------------------------------------------------------


def _clock(seconds: float) -> str:
    whole = int(seconds)
    if whole >= 3600:
        return f"{whole // 3600}:{whole % 3600 // 60:02d}:{whole % 60:02d}"
    return f"{whole // 60}:{whole % 60:02d}"


def _seconds(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def describe(path: Path, known: Facts) -> str:
    """One line: the file, its length, its picture and its sound."""
    parts = [f"{path}: {_clock(known.seconds)} ({_seconds(known.seconds)} s)."]
    if known.video:
        moving = known.fps and path.suffix.lower() not in IMAGE
        rate = f", {_seconds(known.fps)} fps" if moving else ""
        parts.append(f"Picture {known.video} {known.width}x{known.height}{rate}.")
    if known.audio:
        parts.append(
            f"Sound {known.audio}, {known.sample_rate} Hz, "
            f"{known.channels} channel{'' if known.channels == 1 else 's'}."
        )
    return " ".join(parts)


def text(path: Path, studied: Studied) -> str:
    """What was measured, for the model to choose cut points from."""
    lines = [describe(path, studied.facts)]
    if studied.facts.video and path.suffix.lower() not in IMAGE:
        if studied.picture_until is None:
            lines.append("The picture was not measured, so where it cuts is not known.")
        elif studied.cuts:
            shown = " ".join(_seconds(each) for each in studied.cuts[:_SHOWN])
            more = len(studied.cuts) - _SHOWN
            lines.append(
                f"Hard cuts in the picture ({len(studied.cuts)}), in seconds: {shown}"
                + (f" and {more} more" if more > 0 else "")
                + "."
            )
        elif studied.picture_until < studied.end:
            lines.append(
                f"No hard cut in the picture up to {_seconds(studied.picture_until)} s, "
                "where its measurement stopped; after that it was not measured."
            )
        else:
            lines.append(
                "No hard cut in the picture: one shot, or shots joined by fades, which "
                "this does not find."
            )
    if studied.floor is not None:
        if studied.sound_until is None:
            lines.append("The silences were not measured, so where the sound stops is not known.")
        elif studied.silences:
            total = sum(high - low for low, high in studied.silences)
            shown = " ".join(
                f"{_seconds(low)}-{_seconds(high)}" for low, high in studied.silences[:_SHOWN]
            )
            more = len(studied.silences) - _SHOWN
            lines.append(
                f"Silences of {_SILENCE_SECONDS:g} s or more ({len(studied.silences)}, "
                f"{_seconds(total)} s in all; quieter than {studied.floor:.0f} dB), in "
                f"seconds: {shown}" + (f" and {more} more" if more > 0 else "") + "."
            )
            lines.append(
                "To take them out once the file is a clip on the timeline: action edit "
                'with {"method": "cut", "clip": CLIP_ID, "ranges": [[from, to], ...], '
                '"margin": 0.15}; the margin leaves a little of each silence so words '
                "are not clipped."
            )
        elif studied.sound_until < studied.end:
            lines.append(
                f"No silence of {_SILENCE_SECONDS:g} s or more up to "
                f"{_seconds(studied.sound_until)} s (quieter than {studied.floor:.0f} dB), "
                "where its measurement stopped; after that it was not measured."
            )
        else:
            lines.append(
                f"No silence of {_SILENCE_SECONDS:g} s or more (quieter than "
                f"{studied.floor:.0f} dB)."
            )
    lines += studied.notes
    if studied.facts.video:
        lines.append(
            "These are measured, not watched or heard: look at the frames (action look "
            "with `source`) before cutting on them."
        )
    else:
        lines.append(
            "These are measured, not heard: ask the person which parts to keep before "
            "cutting on them."
        )
    return "\n".join(lines)
