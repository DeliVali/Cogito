"""A project's conversations, for the desktop's sessions sidebar.

A conversation is a root session and the sessions it was folded into (`COMPACTED_TO`). A
subagent's session (`DELEGATED_TO`) and a fold's child are never conversations of their
own. The window calls a conversation «sesión»; the server's window session is a handle on
one (`server/app.py`'s ``sessions``).

- **Listed from the journals, not the graph.** The journal is complete even with Neo4j down
  or behind (`graph.resume` says why), so the list answers whenever the files are there. A
  journal holds one opening's conversation and its folds, and also a root a reset started in
  it (`Engine.start_fresh`), so a journal can hold several conversations.
- **Read once per change.** Each journal's conversations are kept by the file's size and
  modification time, so only the journal being written is read again.
- **The person's own marks** (a title they gave, archived, deleted) live beside the journals in
  `.cogito/conversations.json`. The journal is the record of what was said; a title is a
  label on it. The file is written whole through a temporary file and a rename, under a
  file lock, and read tolerantly: missing or unreadable means no titles and nothing
  archived. The guard keeps the model out of `.cogito/`.

What a title is derived from is the person's first message, but telling a person's words
from a tool result or a harness notice is `loop.readback`'s job, above this layer. So this
module hands over the candidates (`ConversationFacts.openings`) and `server/history.py`
words the title.

Read-only apart from the marks file.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cogito import oslocks
from cogito.config import paths
from cogito.errors import CogitoError
from cogito.graph import resume
from cogito.graph.sessions import project_id_for

log = logging.getLogger(__name__)

#: The marks file, under the project's `.cogito/`, and the lock that guards its writes. The
#: lock is a file of its own: the marks file is replaced by a rename, which would leave a lock
#: held on the old one.
MARKS_FILE = "conversations.json"
_MARKS_LOCK = "conversations.lock"
MARKS_VERSION = 1

#: How `Message.transcript_text` opens a step's tool results (`loop.readback` holds the
#: real rule). Repeated here because the graph cannot import `loop`: it is only used to
#: count the messages of a journal written before a person's message was marked
#: (``point``).
_RESULT_MARKERS = ("[result] ", "[error] ")

#: Candidate texts handed over for a title when the journal does not mark the person's
#: messages: the first few user-role messages, one of which is the first instruction.
_LEGACY_CANDIDATES = 5


class NoConversation(CogitoError):
    """The project's journals hold no conversation with that id."""

    kind = "no_conversation"


class ConversationOpen(CogitoError):
    """A live engine of this core is already writing that conversation."""

    kind = "already_open"


class ConversationBusy(CogitoError):
    """Another process holds the conversation's journal (a `cogito chat`, a core still
    exiting)."""

    kind = "busy_elsewhere"


class ConversationUnreadable(CogitoError):
    """The conversation's journal cannot be read back: a file the core cannot open, or an
    entry this version cannot rebuild."""

    kind = "unreadable"


@dataclass(frozen=True, slots=True)
class ConversationFacts:
    """One conversation as its journal holds it."""

    id: str
    #: The live end of its fold chain: where it continues.
    leaf: str
    journal: Path
    created_at: str
    #: Its newest message's time, or ``created_at`` when it has none.
    last_at: str
    #: The person's and the assistant's messages over the lineage, a fold's copies counted
    #: once.
    messages: int
    #: Texts its title is worded from, in order (`server/history.py`'s `conversation_title`).
    openings: tuple[str, ...]
    #: The root and the sessions it was folded into, oldest first.
    sessions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Mark:
    """What the person set on one conversation."""

    title: str = ""
    archived_at: str | None = None
    #: Deleted, and erased once its time to undo has passed (`graph.erase`).
    deleted_at: str | None = None

    @property
    def archived(self) -> bool:
        return self.archived_at is not None

    @property
    def deleted(self) -> bool:
        return self.deleted_at is not None

    @property
    def hidden(self) -> bool:
        """Never the conversation a project opens on."""
        return self.archived or self.deleted


# -- reading the journals ------------------------------------------------------------------


def _when(stamp: str) -> datetime:
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _chain(replayed: resume.Replay, root: str) -> list[str]:
    """The root and the sessions it was folded into, in order."""
    chain = [root]
    while chain[-1] in replayed.child and replayed.child[chain[-1]] not in chain:
        chain.append(replayed.child[chain[-1]])
    return chain


def _facts(replayed: resume.Replay, root: str, journal: Path) -> ConversationFacts:
    sessions = _chain(replayed, root)
    leaf = sessions[-1]
    history = replayed.history(replayed.tip.get(leaf))
    marked = any(message.point is not None for message, _ in history)
    count = 0
    pointed: list[str] = []
    legacy: list[str] = []
    for message, restated in history:
        if restated:
            continue
        if message.role == "assistant":
            count += 1
        elif message.role == "user":
            if message.point is not None:
                count += 1
                pointed.append(message.text)
            elif not marked and not message.text.startswith(_RESULT_MARKERS):
                count += 1
                if len(legacy) < _LEGACY_CANDIDATES:
                    legacy.append(message.text)
    members = set(sessions)
    created = str(replayed.started.get(root, {}).get("at") or "")
    last = created
    for message in replayed.messages.values():
        if message.session_id not in members:
            continue
        if (message.session_id, message.seq) in replayed.discarded:
            continue
        if _when(message.at) > _when(last):
            last = message.at
    return ConversationFacts(
        id=root,
        leaf=leaf,
        journal=journal,
        created_at=created,
        last_at=last,
        messages=count,
        openings=tuple(pointed[:1]) if pointed else tuple(legacy),
        sessions=tuple(sessions),
    )


