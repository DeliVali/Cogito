"""An FL Studio project over its events: what it holds, and the changes this tool makes.

How a project is laid out, read from FL Studio 2026.2's own projects on 2026-12-01 (168
files saved by versions 10.9 to 26.1) and from PyFLP and DawVert:

    version, registration, tempo, time signature, title ...
    65 N, 224      the notes of pattern N, one block per pattern that has notes
    226 ...        remote controls
    64 0 ...       channel 0: type, plugin, name, levels, sample
    65 N, 193 ...  each named pattern's name and colour
    64 1 ...       the other channels
    99 0, 241, 233, 238 ...   an arrangement: its name, the playlist's clips, its tracks
    100, 236 ...   the current arrangement, then the mixer

A note is 24 bytes and names the channel that plays it. A playlist clip is a record whose
size grew with the versions: 32 bytes up to 20.8, 60 from 20.99, 80 from 24.2 and 88 in
2026 (counted on those files: every playlist of each version divides by its size). A clip
of pattern N names it as 20480 + N, and its track counted from the last one (499 is the
top track).

Changes splice: an event this module builds replaces or joins the ones it understands,
and every other event stays where it was, byte for byte. The registration events are
never touched.
"""

from __future__ import annotations

import functools
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import flp
from .untrusted import one_line, opened

_NOTE = struct.Struct("<IHHIHHBBBBBBBB")
_CLIP = struct.Struct("<IHHIHH2sH4s4s4s")
#: A clip's item is a pattern when it is above this, and a channel (an audio or
#: automation clip) below it.
PATTERN_BASE = 20480
#: A clip as FL Studio writes one nobody changed: counted over 13,800 pattern clips of its
#: own projects, where these bytes are the same in all but a few.
_CLIP_U1 = bytes((120, 0))
_CLIP_FLAGS = 64
_CLIP_U2 = bytes((64, 100, 128, 128))
_NO_OFFSET = b"\xff\xff\xff\xff"
#: What else FL Studio writes for "no offset": the float -1.0 (1,320 clips of its own
#: projects).
_NO_OFFSETS = (_NO_OFFSET, struct.pack("<f", -1.0))
#: What follows the first 32 bytes, by record size: an id of its own, fades and a level
#: (60), a stretch of 1.0 (80), and the bytes 2026 added.
_TAIL_60 = b"\0" * 16 + struct.pack("<f", 1.0) + b"\0" * 4
_TAIL_80 = b"\0" * 4 + struct.pack("<d", 1.0) + b"\0" * 8
_TAIL_88 = b"\0" * 4 + struct.pack("<d", 1.0) + b"\0" * 4 + b"\xff" * 4 + b"\0" * 8
#: The versions whose files this module was checked on and may change.
WRITABLE = ((20,), (27,))

SAMPLER, PLUGIN, LAYER, AUDIO_CLIP, AUTOMATION = 0, 2, 3, 4, 5
KINDS = {
    SAMPLER: "sampler", PLUGIN: "plugin", LAYER: "layer", AUDIO_CLIP: "audio clip",
    AUTOMATION: "automation clip",
}
#: The playlist's tracks. A clip names its track counted from the last: 499 is track 1
#: in every project of FL Studio's own that has a playlist (12.9 to 26.1).
TRACKS = 500
MAX_CHANNELS = 256
MAX_PATTERNS = 999
#: Where a pattern's or a channel's own events stop: the next pattern, channel, remote
#: control (226, 227), arrangement, or the mixer.
_BOUNDARIES = frozenset({
    flp.PATTERN, flp.CHANNEL, flp.REMOTE_CONTROL, 227, flp.ARRANGEMENT,
    flp.CURRENT_ARRANGEMENT,
})
#: Events that hold text inside a channel's events (the format's text range).
_TEXT_IDS = range(192, 208)


#: Seen on 2026-12-02 in a project FL Studio 2026.2's trial saved: the mark that says a
#: registered FL Studio saved the file is 0 (it is 1 or 3 in all 168 of FL Studio's own
#: projects), the values of the short events are scrambled (the tempo read 252,586), and
#: the trial itself would not open the file again. The scrambling is the trial's lock and
#: is left alone.
UNREGISTERED = (
    "This project was saved by an unregistered FL Studio (the trial), which scrambles "
    "what it saves: it is not read or changed here, and FL Studio opens it only once it "
    "is registered. Work on a project made with action write, or one a registered FL "
    "Studio saved."
)


