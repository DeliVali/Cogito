"""Blender windows the tool opened, where the model works live.

`blender` action open starts the person's Blender with a bridge in it
(`inblender/live.py`). Each such window has a folder under Cogito's cache: the bridge
writes a heartbeat there (its process, the file it holds, when), and takes the jobs left
there. While a window holds a file and answers, the calls that change or read that file
go to it, so the person watches the model work and can undo it; otherwise they run in a
Blender with no window, as before. Which of the two is a fact the harness holds, read
from the heartbeat for every call: the model is not asked to choose.

The folder is under the cache and not the project, so a confined call's script, which can
write the project, cannot leave a job for the unconfined window.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cogito.cancel import CancelToken

#: A heartbeat older than this means the window is not answering now: it is busy with
#: something of the person's, or frozen. The bridge writes one twice a second.
FRESH = 4.0
#: How long a window that was just started is waited for.
STARTING = 25.0
#: How much longer than its own deadline a job is waited for, and how long after a stop.
GRACE = 6.0
_POLL = 0.05


@dataclass(frozen=True, slots=True)
class Window:
    """One Blender window with the bridge in it."""

    folder: Path
    pid: int
    #: The file it holds now, which may not be the one it was opened with.
    file: Path
    #: Whether its heartbeat is recent: it is taking jobs.
    answering: bool
    #: Whether it holds changes that are not saved: the file is not what the person sees.
    dirty: bool = False


class NoAnswer(Exception):
    """The window did not answer a job in time."""


def process_alive(pid: int) -> bool:
    """Whether the process is running. One that ended and was not collected yet (a
    window the tool started and the person closed) is not."""
    if os.name != "posix":
        from cogito import procs

        return procs.alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    try:
        # The field after the name, which may hold spaces and parentheses, is the state.
        state = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]
    except (OSError, IndexError):
        return True
    return state != "Z"


def new_folder(root: Path) -> Path:
    """The folder a window about to be started will use."""
    folder = root / secrets.token_hex(6)
    folder.mkdir(parents=True)
    return folder


def _beat(folder: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((folder / "alive.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def windows(root: Path, alive: Callable[[int], bool]) -> list[Window]:
    """Every window still running. The folder of one that is gone is removed."""
    found: list[Window] = []
    try:
        folders = sorted(entry for entry in root.iterdir() if entry.is_dir())
    except OSError:
        return found
    for folder in folders:
        beat = _beat(folder)
        if beat is None:
            # Not started yet, or never did: a folder with no heartbeat for a while goes.
            with contextlib.suppress(OSError):
                if time.time() - folder.stat().st_mtime > 120:
                    shutil.rmtree(folder, ignore_errors=True)
            continue
        pid = beat.get("pid")
        if not isinstance(pid, int) or not alive(pid):
            shutil.rmtree(folder, ignore_errors=True)
            continue
        age = time.time() - float(beat.get("time") or 0.0)
        found.append(Window(
            folder=folder, pid=pid, file=Path(str(beat.get("file") or "")),
            answering=age <= FRESH, dirty=bool(beat.get("dirty")),
        ))
    return found


def holding(root: Path, path: Path, alive: Callable[[int], bool]) -> Window | None:
    """The window that holds ``path`` now, or None."""
    try:
        wanted = os.path.realpath(path)
    except OSError:
        return None
    for window in windows(root, alive):
        if str(window.file) and os.path.realpath(window.file) == wanted:
            return window
    return None


def wait_for(root: Path, folder: Path, alive: Callable[[int], bool],
             cancel: CancelToken | None = None, seconds: float = STARTING) -> Window | None:
    """The window that uses ``folder``, once its first heartbeat is there."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        for window in windows(root, alive):
            if window.folder == folder:
                return window
        if cancel is not None and cancel.cancelled:
            return None
        time.sleep(0.2)
    return None


def ask(
    window: Window,
    action: str,
    *,
    options: Mapping[str, Any] | None = None,
    script: str | None = None,
    timeout: float = 60.0,
    cancel: CancelToken | None = None,
) -> dict[str, Any]:
    """Leave a job for the window and wait for its answer. The job's own deadline is
    ``timeout``: the bridge stops a script that passes it. «Detener» leaves a stop file the
    bridge looks for. Raises `NoAnswer` when nothing came back."""
    number = secrets.token_hex(6)
    job: dict[str, Any] = {
        "id": number, "action": action, "options": dict(options or {}),
        "timeout": timeout, "stop": str(window.folder / f"stop-{number}"),
    }
    if script is not None:
        source = window.folder / f"script-{number}.py"
        source.write_text(script, encoding="utf-8")
        job["script"] = str(source)
    scratch = window.folder / f".job-{number}.tmp"
    scratch.write_text(json.dumps(job), encoding="utf-8")
    os.replace(scratch, window.folder / f"job-{number}.json")
    answer = window.folder / f"result-{number}.json"
    deadline = time.monotonic() + timeout + GRACE
    stopped_at: float | None = None
    try:
        while True:
            try:
                data = json.loads(answer.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict):
                return data
            now = time.monotonic()
            if cancel is not None and cancel.cancelled and stopped_at is None:
                stopped_at = now
                with contextlib.suppress(OSError):
                    Path(job["stop"]).touch()
            if now > deadline or (stopped_at is not None and now - stopped_at > GRACE):
                raise NoAnswer(action)
            time.sleep(_POLL)
    finally:
        for leftover in (answer, Path(job["stop"]), window.folder / f"script-{number}.py",
                         window.folder / f"job-{number}.json"):
            with contextlib.suppress(OSError):
                leftover.unlink()
