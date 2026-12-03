"""What a call that died mid-way leaves in the tool's cache, and its removal.

A call writes three kinds of things under Cogito's cache: the folder of a session it
started (with an `owner` file naming its process, and the host's `*.json` record OpenShot
writes there), the folder a picture is drawn in, and a note for each export it is making
(its process and the hidden file it renders to in the person's folder). A call that ends
removes its own. An edit in several parts also keeps a copy of the file as it was, for
`undo`, with a note of its process beside it; the conversation lets it go at its next
edit or undo of that project, or when it ends. When Cogito is killed they stay, and the
first call of the next tool removes them here: those of a process that has ended, or,
where the owner cannot be read, those old enough that no call can still own them.

Such an edit is also noted by its project (`note_edit`): how many parts, the file as it
was saved, the copy and the window. Another tool on the same project (the conversation
resumed when the project is opened again, or after a restart) reads it while the file is
still as that edit saved it, so its undo knows what it takes back. A note whose file has
changed since is removed here.

Which process owns a thing is `program.identity` (written), and `program.owner_alive`
and `program.started_at` (read); nothing else reads that text.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from . import program

__all__ = [
    "OWNER", "STALE_SECONDS", "adopt_copy", "drop_copy", "drop_edit_note", "edit_note",
    "keep_copy", "note_edit", "record_export", "sweep",
]

#: Things a crashed run left behind are removed once they are this old.
STALE_SECONDS = 12 * 3600.0
#: The file in a session's folder that names the process the session is for.
OWNER = "owner"


def record_export(cache: Path, scratch: Path) -> Path | None:
    """A note in the cache of the export writing ``scratch`` and of this process, so
    that if it dies mid-export the next sweep removes what was left in the person's
    folder."""
    folder = cache / "exports"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(prefix="export-", suffix=".json", dir=folder)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump({"owner": program.identity(os.getpid()), "scratch": str(scratch)},
                      stream)
        return Path(name)
    except OSError:
        return None


def keep_copy(cache: Path, project: Path) -> Path | None:
    """A copy of ``project`` as it is, in the cache, for `undo` to put back, with a note
    beside it naming this process: another conversation's sweep keeps it while this
    process runs, however long that is. None when it cannot be made."""
    folder = cache / "before"
    copy: Path | None = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(prefix="project-", suffix=".osp", dir=folder)
        os.close(handle)
        copy = Path(name)
        copy.with_suffix(".owner").write_text(program.identity(os.getpid()), encoding="utf-8")
        shutil.copyfile(project, copy)
        return copy
    except OSError:
        if copy is not None:
            drop_copy(copy)
        return None


def drop_copy(copy: Path) -> None:
    """Remove a copy `keep_copy` made, and its note."""
    for path in (copy, copy.with_suffix(".owner")):
        with contextlib.suppress(OSError):
            path.unlink()


def adopt_copy(cache: Path, copy: Path) -> Path | None:
    """Take over a copy another tool kept: moved to a name of this process's own, with its
    note, so the tool that kept it can no longer remove it. None when it is not one of the
    cache's copies or cannot be moved."""
    folder = cache / "before"
    if copy.parent != folder or not copy.name.startswith("project-") or not copy.is_file():
        return None
    taken: Path | None = None
    try:
        handle, name = tempfile.mkstemp(prefix="project-", suffix=".osp", dir=folder)
        os.close(handle)
        taken = Path(name)
        taken.with_suffix(".owner").write_text(program.identity(os.getpid()), encoding="utf-8")
        os.replace(copy, taken)
    except OSError:
        if taken is not None:
            drop_copy(taken)
        return None
    with contextlib.suppress(OSError):
        copy.with_suffix(".owner").unlink()
    return taken


def _edit_note(cache: Path, project: Path) -> Path:
    key = hashlib.sha256(os.fsencode(str(project))).hexdigest()[:32]
    return cache / "edits" / f"{key}.json"


def note_edit(
    cache: Path, project: Path, parts: int, saved: tuple[int, int], copy: Path | None,
    window: tuple[str, int] | None,
) -> None:
    """Note the last edit of ``project``: made in ``parts`` parts and saved as ``saved``
    (the file's mtime and size), with the copy kept before it and the window it was made
    in (its session, and its revision right after it)."""
    note = _edit_note(cache, project)
    scratch: str | None = None
    try:
        note.parent.mkdir(parents=True, exist_ok=True)
        handle, scratch = tempfile.mkstemp(prefix=".note-", suffix=".json", dir=note.parent)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump({
                "project": str(project), "parts": parts, "saved": list(saved),
                "copy": str(copy) if copy is not None else None,
                "window": list(window) if window is not None else None,
            }, stream)
        os.replace(scratch, note)
    except OSError:
        if scratch is not None:
            with contextlib.suppress(OSError):
                os.unlink(scratch)


def drop_edit_note(cache: Path, project: Path) -> None:
    """Remove the note of the last edit of ``project``."""
    with contextlib.suppress(OSError):
        _edit_note(cache, project).unlink()