def _journal_conversations(path: Path, project_id: str) -> tuple[ConversationFacts, ...]:
    replayed = resume._read_journal(path)
    found = []
    for session_id, started in replayed.started.items():
        if started.get("project_id") != project_id or session_id in replayed.parent_session:
            continue
        if not replayed.eligible(session_id, project_id):
            continue  # a subagent's session, or a fold whose edge never reached the journal
        found.append(_facts(replayed, session_id, path))
    return tuple(found)


#: Per journal, its conversations, kept by the file's size and modification time.
_CACHE: dict[tuple[str, str], tuple[tuple[int, int], tuple[ConversationFacts, ...]]] = {}
_CACHE_LOCK = threading.Lock()


def list_conversations(project_root: Path) -> list[ConversationFacts]:
    """Every conversation of the project, newest message first. A journal that cannot be
    read is passed over."""
    project_id = project_id_for(project_root)
    by_id: dict[str, ConversationFacts] = {}
    for _, path in resume.journals(project_root):
        try:
            status = path.stat()
        except OSError:
            continue
        stamp = (status.st_size, status.st_mtime_ns)
        key = (str(path), project_id)
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            listed = cached[1]
        else:
            try:
                listed = _journal_conversations(path, project_id)
            except OSError as exc:
                log.warning("conversations: could not read %s: %s", path, exc)
                continue
            with _CACHE_LOCK:
                _CACHE[key] = (stamp, listed)
        for facts in listed:
            known = by_id.get(facts.id)
            if known is None or _when(facts.last_at) > _when(known.last_at):
                by_id[facts.id] = facts
    return sorted(by_id.values(), key=lambda f: (_when(f.last_at), f.id), reverse=True)


def find(project_root: Path, root: str) -> ConversationFacts | None:
    """The conversation that started at ``root``, or None."""
    return next((f for f in list_conversations(project_root) if f.id == root), None)


# -- the person's marks ----------------------------------------------------------------------


def marks_path(project_root: Path) -> Path:
    return paths.project_dir(project_root) / MARKS_FILE


def _parse(raw: Any) -> dict[str, Mark]:
    if not isinstance(raw, Mapping):
        return {}
    listed = raw.get("conversations")
    if not isinstance(listed, Mapping):
        return {}
    marks: dict[str, Mark] = {}
    for root, entry in listed.items():
        if not isinstance(root, str) or not isinstance(entry, Mapping):
            continue
        title = entry.get("title")
        archived = entry.get("archived_at")
        deleted = entry.get("deleted_at")
        marks[root] = Mark(
            title=title if isinstance(title, str) else "",
            archived_at=archived if isinstance(archived, str) and archived else None,
            deleted_at=deleted if isinstance(deleted, str) and deleted else None,
        )
    return marks


def read_marks(project_root: Path) -> dict[str, Mark]:
    """The person's titles and archive marks, by root. Missing or unreadable is none."""
    path = marks_path(project_root)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:  # ValueError: not UTF-8
        log.warning("conversations: could not read %s (%s); read as empty", path, exc)
        return {}
    try:
        return _parse(json.loads(text))
    except (ValueError, RecursionError):  # RecursionError: nested deeper than json reads
        log.warning("conversations: %s is not JSON; read as empty", path)
        return {}


def _write(project_root: Path, marks: Mapping[str, Mark]) -> None:
    target = marks_path(project_root)
    body = {
        "v": MARKS_VERSION,
        "conversations": {
            root: {
                "title": mark.title,
                "archived_at": mark.archived_at,
                **({"deleted_at": mark.deleted_at} if mark.deleted else {}),
            }
            for root, mark in sorted(marks.items())
            if mark.title or mark.hidden
        },
    }
    descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=".conversations-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(body, handle, ensure_ascii=False, indent=1)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


_UNCHANGED: Any = object()


def set_mark(
    project_root: Path,
    root: str,
    *,
    title: str | None = _UNCHANGED,
    archived: bool | None = _UNCHANGED,
    deleted: bool | None = _UNCHANGED,
    now: datetime | None = None,
) -> Mark:
    """Change one conversation's marks and return them. ``title`` "" clears the person's
    title; ``archived`` and ``deleted`` keep the first time they were set until undone."""

    def stamp(wanted: bool | None, before: str | None) -> str | None:
        if wanted is _UNCHANGED:
            return before
        if not wanted:
            return None
        if before is not None:
            return before
        moment = now if now is not None else datetime.now().astimezone()
        return moment.isoformat(timespec="seconds")

    directory = paths.ensure_project_dir(project_root)
    with (directory / _MARKS_LOCK).open("a", encoding="utf-8") as lock:
        oslocks.lock(lock)
        try:
            marks = read_marks(project_root)
            mark = marks.get(root, Mark())
            mark = Mark(
                title=mark.title if title is _UNCHANGED else title or "",
                archived_at=stamp(archived, mark.archived_at),
                deleted_at=stamp(deleted, mark.deleted_at),
            )
            marks[root] = mark
            _write(project_root, marks)
            return mark
        finally:
            oslocks.unlock(lock)


def drop_mark(project_root: Path, root: str) -> None:
    """Forget what the person set on a conversation that no longer exists."""
    directory = paths.ensure_project_dir(project_root)
    with (directory / _MARKS_LOCK).open("a", encoding="utf-8") as lock:
        oslocks.lock(lock)
        try:
            marks = read_marks(project_root)
            if marks.pop(root, None) is not None:
                _write(project_root, marks)
        finally:
            oslocks.unlock(lock)
