"""An FL Studio file as its events, read and written back without loss.

A project (`.flp`), a preset (`.fst`) and a score (`.fsc`) are one format: a header
(`FLhd`: the kind of file, the channel count, the ticks in a quarter note) and one chunk
(`FLdt`) of events. An event is an id and a value, and the id says how long the value is:

    0-63     one byte
    64-127   two bytes
    128-191  four bytes
    192-255  a length (seven bits a byte, low first), then that many bytes

Nothing here knows what an event means. Every event is kept as its id and its bytes and
written back as it was, so a change made by `project` touches only the events it builds
and the rest of the file is the same bytes FL Studio wrote.

The format is not published. It is read from PyFLP (demberto, and the fork Meowrium keeps
for FL Studio 2024 to 2026; GPL-3.0) and DawVert (SatyrDiamond; GPL-3.0), both read on
2026-12-01; no code is taken from either.

One exception to the table is ours, read from the bytes of FL Studio 2026.2's own files on
2026-12-01: from 25.2.3 the event 172 holds one byte. It comes right after the
registration event as `AC 01 01 00`, then a text event naming the program
(`FL Studio 25.2.3.5164`), in all 183 files that have it, and as `AC 00 01 00 00 00` in
four. Read as four bytes, or as a length and that many bytes (the fork's rule for 2026),
the events after it are framed wrong: the file still comes back byte for byte, but the
tempo, the current pattern and the title are never seen. Those 168 projects (saved by
versions 10.9 to 26.1) and 10,091 presets and scores all come back byte for byte.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

_HEADER = struct.Struct("<4sIhHH")
_HEADER_SIZE = _HEADER.size + 8
#: The largest file read. FL Studio's own demo songs are under 8 MB; a file past this is
#: not a project anyone wrote notes into.
MAX_BYTES = 64 * 1024 * 1024
#: The most events in one file. The demo songs hold under 20,000. Every event is an
#: object, so a file of two-byte events would otherwise cost far more than its size.
MAX_EVENTS = 1_000_000

# The kinds of file (the header's format word).
PROJECT = 0
SCORE = 0x10
CHANNEL_STATE = 0x20
PLUGIN_STATE = 0x30

# Events `project` reads or writes, by FL Studio's own order of ids.
CHANNEL_ENABLED = 0
#: 1 when the project plays its playlist, 0 when it plays the current pattern. PyFLP
#: names it "loop active"; set to 0, FL Studio 2026.2 rendered one bar of an eight-bar
#: playlist, and set to 1 all eight (2026-12-01).
SONG_MODE = 9
TIME_NUMERATOR = 17
TIME_DENOMINATOR = 18
CHANNEL_TYPE = 21
REGISTERED = 28
CHANNEL = 64
PATTERN = 65
CURRENT_PATTERN = 67
ARRANGEMENT = 99
CURRENT_ARRANGEMENT = 100
PLUGIN_COLOR = 128
TEMPO = 156
#: Holds one byte from FL Studio 2025, where the table above says four.
SAVED_BY_MARK = 172
LEGACY_CHANNEL_NAME = 192
PATTERN_NAME = 193
TITLE = 194
SAMPLE_PATH = 196
VERSION = 199
LICENSEE = 200
PLUGIN_INTERNAL_NAME = 201
CHANNEL_NAME = 203
INSERT_NAME = 204
PLUGIN_WRAPPER = 212
PLUGIN_DATA = 213
NOTES = 224
REMOTE_CONTROL = 226
PLAYLIST = 233
TRACK = 238
TRACK_NAME = 239
ARRANGEMENT_NAME = 241

#: From this version text is UTF-16; before it, one byte a character (PyFLP).
_UNICODE_FROM = (11, 5)


class FlpError(ValueError):
    """What is wrong with a file, worded for the model."""


@dataclass(slots=True)
class Event:
    id: int
    data: bytes

    def number(self) -> int:
        """The value of a one, two or four byte event."""
        return int.from_bytes(self.data, "little")


@dataclass(slots=True)
class Stream:
    #: `PROJECT`, `SCORE`, `CHANNEL_STATE` or `PLUGIN_STATE`.
    format: int
    #: Channels in the rack, as the header counts them.
    channels: int
    #: Ticks in a quarter note.
    ppq: int
    events: list[Event]
    #: The version that saved the file, as numbers (`(24, 2, 99, 4720)`); empty when the
    #: file does not say.
    version: tuple[int, ...] = ()

    @property
    def unicode(self) -> bool:
        return self.version >= _UNICODE_FROM

    def text(self, event: Event) -> str:
        """An event's text. The version event is always one byte a character."""
        if self.unicode and event.id != VERSION:
            return event.data.decode("utf-16-le", "replace").rstrip("\0")
        return event.data.split(b"\0")[0].decode("latin-1")

    def encoded(self, text: str) -> bytes:
        """``text`` as this file's version stores it, with its closing zero."""
        if self.unicode:
            return (text + "\0").encode("utf-16-le")
        return text.encode("latin-1", "replace") + b"\0"


