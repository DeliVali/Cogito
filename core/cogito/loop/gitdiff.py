"""What the project holds that is not committed, as the same per-file diffs a turn shows
(`loop.changes`): for `/diff`, and for whoever reviews the work before a commit."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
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
#: A commit runs the project's own hooks, which may lint or test.
_COMMIT_SECONDS = 300
#: What running or installing a project leaves behind, never part of a change, for a
#: project whose .gitignore does not say so yet. A file git already follows still counts.
_LEFTOVERS = tuple(
    f":(exclude,glob)**/{name}/**"
    for name in ("__pycache__", "node_modules", ".venv", ".pytest_cache", ".ruff_cache")
)


def _git(root: Path, *arguments: str, env: Mapping[str, str] | None = None) -> bytes | None:
    try:
        ran = subprocess.run(
            ["git", "-C", str(root), *arguments],
            capture_output=True, timeout=_SECONDS, check=False, stdin=subprocess.DEVNULL,
            creationflags=procs.NEW_GROUP,
            env={**os.environ, **env} if env else None,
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
        root, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all", "--", ".",
        *_LEFTOVERS,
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


class Snapshots:
    """The project as git trees, taken before the Implementer starts and when it ends, so
    the Verifier audits exactly what the turn changed, whoever wrote it (a tool, a command)
    and whatever was uncommitted before. The objects go to a folder of Cogito's own and the
    index is a copy: nothing in the person's repository changes, not even its object store."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)
        self._held = tempfile.TemporaryDirectory(prefix="cogito-tree-", ignore_cleanup_errors=True)
        self._top = _git(self._root, "rev-parse", "--show-toplevel")
        self._env: dict[str, str] = {}
        if self._top is None:
            return
        objects = _git(self._root, "rev-parse", "--git-path", "objects")
        index = _git(self._root, "rev-parse", "--git-path", "index")
        if objects is None or index is None:
            self._top = None
            return
        held = Path(self._held.name)
        (held / "objects").mkdir()
        known = self._root / objects.decode("utf-8", "surrogateescape").strip()
        mine = held / "index"
        with contextlib.suppress(OSError):  # a repository with nothing added has none
            shutil.copyfile(self._root / index.decode("utf-8", "surrogateescape").strip(), mine)
        self._env = {
            "GIT_INDEX_FILE": str(mine),
            "GIT_OBJECT_DIRECTORY": str(held / "objects"),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(known.resolve()),
        }

    def take(self) -> str | None:
        """The project's files now, as a tree's id; None without a repository or when git
        did not finish in time."""
        if self._top is None:
            return None
        if _git(self._root, "add", "-A", "--", ".", *_LEFTOVERS, env=self._env) is None:
            return None
        tree = _git(self._root, "write-tree", env=self._env)
        return tree.decode("ascii").strip() if tree else None

    def changed(self, before: str, after: str) -> tuple[tuple[str, ...], str]:
        """`names` and `diff`, asked side by side."""
        if before == after:
            return (), ""
        with ThreadPoolExecutor(1) as pool:
            names = pool.submit(self.names, before, after)
            diff = self.diff(before, after)
            return names.result(), diff

    def names(self, before: str, after: str) -> tuple[str, ...]:
        """The files that differ, relative to the project."""
        listed = _git(
            self._root, "diff", "--name-only", "--no-renames", "--relative", "-z", before, after,
            env=self._env,
        )
        return tuple(
            name.decode("utf-8", "surrogateescape") for name in (listed or b"").split(b"\0") if name
        )

    def diff(self, before: str, after: str) -> str:
        """The unified diff, as `git diff` prints it."""
        return _text(
            _git(
                self._root, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--relative",
                before, after, env=self._env,
            )
        ) or ""

    def close(self) -> None:
        self._held.cleanup()


def recent_subjects(root: Path, count: int = 5) -> tuple[str, ...]:
    """The last commits' first lines, for a message written the way this project writes."""
    listed = _text(_git(root, "log", f"-{count}", "--format=%s")) or ""
    return tuple(line for line in listed.splitlines() if line.strip())


def commit(root: Path, files: Sequence[str], message: str) -> tuple[bool, str]:
    """Commit these files and nothing else, as the person: their identity, their hooks.
    What was already added for another commit stays added. Returns whether it was made and
    git's own words."""
    try:
        for arguments in (
            ("add", "-A", "--", *files), ("commit", "-m", message, "--only", "--", *files),
        ):
            ran = subprocess.run(
                ["git", "-C", str(root), "--literal-pathspecs", *arguments],
                capture_output=True, timeout=_COMMIT_SECONDS, check=False,
                stdin=subprocess.DEVNULL, creationflags=procs.NEW_GROUP,
            )
            said = _text(ran.stdout + b"\n" + ran.stderr) or ""
            if ran.returncode != 0:
                return False, said.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    return True, (_text(_git(root, "log", "-1", "--format=%h %s")) or "").strip()