def edit_note(
    cache: Path, project: Path, stamp: tuple[int, int] | None
) -> tuple[int, Path | None, tuple[str, int] | None] | None:
    """The last edit of ``project`` as `note_edit` noted it (its parts, its copy and its
    window), or None: none was noted, or the file is no longer as it saved it
    (``stamp``)."""
    if stamp is None:
        return None
    try:
        found = json.loads(_edit_note(cache, project).read_text(encoding="utf-8"))
        parts, copy, window = found["parts"], found["copy"], found["window"]
        if found["project"] != str(project) or found["saved"] != list(stamp):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if isinstance(parts, bool) or not isinstance(parts, int) or parts < 2:
        return None
    if not (copy is None or isinstance(copy, str)):
        return None
    kept = Path(copy) if copy else None
    if kept is not None and (kept.parent != cache / "before"
                             or not kept.name.startswith("project-")):
        kept = None  # only ever one of the cache's own copies
    if window is not None and not (
        isinstance(window, list) and len(window) == 2 and isinstance(window[0], str)
        and isinstance(window[1], int) and not isinstance(window[1], bool)
    ):
        return None
    return parts, kept, (window[0], window[1]) if window is not None else None


def sweep(cache: Path, remove_export: Callable[[Path], None]) -> None:
    """Remove what a run that crashed mid-call left in ``cache``: the exports and session
    folders of a process that has ended (or, without that record, ones old enough that no
    call can still own them), with their host, and the copies kept for `undo` the same
    way. ``remove_export`` removes what an export left in the person's folder, given the
    hidden file it rendered to."""
    now = time.time()
    try:
        notes = list((cache / "exports").glob("export-*.json"))
    except OSError:
        notes = []
    for note in notes:
        try:
            found = json.loads(note.read_text(encoding="utf-8"))
            owner, scratch = str(found.get("owner") or ""), Path(str(found["scratch"]))
        except (OSError, ValueError, KeyError, AttributeError):
            continue
        alive = program.owner_alive(owner)
        if alive:
            continue  # that export is still being made
        if alive is None:
            # No owner could be read where it was written (no /proc): it may still be
            # rendering, so it is kept until no export could still own it.
            try:
                if now - note.stat().st_mtime < STALE_SECONDS:
                    continue
            except OSError:
                continue
        remove_export(scratch)
        with contextlib.suppress(OSError):
            note.unlink()
    for folder in ("sessions", "shots"):
        try:
            entries = list((cache / folder).iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                if not entry.is_dir():
                    continue
                owner = (entry / OWNER).read_text(encoding="utf-8").strip() \
                    if (entry / OWNER).is_file() else ""
                alive = program.owner_alive(owner)
                if alive:
                    continue  # its caller is still running
                if alive is None and now - entry.stat().st_mtime < STALE_SECONDS:
                    continue
            except (OSError, ValueError):
                continue
            for record in entry.glob("*.json"):
                _end_host(record)
            shutil.rmtree(entry, ignore_errors=True)
    # A copy kept for `undo` may be needed for as long as its conversation runs, so it
    # goes only once its process has ended (by age where that cannot be told).
    try:
        folder = cache / "before"
        copies = {p.with_suffix(".osp") for pattern in ("project-*.osp", "project-*.owner")
                  for p in folder.glob(pattern)}
    except OSError:
        copies = set()
    for copy in copies:
        try:
            note = copy.with_suffix(".owner")
            owner = note.read_text(encoding="utf-8").strip() if note.is_file() else ""
            alive = program.owner_alive(owner)
            if alive:
                continue
            if alive is None:
                stamps = [p.stat().st_mtime for p in (copy, note) if p.exists()]
                if stamps and now - max(stamps) < STALE_SECONDS:
                    continue
        except (OSError, ValueError):
            continue
        drop_copy(copy)
    # A note of an edit holds only while its project is as that edit saved it.
    try:
        notes = list((cache / "edits").glob("*.json"))
    except OSError:
        notes = []
    for note in notes:
        try:
            if note.name.startswith(".note-"):
                if now - note.stat().st_mtime < STALE_SECONDS:
                    continue
            else:
                found = json.loads(note.read_text(encoding="utf-8"))
                status = os.stat(str(found["project"]))
                if found["saved"] == [status.st_mtime_ns, status.st_size]:
                    continue
        except (OSError, ValueError, KeyError, TypeError):
            pass
        with contextlib.suppress(OSError):
            note.unlink()


def _end_host(record: Path) -> None:
    """Stop the session host a leftover record names, when it is still that host: an
    OpenShot session host whose own session folder is the record's, leading a process
    group of its own. A pid reused by anything else since is left alone. It goes by pid,
    not `program.end`: the process that started the host, and its handle, are gone."""
    if os.name != "posix":
        return
    try:
        pid = json.loads(record.read_text(encoding="utf-8")).get("pid")
        if not isinstance(pid, int) or pid <= 1:
            return
        command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        environ = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        group = os.getpgid(pid)
    except (OSError, ValueError, AttributeError):
        return
    folder = f"OPENSHOT_SESSION_DIR={record.parent}".encode()
    if (
        b"--cli" in command and b"serve" in command and folder in environ
        and group == pid and group != os.getpgid(0)
    ):
        with contextlib.suppress(OSError):
            os.killpg(group, 15)
