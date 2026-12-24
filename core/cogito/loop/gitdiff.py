"""What the project holds that is not committed, as the same per-file diffs a turn shows
(`loop.changes`): for `/diff`, and for whoever reviews the work before a commit."""

from __future__ import annotations

import subprocess
from pathlib import Path

from cogito import procs
from cogito.loop.changes import (
    MAX_DIFF_BYTES,
    PathChange,
    TurnChanges,
    build_turn_changes,
)

#: Files read at most: past it the list is a dump nobody reviews (a build folder nobody
#: ignored), and reading it would take seconds.
MAX_FILES = 300
_SECONDS = 20


def _git(root: Path, *arguments: str) -> bytes | None:
    try:
        ran = subprocess.run(
            ["git", "-C", str(root), *arguments],
            capture_output=True, timeout=_SECONDS, check=False, stdin=subprocess.DEVNULL,
            creationflags=procs.NEW_GROUP,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return ran.stdout if ran.returncode == 0 else None


def _text(raw: bytes | None) -> str | None:
    return raw.decode("utf-8", errors="replace") if raw is not None else None


def _on_disk(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        if path.stat().st_size > MAX_DIFF_BYTES:
            return "\0"  # read as binary by the diff: listed, never compared
        return _text(path.read_bytes())
    except OSError:
        return None


def working_changes(root: Path) -> TurnChanges | None:
    """The working tree against the last commit, new files included and ignored ones not.
    None where there is no git repository."""
    top = _git(root, "rev-parse", "--show-toplevel")
    if top is None:
        return None
    # Paths come relative to the top of the repository; only this project's are asked for.
    base = Path(top.decode("utf-8", "replace").strip())
    listed = _git(
        root, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all", "--", "."
    )
    has_commit = _git(root, "rev-parse", "--verify", "-q", "HEAD") is not None
    changes: dict[str, PathChange] = {}
    for record in (listed or b"").split(b"\0"):
        if len(record) < 4 or len(changes) >= MAX_FILES:
            continue
        name = record[3:].decode("utf-8", errors="surrogateescape")
        path = base / name
        try:
            shown = path.relative_to(Path(root).resolve()).as_posix()
        except ValueError:
            shown = name
        new = record[:2] == b"??" or not has_commit
        before = None if new else _text(_git(root, "show", f"HEAD:{name}"))
        after = _on_disk(path)
        if before is None and after is None:
            continue
        if before != after:
            changes[shown] = PathChange(before, after)
    return build_turn_changes(changes)