class ProjectError(ValueError):
    """What is wrong with a project or a change to it, worded for the model."""


@dataclass(frozen=True, slots=True)
class Note:
    #: Ticks from the start of the pattern.
    position: int
    #: Ticks; 0 for a step-sequencer hit.
    length: int
    #: The MIDI number: 60 is middle C, which FL Studio's piano roll calls C5.
    key: int
    velocity: int = 100
    #: The channel that plays it.
    channel: int = 0
    #: The record as FL Studio wrote it, for a note read from a file.
    raw: bytes = b""

    def record(self) -> bytes:
        if self.raw:
            return self.raw
        # A note as the piano roll writes one: no slide, fine pitch and pan centred,
        # release and both modulations at their middle.
        return _NOTE.pack(
            self.position, 0x4000, self.channel, self.length, self.key, 0, 120, 0, 64, 0,
            64, max(0, min(self.velocity, 128)), 128, 128,
        )


@dataclass(frozen=True, slots=True)
class Channel:
    iid: int
    kind: int
    name: str
    #: The native plugin's own name (`3x Osc`), or "".
    plugin: str
    #: The sample's path as FL Studio stores it, or "".
    sample: str
    #: Where its events are: from `start` up to `end`.
    start: int = 0
    end: int = 0

    @property
    def label(self) -> str:
        return self.name or self.plugin or f"Channel {self.iid + 1}"


@dataclass(frozen=True, slots=True)
class Clip:
    position: int
    length: int
    #: 1 is the top track.
    track: int
    #: The pattern's number, or 0 for a clip of a channel.
    pattern: int
    #: The channel's id for an audio or automation clip, else -1.
    channel: int
    muted: bool = False
    #: The part of the pattern the clip shows, in its ticks, or None when the clip
    #: has no offsets and FL Studio plays the pattern's own length.
    start: int | None = None
    end: int | None = None


@dataclass(slots=True)
class _Arrangement:
    number: int
    name: str = ""
    playlist_at: int | None = None
    tracks: int = 0
    end: int = 0


@dataclass(slots=True)
class _Index:
    tempo_at: int | None = None
    numerator_at: int | None = None
    denominator_at: int | None = None
    current_pattern: int = 1
    current_arrangement: int = 0
    channels: list[Channel] = field(default_factory=list)
    #: Each pattern's notes event.
    notes_at: dict[int, int] = field(default_factory=dict)
    #: Every `65 N`, by pattern.
    marks: dict[int, list[int]] = field(default_factory=dict)
    names: dict[int, tuple[int, str]] = field(default_factory=dict)
    arrangements: list[_Arrangement] = field(default_factory=list)
    inserts: list[str] = field(default_factory=list)
    first_channel_at: int | None = None
    first_remote_at: int | None = None


def _changes[F: Callable[..., Any]](method: F) -> F:
    """Mark a method that changes the events: the index built before it is dropped."""

    @functools.wraps(method)
    def wrapper(self: Project, *args: Any, **kwargs: Any) -> Any:
        try:
            return method(self, *args, **kwargs)
        finally:
            self._index = None

    return wrapper  # type: ignore[return-value]