def _fixed(event_id: int, version: tuple[int, ...]) -> int:
    """How many bytes an event below 192 holds."""
    if event_id < 64 or (event_id == SAVED_BY_MARK and version >= (25,)):
        return 1
    return 2 if event_id < 128 else 4


def read_file(path: Path) -> bytes:
    """A file's bytes, its size checked before any are read."""
    if (size := path.stat().st_size) > MAX_BYTES:
        raise FlpError(
            f"The file is {size // (1024 * 1024)} MB, over the {MAX_BYTES // (1024 * 1024)} "
            "MB this tool reads, which no project is."
        )
    with path.open("rb") as handle:
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise FlpError(f"The file is over {MAX_BYTES // (1024 * 1024)} MB, which no project is.")
    return data


def parse(data: bytes) -> Stream:
    """The events of a file. Refuses what is not one, saying what it found."""
    if len(data) < _HEADER_SIZE:
        raise FlpError("The file is too short to be an FL Studio file.")
    if len(data) > MAX_BYTES:
        raise FlpError(f"The file is over {MAX_BYTES // (1024 * 1024)} MB, which no project is.")
    magic, header_size, file_format, channels, ppq = _HEADER.unpack_from(data, 0)
    if magic != b"FLhd" or header_size != 6 or data[_HEADER.size : _HEADER.size + 4] != b"FLdt":
        raise FlpError(
            "This is not an FL Studio file: it does not start with FL Studio's header. A "
            "zipped project (.zip) must be unpacked first."
        )
    size = int.from_bytes(data[_HEADER.size + 4 : _HEADER_SIZE], "little")
    end = _HEADER_SIZE + size
    if end != len(data):
        raise FlpError(
            f"The file says it holds {size:,} bytes of events and has "
            f"{len(data) - _HEADER_SIZE:,}: it is cut short or damaged."
        )
    events: list[Event] = []
    version: tuple[int, ...] = ()
    at = _HEADER_SIZE
    while at < end:
        event_id = data[at]
        at += 1
        if event_id < 192:
            length = _fixed(event_id, version)
        else:
            length = shift = 0
            while True:
                if at >= end:
                    raise FlpError("The file ends inside an event: it is cut short or damaged.")
                byte = data[at]
                at += 1
                length |= (byte & 0x7F) << shift
                shift += 7
                if not byte & 0x80:
                    break
        if at + length > end:
            raise FlpError("The file ends inside an event: it is cut short or damaged.")
        if len(events) >= MAX_EVENTS:
            raise FlpError(
                f"The file holds over {MAX_EVENTS:,} events, which no project does: it is "
                "not a project or it is damaged."
            )
        events.append(Event(event_id, data[at : at + length]))
        at += length
        if event_id == VERSION and not version:
            text = events[-1].data.split(b"\0")[0].decode("ascii", "replace")
            version = tuple(int(part) for part in text.split(".") if part.isdigit())
    return Stream(file_format, channels, ppq, events, version)


def build(stream: Stream) -> bytes:
    """The file ``stream`` describes."""
    body = bytearray()
    for event in stream.events:
        body.append(event.id)
        if event.id < 192:
            fixed = _fixed(event.id, stream.version)
            if len(event.data) != fixed:
                raise FlpError(
                    f"Event {event.id} holds {len(event.data)} bytes where {fixed} go."
                )
        else:
            length = len(event.data)
            while True:
                byte = length & 0x7F
                length >>= 7
                body.append(byte | (0x80 if length else 0))
                if not length:
                    break
        body += event.data
    header = _HEADER.pack(b"FLhd", 6, stream.format, stream.channels, stream.ppq)
    return header + b"FLdt" + len(body).to_bytes(4, "little") + bytes(body)


def byte(event_id: int, value: int) -> Event:
    return Event(event_id, bytes([value & 0xFF]))


def word(event_id: int, value: int) -> Event:
    return Event(event_id, (value & 0xFFFF).to_bytes(2, "little"))


def dword(event_id: int, value: int) -> Event:
    return Event(event_id, (value & 0xFFFFFFFF).to_bytes(4, "little"))
