"""Delete one conversation for good: «Eliminar» in the sessions sidebar.

Archiving hides a conversation; this removes what Cogito kept of it. The person gets a
moment to take it back first, so it happens in two steps:

1. The conversation is marked deleted (`conversations.set_mark`). Nothing shows or continues
   it from then on, and nothing else has changed: «Deshacer» only clears the mark.
2. `UNDO_SECONDS` later, `sweep` erases it. An app that closes before that erases it as it
   closes, since nothing is left to undo from.

What is erased: its messages and calls in the journal, the tool output it offloaded, the
copies kept to undo its edits, its nodes in the graph, and its messages in Cogito Estella.
What is not: the project's files, the trash (files the model deleted, which are the person's
to bring back), and the pages it published, which the gallery lists and deletes.

A subagent's session belongs to the conversation that started it. A journal that also holds
another conversation (one a reset started) keeps that one, rewritten whole through a
temporary file and a rename. Everything else about a journal stays append-only.

The graph and Estella may be down or not started. What is still owed to them is kept in
`.cogito/erase.json`, ids only, until each has taken it; every opening of the project and
every deletion goes on with it. Estella has no way to drop a source, but ingesting one again
replaces what it held, so each message is replaced by `_STUB`.

Known limit: a long document or output Estella indexed by its content (`graph.documents`)
is shared by the project's conversations and stays in that index.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import tempfile
import threading
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from cogito.config import paths
from cogito.graph import conversations, resume
from cogito.graph.driver import GraphUnavailable
from cogito.graph.wal import Journal, JournalLock

log = logging.getLogger(__name__)

#: How long «Deshacer» can bring a deleted conversation back (the person's, 2026-12-24).
UNDO_SECONDS = 8.0

LEDGER_FILE = "erase.json"

#: What a message's text becomes in Estella. Not empty (Estella refuses that) and not a path
#: (Estella would read it).
_STUB = "(erased message)"

#: Events whose string fields name what they record; a journal line naming one of these is
#: that session's (`_belongs`).
_ID_FIELDS = ("id", "key", "session_id", "message_id", "parent_id", "child_id", "rewind_id")

#: One transaction each, so a long conversation is not one huge one.
_BATCH = 500

_LOCK = threading.RLock()


class _Driver(Protocol):
    def query(self, cypher: str, **parameters: Any) -> list[dict[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class _Found:
    """What one journal holds of a conversation."""

    sessions: frozenset[str]
    messages: frozenset[str]
    undo_keys: frozenset[str]
    #: Whether the journal holds nothing else.
    whole: bool


# -- the journal -----------------------------------------------------------------------------


def _survey(path: Path, root: str) -> _Found | None:
    """What ``path`` holds of the conversation that started at ``root``, or None."""
    started: list[str] = []
    edges: dict[str, set[str]] = {}
    messages: dict[str, str] = {}
    undo: dict[str, str] = {}
    delegated: set[str] = set()
    folded: set[str] = set()
    for _, event in Journal(path).read():
        data = event.data
        if event.kind == "session_started":
            started.append(str(data.get("id")))
        elif event.kind in ("session_compacted", "session_delegated"):
            child = str(data.get("child_id"))
            edges.setdefault(str(data.get("parent_id")), set()).add(child)
            (delegated if event.kind == "session_delegated" else folded).add(child)
        elif event.kind == "message_appended":
            messages[str(data.get("id"))] = str(data.get("session_id"))
        elif event.kind == "undo_recorded":
            undo[str(data.get("key"))] = str(data.get("session_id"))
    if root not in started and root not in messages.values():
        return None
    mine: set[str] = set()
    pending = [root]
    while pending:
        session = pending.pop()
        if session not in mine:
            mine.add(session)
            pending.extend(edges.get(session, ()))
    return _Found(
        sessions=frozenset(mine),
        messages=frozenset(m for m, session in messages.items() if session in mine),
        undo_keys=frozenset(k for k, session in undo.items() if session in mine),
        whole=not (set(started) | set(messages.values())) - mine,
    )


def _belongs(data: Mapping[str, Any], gone: Collection[str]) -> bool:
    return any(isinstance(data.get(name), str) and data[name] in gone for name in _ID_FIELDS)


def _rewrite(path: Path, found: _Found) -> None:
    """The journal without this conversation's lines, and its checkpoint moved with them."""
    gone = found.sessions | found.messages | found.undo_keys
    journal = Journal(path)
    reached = journal.checkpoint
    kept = kept_reached = 0
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".erase-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            for index, event in journal.read():
                if _belongs(event.data, gone):
                    continue
                handle.write(event.to_json() + "\n")
                kept += 1
                if index <= reached:
                    kept_reached = kept
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
    journal.set_checkpoint(kept_reached - 1)


# -- the ledger ------------------------------------------------------------------------------


def _ledger_path(project_root: Path) -> Path:
    return paths.project_dir(project_root) / LEDGER_FILE


