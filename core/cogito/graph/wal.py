"""The write-ahead journal.

Every event of a turn is appended and fsynced here before anything tries to reach Neo4j.
So a turn survives the database being down, a crash mid-turn loses nothing, and the whole
graph can be rebuilt from the log.

Nothing queries this file. It is a journal, not a store, which keeps the "context lives in
a graph" rule honest. Besides the graph's own replay it has two readers, and both replay
rather than query. `graph.history`, only when Neo4j cannot be reached, replays the events
in memory the way the projections would, so the desktop can still show the project's
thread. `graph.resume`, when the app reopens a project, reads back the session the
conversation continues in: the journal is the only place a message's blocks are kept, and
the only complete record when the app was killed with the graph behind.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from cogito.ids import new_id

try:  # POSIX: an advisory lock the journal's own appends never wait on.
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

#: How many bytes before a remembered line end are kept to check the file still holds the
#: same bytes there. A choice: enough to span a few short lines, small enough to cost nothing.
_TAIL = 256


class _Fact(NamedTuple):
    """The line with this index ends, newline included, at this byte offset of the file.

    ``tail`` is the (up to) `_TAIL` bytes that end at ``offset``, and ``file_id`` the
    device and inode it was seen on. What a fact says depends only on the bytes before
    ``offset``, which an append-only file never changes, so it stays true until the file is
    cut or replaced; the tail is how that is noticed.
    """

    index: int
    offset: int
    tail: bytes
    file_id: tuple[int, int]


@dataclass(frozen=True, slots=True)
class Event:
    """One durable fact about a session. ``kind`` selects its projection into the graph."""

    kind: str
    data: Mapping[str, Any]
    id: str = field(default_factory=new_id)
    at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_json(self) -> str:
        return json.dumps(
            {"id": self.id, "at": self.at, "kind": self.kind, "data": dict(self.data)},
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )

    @classmethod
    def from_json(cls, line: str) -> Event:
        payload = json.loads(line)
        return cls(
            kind=payload["kind"],
            data=payload.get("data", {}),
            id=payload["id"],
            at=payload["at"],
        )


class Journal:
    """Append-only log for one session, with a checkpoint of what reached the graph.

    The checkpoint is a separate file because the log is never rewritten: marking a line as
    projected in place would make the log mutable, and a mutable log cannot be trusted to
    replay.

    A read starts at the nearest line end it already knows instead of at byte 0, so a store
    that records an event and projects what is pending reads the new lines, not the whole
    file. The offsets live in memory only (the files on disk are unchanged), and only for
    lines that end in a newline: a torn last line gets its newline from the next append, so
    where it ends is not known yet.

    Three facts are kept at most: the one for the last checkpoint, the furthest line read,
    and the line yielded last. A fact is used only after checking against the open file:
    same device and inode, long enough, and the last 256 bytes before the offset unchanged.
    Anything else drops it and the read scans from byte 0. A file rewritten in place around
    a remembered line end is not detected; an append-only journal is never rewritten.

    `append` takes ``_lock`` and never touches the facts: it adds bytes after every line a
    fact describes. A fact is an immutable tuple that names its file, and a reference to it
    is replaced whole: under ``_facts_lock`` (no I/O waits on it) for the checkpoint and the
    furthest line, and by a plain store, to keep a read of every line cheap, for the line
    yielded last, which a reader ignores unless it names the file the read opened. So a read
    on another thread (the store's flusher) sees an old fact or a new one, each true of the
    file on its own.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._checkpoint_path = path.with_suffix(".ckpt")
        self._lock = threading.Lock()
        self._facts_lock = threading.Lock()
        self._file_id: tuple[int, int] | None = None
        self._at_checkpoint: _Fact | None = None
        self._furthest: _Fact | None = None
        self._latest: _Fact | None = None
        self._path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> Path:
        return self._path

    def append(self, event: Event) -> Event:
        """Append and fsync. Returns the event so callers can chain.

        If the previous process died mid-write, the file ends without a newline, so that
        torn line is terminated first. Otherwise the new entry would be joined onto the
        broken one and both would be lost when the log is read back.
        """
        payload = event.to_json().encode("utf-8")
        with self._lock, self._path.open("a+b") as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell() > 0:
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    handle.write(b"\n")
            handle.write(payload + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        return event

    def read(
        self, *, after_index: int = -1, only: Sequence[bytes] = ()
    ) -> Iterator[tuple[int, Event]]:
        """Yield ``(index, event)`` for entries after ``after_index``.

        ``only``, when given, holds byte strings a line must contain one of to be parsed at
        all (``b'"kind":"message_appended"'``, as `Event.to_json` writes it), so a reader
        that wants a few kinds does not decode every other line. A matching line is still
        parsed and returned whole; the caller checks ``event.kind``.

        A truncated line (a crash mid-write can cut a multi-byte character as well as the
        JSON) is skipped rather than raised, and logged when it is not valid UTF-8: the
        journal exists to recover what is there. The file is read as bytes and decoded a
        line at a time, so one torn character costs only its own line.
        """
        if not self._path.exists():
            return
        with self._path.open("rb") as handle:
            status = os.fstat(handle.fileno())
            file_id = (status.st_dev, status.st_ino)
            known = self._starting_fact(handle, file_id, status.st_size, after_index)
            start = known.index if known else -1
            index = start
            handle.seek(known.offset if known else 0)
            offset = -1  # where the line just read ends; counted from the first line kept
            raw = b""
            yielded: _Fact | None = None  # the fact for the line yielded last
            try:
                for raw in handle:
                    index += 1
                    if index <= after_index:
                        continue
                    offset = handle.tell() if offset < 0 else offset + len(raw)
                    if only and not any(marker in raw for marker in only):
                        continue
                    try:
                        line = raw.decode("utf-8").strip()
                    except UnicodeDecodeError:
                        log.warning(
                            "%s: line %d is not valid UTF-8 (a torn write); skipped",
                            self._path,
                            index,
                        )
                        continue
                    if not line:
                        continue
                    try:
                        event = Event.from_json(line)
                    except (json.JSONDecodeError, KeyError):
                        continue
                    if raw.endswith(b"\n"):
                        if len(raw) >= min(_TAIL, offset):
                            yielded = _Fact(index, offset, raw[-_TAIL:], file_id)
                        else:
                            yielded = self._fact_at(handle, file_id, index, offset)
                        if yielded is not None:
                            self._latest = yielded
                    yield index, event
            finally:
                if index > start:
                    self._learn_furthest(handle, file_id, index, raw, yielded, start)

    def _learn_furthest(
        self,
        handle: Any,
        file_id: tuple[int, int],
        index: int,
        raw: bytes,
        yielded: _Fact | None,
        start: int,
    ) -> None:
        """Remember where the last line this read saw that ends in a newline ends.

        ``raw`` is the line numbered ``index``. Only the last line of a file can lack its
        newline, so when it does, the line before it is the one that ends the read.
        """
        end = handle.tell()
        if not raw.endswith(b"\n"):
            index, end = index - 1, end - len(raw)
            if index <= start:
                return
        fact = yielded if yielded is not None and yielded.index == index else None
        fact = fact or self._fact_at(handle, file_id, index, end)
        if fact is not None:
            self._learn(file_id, fact)

    @staticmethod
    def _fact_at(handle: Any, file_id: tuple[int, int], index: int, offset: int) -> _Fact | None:
        """The fact for the line that ends at ``offset``, with the bytes that end there,
        read without moving the handle (``pread``), or by seeking and back where there is
        none."""
        size = min(_TAIL, offset)
        try:
            if hasattr(os, "pread"):
                tail = os.pread(handle.fileno(), size, offset - size)
            else:
                handle.seek(offset - size)
                tail = handle.read(size)
                handle.seek(offset)
        except OSError:
            return None
        return _Fact(index, offset, tail, file_id) if len(tail) == size else None

    def _starting_fact(
        self, handle: Any, file_id: tuple[int, int], size: int, after_index: int
    ) -> _Fact | None:
        """The remembered line end nearest to ``after_index`` that the file still holds."""
        with self._facts_lock:
            if self._file_id != file_id:
                self._file_id = file_id
                self._at_checkpoint = self._furthest = self._latest = None
            candidates = [
                fact
                for fact in (self._at_checkpoint, self._furthest, self._latest)
                if fact is not None and fact.file_id == file_id and fact.index <= after_index
            ]
        for fact in sorted(candidates, key=lambda fact: -fact.index):
            if fact.offset <= size:
                handle.seek(fact.offset - len(fact.tail))
                if handle.read(len(fact.tail)) == fact.tail:
                    return fact
            self._forget(fact)
        return None

    def _forget(self, fact: _Fact) -> None:
        with self._facts_lock:
            if self._at_checkpoint is fact:
                self._at_checkpoint = None
            if self._furthest is fact:
                self._furthest = None
            if self._latest is fact:
                self._latest = None

    def _learn(self, file_id: tuple[int, int], fact: _Fact) -> None:
        """Remember the furthest line end, unless the file was replaced since this read
        opened it."""
        with self._facts_lock:
            if self._file_id != file_id:
                return
            if self._furthest is None or fact.index > self._furthest.index:
                self._furthest = fact

    @property
    def checkpoint(self) -> int:
        """Index of the last entry known to have reached the graph, or -1."""
        try:
            return int(self._checkpoint_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return -1

    def set_checkpoint(self, index: int) -> None:
        temporary = self._checkpoint_path.with_suffix(".ckpt.tmp")
        temporary.write_text(str(index), encoding="utf-8")
        temporary.replace(self._checkpoint_path)
        with self._facts_lock:
            self._at_checkpoint = next(
                (
                    fact
                    for fact in (self._latest, self._furthest, self._at_checkpoint)
                    if fact is not None and fact.file_id == self._file_id and fact.index == index
                ),
                None,
            )

    def pending(self) -> Iterator[tuple[int, Event]]:
        """Entries written to the log that the graph has not acknowledged yet."""
        return self.read(after_index=self.checkpoint)

    def pending_count(self) -> int:
        return sum(1 for _ in self.pending())


class JournalLock:
    """One writer's hold on a journal, for as long as it appends to it.

    A conversation continues in the journal that already holds it (`graph.resume`), so two
    writers could otherwise reach one journal: a core still exiting while the next one opens
    the project (the desktop switches projects by stopping one core and starting another),
    or a `cogito chat` on the same project. Two writers of one session interleave their
    messages under the same seqs. Whoever builds a writer takes this lock first; a journal
    someone else holds is not continued (`cli._OpenConversations.claim`).

    It is `fcntl.flock` on the journal itself: advisory, so it never blocks an append, and
    tied to this open file, so a second holder in the same process is refused too. The OS
    drops it when the process ends, however it ends. Windows has no `fcntl` and its
    byte-range locks are mandatory (they would block the journal's own appends), so there
    this holds nothing and logs that. The gap is two processes on one project at once,
    which the desktop does not do; within one process `cli._OpenConversations` still keeps
    writers apart.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._handle: Any = None

    @property
    def held(self) -> bool:
        return self._handle is not None

    def acquire(self, wait: float = 0.0) -> bool:
        """True once this holds the journal; False when another writer still does after
        ``wait`` seconds."""
        if self._handle is not None:
            return True
        if fcntl is None:  # pragma: no cover - Windows
            log.debug("%s: no journal lock on this platform", self._path)
            self._handle = True
            return True
        self._path.parent.mkdir(parents=True, exist_ok=True)
        handle = self._path.open("a+b")
        deadline = time.monotonic() + max(0.0, wait)
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                if time.monotonic() >= deadline:
                    handle.close()
                    return False
                time.sleep(0.05)
                continue
            self._handle = handle
            return True

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None or handle is True:
            return
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