class Project:
    def __init__(self, stream: flp.Stream) -> None:
        if stream.format != flp.PROJECT:
            raise ProjectError(
                "This file is a preset or a score, not a project: it holds no song."
            )
        mark = next((e.data for e in stream.events if e.id == flp.REGISTERED), None)
        if isinstance(mark, bytes) and mark[:1] == b"\x00":
            raise ProjectError(UNREGISTERED)
        self.stream = stream
        # The index of the events, kept until a method that changes them drops it. Events
        # changed from outside this class, in place and without changing their number,
        # are not seen.
        self._index: _Index | None = None
        self._indexed: tuple[int, int] = (0, 0)

    @classmethod
    def read(cls, data: bytes) -> Project:
        try:
            return cls(flp.parse(data))
        except flp.FlpError as exc:
            raise ProjectError(str(exc)) from None

    def data(self) -> bytes:
        return flp.build(self.stream)

    # -- reading -------------------------------------------------------------------

    def _scan(self) -> _Index:
        stream = self.stream
        key = (id(stream.events), len(stream.events))
        if self._index is not None and self._indexed == key:
            return self._index
        self._index = index = self._build()
        self._indexed = key
        return index

    def _build(self) -> _Index:
        stream, index = self.stream, _Index()
        pattern: int | None = None
        channel: dict[str, object] | None = None
        arrangement: _Arrangement | None = None
        mixer = False

        def close(at: int) -> None:
            nonlocal channel
            if channel is not None:
                index.channels.append(Channel(
                    iid=int(channel["iid"]), kind=int(channel.get("kind", SAMPLER)),
                    name=str(channel.get("name", "")), plugin=str(channel.get("plugin", "")),
                    sample=str(channel.get("sample", "")), start=int(channel["start"]),
                    end=at,
                ))
                channel = None

        for at, event in enumerate(stream.events):
            code = event.id
            if code == flp.PATTERN:
                close(at)
                pattern = event.number()
                index.marks.setdefault(pattern, []).append(at)
            elif code == flp.CHANNEL:
                close(at)
                pattern = None
                channel = {"iid": event.number(), "start": at}
                if index.first_channel_at is None:
                    index.first_channel_at = at
            elif code == flp.ARRANGEMENT:
                close(at)
                pattern = None
                if arrangement is not None:
                    arrangement.end = at
                arrangement = _Arrangement(event.number())
                index.arrangements.append(arrangement)
            elif code == flp.CURRENT_ARRANGEMENT:
                close(at)
                if arrangement is not None and not arrangement.end:
                    arrangement.end = at
                index.current_arrangement = event.number()
                mixer = True
            elif code == flp.NOTES and pattern is not None:
                index.notes_at.setdefault(pattern, at)
            elif code == flp.PATTERN_NAME and pattern is not None:
                index.names[pattern] = (at, stream.text(event))
            elif code == flp.TEMPO and index.tempo_at is None:
                index.tempo_at = at
            elif code == flp.TIME_NUMERATOR and index.numerator_at is None:
                index.numerator_at = at
            elif code == flp.TIME_DENOMINATOR and index.denominator_at is None:
                index.denominator_at = at
            elif code == flp.CURRENT_PATTERN:
                index.current_pattern = event.number()
            elif code == flp.REMOTE_CONTROL and index.first_remote_at is None:
                index.first_remote_at = at
            elif mixer:
                if code == flp.INSERT_NAME:
                    index.inserts.append(stream.text(event))
            elif channel is not None:
                if code == flp.CHANNEL_TYPE:
                    channel["kind"] = event.number()
                elif code == flp.PLUGIN_INTERNAL_NAME:
                    channel["plugin"] = stream.text(event)
                elif code in (flp.CHANNEL_NAME, flp.LEGACY_CHANNEL_NAME):
                    channel["name"] = stream.text(event)
                elif code == flp.SAMPLE_PATH:
                    channel["sample"] = stream.text(event)
            elif arrangement is not None and not arrangement.end:
                if code == flp.PLAYLIST:
                    arrangement.playlist_at = at
                elif code == flp.ARRANGEMENT_NAME:
                    arrangement.name = stream.text(event)
                elif code == flp.TRACK:
                    arrangement.tracks += 1
        close(len(stream.events))
        if arrangement is not None and not arrangement.end:
            arrangement.end = len(stream.events)
        return index

    @property
    def version(self) -> str:
        return ".".join(str(part) for part in self.stream.version[:3]) or "an unknown version"

    @property
    def ppq(self) -> int:
        return self.stream.ppq

    @property
    def tempo(self) -> float | None:
        at = self._scan().tempo_at
        return None if at is None else self.stream.events[at].number() / 1000

    @property
    def signature(self) -> tuple[int, int]:
        index = self._scan()
        numerator = denominator = 4
        if index.numerator_at is not None:
            numerator = self.stream.events[index.numerator_at].number() or 4
        if index.denominator_at is not None:
            denominator = self.stream.events[index.denominator_at].number() or 4
        return numerator, denominator

    @property
    def bar(self) -> int:
        """Ticks in a bar."""
        numerator, denominator = self.signature
        return max(1, self.ppq * 4 * numerator // denominator)

    def channels(self) -> list[Channel]:
        return list(self._scan().channels)

    def channel(self, name: str) -> Channel | None:
        """The channel a name means: its name, any case, or its number in the rack."""
        wanted = name.strip().lower()
        found = [c for c in self.channels() if c.label.lower() == wanted]
        if not found and wanted.isdigit():
            found = [c for c in self.channels() if c.iid + 1 == int(wanted)]
        return found[0] if found else None

    def patterns(self) -> dict[int, str]:
        """Every pattern that has notes, a name or a clip, by number, with its name
        ("" for one FL Studio shows as `Pattern N`)."""
        index = self._scan()
        numbers = set(index.notes_at) | set(index.names)
        numbers |= {clip.pattern for clip in self._clips(index) if clip.pattern}
        numbers.discard(0)
        return {number: index.names.get(number, (0, ""))[1] for number in sorted(numbers)}

    def pattern(self, name: str) -> int | None:
        """The pattern a name means: its name, any case, or `Pattern N`, or N."""
        wanted = name.strip().lower()
        patterns = self.patterns()
        for number, known in patterns.items():
            if known and known.lower() == wanted:
                return number
        digits = wanted.removeprefix("pattern").strip()
        if digits.isdigit() and int(digits) in patterns and not patterns[int(digits)]:
            return int(digits)
        return None

    def notes(self, pattern: int) -> list[Note]:
        at = self._scan().notes_at.get(pattern)
        return [] if at is None else _notes(self.stream.events[at].data)

    def pattern_length(self, pattern: int) -> int:
        """Ticks a pattern lasts: its last note's end, in whole bars, one at least."""
        return self._length_of(self.notes(pattern))

    def _length_of(self, notes: list[Note]) -> int:
        step = max(1, self.ppq // 4)
        last = max((n.position + (n.length or step) for n in notes), default=0)
        return max(1, -(-last // self.bar)) * self.bar

    def record_size(self) -> int | None:
        """The size of this file's playlist records, or None when the version is not one
        whose records are known or the playlist does not divide by it."""
        version = self.stream.version
        if not version or version >= (27,):
            return None
        if version >= (26,):
            size = 88
        elif version >= (24, 2):
            size = 80
        elif version >= (20, 99):
            size = 60
        else:
            size = 32
        for arrangement in self._scan().arrangements:
            at = arrangement.playlist_at
            if at is not None and len(self.stream.events[at].data) % size:
                return None
        return size

    def _arrangement(self, index: _Index) -> _Arrangement | None:
        for arrangement in index.arrangements:
            if arrangement.number == index.current_arrangement:
                return arrangement
        return index.arrangements[0] if index.arrangements else None

    def _clips(self, index: _Index) -> list[Clip]:
        arrangement = self._arrangement(index)
        size = self.record_size()
        if arrangement is None or arrangement.playlist_at is None or size is None:
            return []
        data = self.stream.events[arrangement.playlist_at].data
        clips = []
        for at in range(0, len(data), size):
            position, base, item, length, reverse, _group, _u1, flags, _u2, so, eo = (
                _CLIP.unpack_from(data, at)
            )
            is_pattern = item > base
            window = (None, None)
            if so not in _NO_OFFSETS and eo not in _NO_OFFSETS:
                window = (struct.unpack("<I", so)[0], struct.unpack("<I", eo)[0])
            clips.append(Clip(
                position=position, length=length, track=TRACKS - reverse,
                pattern=item - base if is_pattern else 0,
                channel=-1 if is_pattern else item, muted=bool(flags & 0x2000),
                start=window[0], end=window[1],
            ))
        return clips

    def clips(self) -> list[Clip]:
        return self._clips(self._scan())

    def arrangement_name(self) -> str:
        arrangement = self._arrangement(self._scan())
        return arrangement.name if arrangement else ""

    def inserts(self) -> list[str]:
        return [name for name in self._scan().inserts if name]

    def played(self, limit: int = 0) -> tuple[dict[int, list[Note]], int]:
        """Each channel's notes as the song plays them, in ticks from its start, and
        where the song ends. With nothing on the playlist, the current pattern alone.
        With a `limit` in ticks, a clip that plays past it is a ProjectError.

        A clip plays its pattern once, never looped: the part between its start and
        end offsets, or with no offsets the pattern's own length, whatever the clip's
        length says. That is what FL Studio 2026.2 rendered (checked 2026-12-02)."""
        index = self._scan()
        clips = [clip for clip in self._clips(index) if clip.pattern and not clip.muted]
        lines: dict[int, list[Note]] = {}
        end = 0
        alone = not clips
        if alone:
            current = index.current_pattern
            clips = [Clip(0, self.pattern_length(current), 1, current, -1)]
        cache: dict[int, tuple[list[Note], int]] = {}
        for clip in clips:
            if clip.pattern not in cache:
                read = self.notes(clip.pattern)
                cache[clip.pattern] = (read, self._length_of(read))
            notes, length = cache[clip.pattern]
            first, last = _window(clip, length)
            stop = clip.position + max(0, last - first)
            if limit and stop > limit:
                raise ProjectError(self._too_long(clip, stop, limit, alone=alone))
            end = max(end, stop)
            for note in notes:
                if not first <= note.position < last:
                    continue
                # A note held past the clip's end is cut there, as FL Studio plays it.
                held = min(note.length, last - note.position)
                lines.setdefault(note.channel, []).append(Note(
                    clip.position + note.position - first, held, note.key,
                    note.velocity, note.channel,
                ))
        return lines, end

    def _too_long(self, clip: Clip, stop: int, limit: int, *, alone: bool = False) -> str:
        """Why ``clip`` is refused. ``alone``: it stands for the open pattern, played
        because nothing is on the playlist, so it has no track or bar of its own."""
        name = one_line(self.patterns().get(clip.pattern) or "") or f"Pattern {clip.pattern}"
        fix = "The file looks damaged there; open it in FL Studio and fix it."
        if stop - clip.position <= limit:
            why = "the clip starts that far along the playlist"
            fix = (
                f"check reads no longer song: take the clips past bar {limit // self.bar:,} "
                "off the playlist to check the rest."
            )
        elif clip.start is not None and clip.end is not None:
            why = "its end offset says so"
        else:
            step = max(1, self.ppq // 4)
            far = max(self.notes(clip.pattern), key=lambda n: n.position + (n.length or step))
            labels = {channel.iid: channel.label for channel in self.channels()}
            player = one_line(labels.get(far.channel, f"channel {far.channel + 1}"))
            why = (
                f"the pattern's note at bar {far.position // self.bar + 1:,}, played by "
                f"{player}, makes it that long"
            )
        what = f"The open pattern `{name}`" if alone else (
            f"The clip of `{name}` on track {clip.track} at bar "
            f"{clip.position // self.bar + 1:,}"
        )
        return opened(
            f"{what} plays to bar {-(-stop // self.bar):,}, past "
            f"the {limit // self.ppq:,} beats ({limit // self.bar:,} bars) a song may last "
            f"here: {why}. {fix}"
        )

    def song_end(self) -> int:
        """Where the playlist ends, in ticks, muted clips included: a pattern clip by
        the same window played() uses, an audio or automation clip by its length."""
        lengths: dict[int, int] = {}
        end = 0
        for clip in self.clips():
            if clip.pattern:
                if clip.pattern not in lengths:
                    lengths[clip.pattern] = self.pattern_length(clip.pattern)
                first, last = _window(clip, lengths[clip.pattern])
                span = last - first
            else:
                span = clip.length
            end = max(end, clip.position + max(0, span))
        return end

    # -- changing ------------------------------------------------------------------

    def writable(self) -> str:
        """Why this file cannot be changed here, or ""."""
        version = self.stream.version
        low, high = WRITABLE
        if not version:
            return "The file does not say which FL Studio saved it, so it is only read here."
        if not low <= version < high:
            return (
                f"This file was saved by FL Studio {self.version}. Files are changed here "
                f"only for versions {low[0]} to {high[0] - 1}, the ones this was checked "
                "on: open it in FL Studio and save it again, or read it only."
            )
        return ""

    @_changes
    def set_tempo(self, bpm: float) -> None:
        at = self._scan().tempo_at
        if at is None:
            raise ProjectError("This file has no tempo event to change; set it in FL Studio.")
        self.stream.events[at] = flp.dword(flp.TEMPO, round(bpm * 1000))

    @_changes
    def set_signature(self, numerator: int, denominator: int) -> None:
        index = self._scan()
        if index.numerator_at is None or index.denominator_at is None:
            raise ProjectError(
                "This file has no time signature event to change; set it in FL Studio."
            )
        self.stream.events[index.numerator_at] = flp.byte(flp.TIME_NUMERATOR, numerator)
        self.stream.events[index.denominator_at] = flp.byte(flp.TIME_DENOMINATOR, denominator)

    @_changes
    def play_song(self) -> None:
        """Have the project play its playlist, not the pattern it has open."""
        for at, event in enumerate(self.stream.events):
            if event.id == flp.SONG_MODE:
                self.stream.events[at] = flp.byte(flp.SONG_MODE, 1)
                return

    def new_pattern(self) -> int:
        """The lowest pattern number nothing uses."""
        index = self._scan()
        used = set(self.patterns()) | set(index.marks)
        for number in range(1, MAX_PATTERNS + 1):
            if number not in used:
                return number
        raise ProjectError(f"The project already has {MAX_PATTERNS} patterns.")

    @_changes
    def name_pattern(self, pattern: int, name: str) -> None:
        index = self._scan()
        events = self.stream.events
        text = flp.Event(flp.PATTERN_NAME, self.stream.encoded(name))
        if pattern in index.names:
            events[index.names[pattern][0]] = text
            return
        # A named pattern's block goes with the others, after the first channel.
        if index.names:
            at = self._block_end(max(position for position, _ in index.names.values()))
        elif index.channels:
            at = index.channels[0].end
        else:
            raise ProjectError("The project has no channel, so nothing can play a pattern.")
        events[at:at] = [flp.word(flp.PATTERN, pattern), text]

    def _block_end(self, at: int) -> int:
        """Where the block holding event ``at`` ends."""
        events = self.stream.events
        for position in range(at + 1, len(events)):
            if events[position].id in _BOUNDARIES:
                return position
        return len(events)

    @_changes
    def set_notes(self, pattern: int, channel: int, notes: list[Note]) -> None:
        """Replace the notes ``channel`` plays in ``pattern``; the other channels' notes
        in it stay as FL Studio wrote them."""
        index = self._scan()
        events = self.stream.events
        kept = [note for note in self.notes(pattern) if note.channel != channel]
        merged = sorted([*kept, *notes], key=lambda note: note.position)
        data = b"".join(note.record() for note in merged)
        at = index.notes_at.get(pattern)
        if at is not None:
            if data:
                events[at] = flp.Event(flp.NOTES, data)
                return
            del events[at]
            # The `65 N` that led to the notes, when nothing else follows it.
            if (
                at > 0 and events[at - 1].id == flp.PATTERN
                and (at == len(events) or events[at].id in _BOUNDARIES)
            ):
                del events[at - 1]
            return
        if not data:
            return
        if index.notes_at:
            where = self._block_end(max(index.notes_at.values()))
        elif index.first_channel_at is None:
            raise ProjectError("The project has no channel, so nothing can play notes.")
        elif index.first_remote_at is not None and index.first_remote_at < index.first_channel_at:
            where = index.first_remote_at
        else:
            where = index.first_channel_at
        events[where:where] = [flp.word(flp.PATTERN, pattern), flp.Event(flp.NOTES, data)]

    @_changes
    def remove_pattern(self, pattern: int) -> None:
        """Take a pattern out: its notes, its name and its clips."""
        index = self._scan()
        arrangement = self._arrangement(index)
        at = arrangement.playlist_at if arrangement is not None else None
        if at is not None and self.stream.events[at].data:
            self.place(pattern, 1, [], 0, all_tracks=True)
        events = self.stream.events
        while True:
            marks = self._scan().marks.get(pattern, [])
            if not marks:
                return
            start = marks[-1]
            del events[start : self._block_end(start)]
            self._index = None

    @_changes
    def place(
        self, pattern: int, track: int, positions: list[int], length: int,
        *, all_tracks: bool = False,
    ) -> int:
        """Put ``pattern`` on ``track`` at ``positions`` (ticks), each ``length`` ticks
        long, in place of its clips on that track; its clips on other tracks stay, unless
        ``all_tracks``. Returns how many clips of the pattern it took out."""
        index = self._scan()
        arrangement = self._arrangement(index)
        size = self.record_size()
        if arrangement is None or arrangement.playlist_at is None:
            raise ProjectError(
                "This file has no playlist to place patterns on (it was saved by an old "
                "FL Studio). Open it in FL Studio and save it again."
            )
        if size is None:
            raise ProjectError(
                f"The playlist of a file saved by FL Studio {self.version} is not one this "
                "tool was checked on, so it places nothing there: notes and tempo can "
                "still be changed, and the person places the patterns in FL Studio."
            )
        if not 1 <= track <= TRACKS:
            raise ProjectError(f"`track` is from 1 to {TRACKS}.")
        data = self.stream.events[arrangement.playlist_at].data
        records = [data[at : at + size] for at in range(0, len(data), size)]
        item = PATTERN_BASE + pattern
        def replaced(record: bytes) -> bool:
            fields = _CLIP.unpack_from(record, 0)
            return fields[2] == item and (all_tracks or fields[4] == TRACKS - track)

        mine = [r for r in records if replaced(r)]
        kept = [r for r in records if not replaced(r)]
        # A clip's own id, from 20.99 on: one no other clip has.
        used = [struct.unpack_from("<I", r, 32)[0] for r in records] if size >= 60 else []
        next_id = max(used, default=0) + 1
        model = next(
            (r for r in records
             if _CLIP.unpack_from(r, 0)[2] == item and r[24:32] == _NO_OFFSET * 2),
            None,
        )
        for position in positions:
            head = _CLIP.pack(
                position, PATTERN_BASE, item, length, TRACKS - track, 0, _CLIP_U1,
                _CLIP_FLAGS, _CLIP_U2, _NO_OFFSET, _NO_OFFSET,
            )
            tail = b""
            if size >= 60:
                rest = model[36:] if model is not None else _tail(size)
                tail = struct.pack("<I", next_id) + rest
                next_id += 1
            kept.append(head + tail)
        kept.sort(key=lambda record: struct.unpack_from("<I", record, 0)[0])
        self.stream.events[arrangement.playlist_at] = flp.Event(flp.PLAYLIST, b"".join(kept))
        return len(mine)

    @_changes
    def add_channel(
        self, name: str, block: list[flp.Event], *, replace: Channel | None = None
    ) -> int:
        """Add a channel made of ``block`` (a channel's events, from its `64`), named
        ``name``, after the last one, or in place of ``replace``. Returns its id."""
        index = self._scan()
        events = self.stream.events
        if not block or block[0].id != flp.CHANNEL:
            raise ProjectError("A channel's events start with its own event.")
        if replace is None and len(index.channels) >= MAX_CHANNELS:
            raise ProjectError(f"The project already has {MAX_CHANNELS} channels.")
        iid = replace.iid if replace is not None else (
            max((channel.iid for channel in index.channels), default=-1) + 1
        )
        made = [flp.Event(event.id, event.data) for event in block]
        made[0] = flp.word(flp.CHANNEL, iid)
        label = flp.Event(flp.CHANNEL_NAME, self.stream.encoded(name))
        for at, event in enumerate(made):
            if event.id == flp.CHANNEL_NAME:
                made[at] = label
                break
        else:
            after = next(
                (at for at, event in enumerate(made) if event.id == flp.PLUGIN_WRAPPER), 1
            )
            made.insert(after + 1, label)
        if replace is not None:
            events[replace.start : replace.end] = made
        else:
            at = index.channels[-1].end if index.channels else len(events)
            events[at:at] = made
            self.stream.channels += 1
        return iid


def _window(clip: Clip, length: int) -> tuple[int, int]:
    """The ticks of its pattern a clip plays: its offsets, or with none the pattern's
    own length, whatever the clip's length says."""
    if clip.start is None or clip.end is None:
        return 0, length
    return clip.start, clip.end


def _tail(size: int) -> bytes:
    """What follows a new clip's id, for a record of ``size`` bytes."""
    if size == 60:
        return _TAIL_60[:24]
    if size == 80:
        return _TAIL_60[:24] + _TAIL_80
    return _TAIL_60[:24] + _TAIL_88


def _notes(data: bytes) -> list[Note]:
    notes = []
    for at in range(0, len(data) - _NOTE.size + 1, _NOTE.size):
        position, _flags, channel, length, key, *_rest, velocity, _x, _y = _NOTE.unpack_from(
            data, at
        )
        notes.append(Note(position, length, key, velocity, channel, data[at : at + _NOTE.size]))
    return notes


def channel_block(stream: flp.Stream, channel: Channel) -> list[flp.Event]:
    """A copy of a channel's events."""
    return [flp.Event(e.id, e.data) for e in stream.events[channel.start : channel.end]]


def preset_block(preset: flp.Stream) -> list[flp.Event]:
    """The channel a channel preset (`.fst` saved from the rack) holds: its events from
    the channel's own on."""
    for at, event in enumerate(preset.events):
        if event.id == flp.CHANNEL:
            return [flp.Event(e.id, e.data) for e in preset.events[at:]]
    raise ProjectError("This preset holds no channel.")


def transcoded(events: list[flp.Event], source: flp.Stream, target: flp.Stream) -> list[flp.Event]:
    """``events`` of ``source`` as ``target`` stores them: a preset saved by an old FL
    Studio keeps its text one byte a character, and a newer project two."""
    if source.unicode == target.unicode:
        return [flp.Event(event.id, event.data) for event in events]
    return [
        flp.Event(event.id, target.encoded(source.text(event)))
        if event.id in _TEXT_IDS else flp.Event(event.id, event.data)
        for event in events
    ]


def with_sample(stream: flp.Stream, block: list[flp.Event], path: str) -> list[flp.Event]:
    """``block`` as a sampler playing the file at ``path``, with no plugin."""
    made = [e for e in block if e.id not in (flp.SAMPLE_PATH, flp.PLUGIN_DATA)]
    for at, event in enumerate(made):
        if event.id == flp.CHANNEL_TYPE:
            made[at] = flp.byte(flp.CHANNEL_TYPE, SAMPLER)
        elif event.id == flp.PLUGIN_INTERNAL_NAME:
            made[at] = flp.Event(event.id, stream.encoded(""))
    # The sample's path sits after the loop setting (id 20), near the block's end.
    after = max((at for at, event in enumerate(made) if event.id == 20), default=len(made) - 1)
    made.insert(after + 1, flp.Event(flp.SAMPLE_PATH, stream.encoded(path)))
    return made


def with_plugin(block: list[flp.Event], plugin: list[flp.Event]) -> list[flp.Event]:
    """``block`` playing a native plugin: ``plugin`` is a plugin preset's events (its own
    name, its window and its state), already as the project stores text."""
    by_id = {event.id: event for event in plugin}
    if flp.PLUGIN_INTERNAL_NAME not in by_id:
        raise ProjectError("This preset names no plugin.")
    made = [e for e in block if e.id not in (flp.SAMPLE_PATH, flp.PLUGIN_DATA)]
    state = by_id.get(flp.PLUGIN_DATA)
    out: list[flp.Event] = []
    placed = False
    for event in made:
        if event.id == flp.CHANNEL_TYPE:
            out.append(flp.byte(flp.CHANNEL_TYPE, PLUGIN))
        elif event.id in (flp.PLUGIN_INTERNAL_NAME, flp.PLUGIN_WRAPPER) and event.id in by_id:
            out.append(flp.Event(event.id, by_id[event.id].data))
        elif event.id == flp.CHANNEL_ENABLED and state is not None and not placed:
            # The plugin's state goes before the channel's own settings start.
            out.append(flp.Event(flp.PLUGIN_DATA, state.data))
            out.append(event)
            placed = True
        else:
            out.append(event)
    if state is not None and not placed:
        out.append(flp.Event(flp.PLUGIN_DATA, state.data))
    return out