def _read_ledger(project_root: Path) -> dict[str, list[str]]:
    try:
        raw = json.loads(_ledger_path(project_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    return {
        name: [item for item in raw.get(name) or () if isinstance(item, str)]
        for name in ("graph", "estella")
    }


def _change_ledger(project_root: Path, change: Callable[[dict[str, list[str]]], None]) -> None:
    with _LOCK:
        ledger = _read_ledger(project_root)
        change(ledger)
        target = _ledger_path(project_root)
        if not any(ledger.values()):
            target.unlink(missing_ok=True)
            return
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(ledger), encoding="utf-8")
        temporary.replace(target)


# -- erasing ---------------------------------------------------------------------------------


def _due(mark: conversations.Mark, now: datetime, grace: float) -> bool:
    if mark.deleted_at is None:
        return False
    try:
        since = datetime.fromisoformat(mark.deleted_at)
    except ValueError:
        return True
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    # A clock set back must not keep it for good.
    return abs((now - since).total_seconds()) >= grace


def _erase_files(project_root: Path, root: str) -> bool:
    """Take the conversation out of the project's `.cogito/`. False when a journal that holds
    it is being written: nothing of that journal is touched and a later sweep goes on."""
    done = True
    for _, path in resume.journals(project_root):
        found = _survey(path, root)
        if found is None:
            continue
        lock = JournalLock(path)
        if not lock.acquire():
            done = False
            continue
        try:
            # Owed first: a crash from here on still ends with the graph and Estella clean.
            def owe(ledger: dict[str, list[str]], found: _Found = found) -> None:
                ledger["graph"] = sorted({*ledger["graph"], *found.sessions})
                ledger["estella"] = sorted({*ledger["estella"], *found.messages})

            _change_ledger(project_root, owe)
            if not found.whole:
                _rewrite(path, found)
        finally:
            lock.release()
        if found.whole:
            # After the lock is let go: Windows does not delete a file still open.
            path.unlink(missing_ok=True)
            path.with_suffix(".ckpt").unlink(missing_ok=True)
        for session in found.sessions:
            shutil.rmtree(paths.artifacts_dir(project_root, session), ignore_errors=True)
        kept = paths.undo_dir(project_root)
        if kept.is_dir() and found.undo_keys:
            for copy in kept.iterdir():
                if copy.is_file() and copy.stem in found.undo_keys:
                    copy.unlink(missing_ok=True)
    return done


def sweep(
    project_root: Path,
    *,
    held: Collection[str] = (),
    grace: float = UNDO_SECONDS,
    now: datetime | None = None,
) -> list[str]:
    """Erase the project's deleted conversations whose time to undo has passed, except those
    in ``held`` (open in a window, or in a journal an open one writes). Returns the roots
    erased. The graph and Estella follow with `settle_graph` and `settle_estella`."""
    moment = now if now is not None else datetime.now().astimezone()
    erased = []
    with _LOCK:
        for root, mark in conversations.read_marks(project_root).items():
            if root in held or not _due(mark, moment, grace):
                continue
            try:
                if _erase_files(project_root, root):
                    conversations.drop_mark(project_root, root)
                    erased.append(root)
            except OSError as exc:
                log.warning("erase: %s was not fully erased yet: %s", root, exc)
    return erased


_GRAPH = (
    """
    MATCH (m:Message) WHERE m.session_id IN $ids
    WITH m LIMIT $batch
    OPTIONAL MATCH (m)-[:INVOKED]->(t:ToolCall)
    OPTIONAL MATCH (t)-[:PRODUCED]->(a:Artifact)
    DETACH DELETE a, t, m
    """,
    """
    MATCH (s:Session)-[:RECORDED|HAS_TODO|RAN_GATE|RESOLVED|EVICTED]->(x)
    WHERE s.id IN $ids AND NOT x:Session AND NOT x:Message
    WITH DISTINCT x LIMIT $batch
    DETACH DELETE x
    """,
    "MATCH (s:Session) WHERE s.id IN $ids WITH s LIMIT $batch DETACH DELETE s",
)


def settle_graph(project_root: Path, driver: _Driver) -> bool:
    """Take what is owed out of the graph. False when it cannot be reached."""
    owed = _read_ledger(project_root)["graph"]
    if not owed:
        return True
    try:
        for statement in _GRAPH:
            while True:
                rows = driver.query(
                    statement + " RETURN count(*) AS n", ids=owed, batch=_BATCH
                )
                if not rows or not rows[0]["n"]:
                    break
    except GraphUnavailable as exc:
        log.info("erase: the graph is not answering; later (%s)", exc)
        return False

    def settle(ledger: dict[str, list[str]]) -> None:
        ledger["graph"] = [s for s in ledger["graph"] if s not in set(owed)]

    _change_ledger(project_root, settle)
    return True


class _Estella(Protocol):
    def submit(
        self, text: str, source: str, done: Callable[[bool], None] | None = None
    ) -> None: ...


#: Messages already queued to an Estella of this process, so one sweep does not queue them
#: again behind another.
_queued: set[str] = set()


def settle_estella(project_root: Path, estella: _Estella) -> int:
    """Queue what is owed to the conversation graph's Estella; returns how many. Each leaves
    the ledger once Estella has taken it, at the end of the queue rather than one write a
    message."""
    with _LOCK:
        owed = [m for m in _read_ledger(project_root)["estella"] if m not in _queued]
        _queued.update(owed)
    taken: set[str] = set()

    def done(message: str, last: bool) -> Callable[[bool], None]:
        def finish(ok: bool) -> None:
            if ok:
                taken.add(message)
            with _LOCK:
                _queued.discard(message)
            if last and taken:
                _change_ledger(project_root, settle)

        return finish

    def settle(ledger: dict[str, list[str]]) -> None:
        ledger["estella"] = [m for m in ledger["estella"] if m not in taken]

    for index, message in enumerate(owed, 1):
        estella.submit(_STUB, f"msg:{message}", done(message, index == len(owed)))
    return len(owed)

