"""Blender windows the tool opened, where the model works live.

`blender` action open starts the person's Blender with a bridge in it
(`inblender/live.py`). Each such window has a folder under Cogito's cache: the bridge
writes a heartbeat there (its process, the file it holds, when), and takes the jobs left
there. While a window holds a file and answers, the calls that change or read that file
go to it, so the person watches the model work and can undo it; otherwise they run in a
Blender with no window, as before. Which of the two is a fact the harness holds, read
from the heartbeat for every call: the model is not asked to choose.

The folder is under the cache and not the project, so a confined call's script, which can
write the project, cannot leave a job for the unconfined window. Where the cache is inside
the project (the home folder opened as one), a confined call binds it read-only.

Which process a window is: the one the tool started, as the core saw it (`started.json`,
written by `open`), since a Flatpak's bridge sees its own pids (it is 2 there, which is a
kernel thread here). A process that is not ours, or that started after the window's last
heartbeat (a pid used again after a reboot), is not the window.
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
    #: Whether its last heartbeat was written as it took a job: a window that is not
    #: answering and was busy is working on a job of the tool's, not on something of theirs.
    busy: bool = False


class NoAnswer(Exception):
    """The window did not answer a job in time. ``taken`` says whether it had picked the
    job up: then the job may still be running there, and may still save."""

    def __init__(self, action: str, *, taken: bool = False) -> None:
        super().__init__(action)
        self.taken = taken


class WindowGone(NoAnswer):
    """The window's process ended while a job waited for it: it closed or crashed."""


#: How long after a heartbeat a process may have started and still be the window: the
#: clock the kernel keeps a process's start by is coarse.
_START_SLACK = 2.0


def process_alive(pid: int, *, since: float | None = None) -> bool:
    """Whether the process is running and could be ours. One that ended and was not
    collected yet (a window the tool started and the person closed) is not; nor one we
    may not signal (another user's, or a pid the bridge read inside a Flatpak, where it is
    2: here a kernel thread). With ``since`` (a time on the wall clock that the window
    was seen alive), a process that started after it is not either: its pid was used again,
    after the window was killed or the machine restarted."""
    if os.name != "posix":
        from cogito import procs

        return procs.alive(pid)
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    except OSError:
        return True
    try:
        # The fields after the name, which may hold spaces and parentheses: the state
        # first, the start time 19 places on.
        fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    except OSError:
        return True
    if fields and fields[0] == "Z":
        return False
    if since is not None and (started := _started(fields)) is not None:
        return started <= since + _START_SLACK
    return True


def _started(fields: list[str]) -> float | None:
    """When the process with these `/proc/PID/stat` fields started, on the wall clock."""
    try:
        ticks = int(fields[19])
        booted = next(
            int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
            if line.startswith("btime ")
        )
        return booted + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError, StopIteration):
        return None


def _living(alive: Callable[[int], bool], pid: int, since: float | None) -> bool:
    if alive is process_alive:
        return process_alive(pid, since=since)
    return alive(pid)


def new_folder(root: Path) -> Path:
    """The folder a window about to be started will use."""
    folder = root / secrets.token_hex(6)
    folder.mkdir(parents=True)
    return folder


def _read(file: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _beat(folder: Path) -> dict[str, Any] | None:
    return _read(folder / "alive.json")


def mark_started(folder: Path, pid: int, file: Path) -> None:
    """Record the process `open` started for this folder, as the core sees it, and the
    file it was started on."""
    data = {"pid": pid, "file": str(file), "time": time.time()}
    scratch = folder / ".started.tmp"
    scratch.write_text(json.dumps(data), encoding="utf-8")
    os.replace(scratch, folder / "started.json")


def _started_record(folder: Path) -> tuple[int, float, str] | None:
    data = _read(folder / "started.json")
    if data is None:
        return None
    pid, when = data.get("pid"), data.get("time")
    if not isinstance(pid, int) or isinstance(pid, bool) or not isinstance(when, (int, float)):
        return None
    return pid, float(when), str(data.get("file") or "")


#: How long a window that was started is taken to be opening before its first heartbeat.
OPENING = 120.0


def windows(root: Path, alive: Callable[[int], bool]) -> list[Window]:
    """Every window still running. The folder of one that is gone is removed."""
    found: list[Window] = []
    try:
        folders = sorted(entry for entry in root.iterdir() if entry.is_dir())
    except OSError:
        return found
    for folder in folders:
        beat = _beat(folder)
        started = _started_record(folder)
        if beat is None:
            # Not started yet, or never did: a folder with no heartbeat for a while goes,
            # unless the Blender started for it is still loading.
            if started is not None and _opening(started, alive):
                continue
            with contextlib.suppress(OSError):
                if time.time() - folder.stat().st_mtime > OPENING:
                    shutil.rmtree(folder, ignore_errors=True)
            continue
        when = float(beat.get("time") or 0.0)
        # The process the core started, when it recorded one: the bridge's own pid is
        # its namespace's, which differs in a Flatpak.
        pid = started[0] if started is not None else beat.get("pid")
        if not isinstance(pid, int) or not _living(alive, pid, when):
            shutil.rmtree(folder, ignore_errors=True)
            continue
        found.append(Window(
            folder=folder, pid=pid, file=Path(str(beat.get("file") or "")),
            answering=time.time() - when <= FRESH, dirty=bool(beat.get("dirty")),
            busy=bool(beat.get("busy")),
        ))
    return found


def _opening(started: tuple[int, float, str], alive: Callable[[int], bool]) -> bool:
    pid, when, _file = started
    return time.time() - when <= OPENING and _living(alive, pid, when)


def opening(root: Path, path: Path, alive: Callable[[int], bool]) -> bool:
    """Whether a Blender the tool started on ``path`` is still loading: running, and no
    heartbeat yet."""
    try:
        wanted = os.path.realpath(path)
        folders = [entry for entry in root.iterdir() if entry.is_dir()]
    except OSError:
        return False
    for folder in folders:
        started = _started_record(folder)
        if (
            started is not None and started[2] and _beat(folder) is None
            and os.path.realpath(started[2]) == wanted and _opening(started, alive)
        ):
            return True
    return False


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
    file: Path | None = None,
    alive: Callable[[int], bool] | None = None,
) -> dict[str, Any]:
    """Leave a job for the window and wait for its answer. The job's own deadline is
    ``timeout`` from when it was posted: the bridge stops a script that passes it.
    «Detener» leaves a stop file the bridge looks for, and removes once it answered. A job
    names ``file``, so a window that holds another one by then refuses it. Raises
    `WindowGone` when the window's process ends, and `NoAnswer` when nothing came back."""
    number = secrets.token_hex(6)
    job: dict[str, Any] = {
        "id": number, "action": action, "options": dict(options or {}),
        "timeout": timeout, "stop": str(window.folder / f"stop-{number}"),
        "posted": time.time(),
    }
    if file is not None:
        job["file"] = str(file)
    if script is not None:
        source = window.folder / f"script-{number}.py"
        source.write_text(script, encoding="utf-8")
        job["script"] = str(source)
    scratch = window.folder / f".job-{number}.tmp"
    scratch.write_text(json.dumps(job), encoding="utf-8")
    posted = window.folder / f"job-{number}.json"
    os.replace(scratch, posted)
    answer = window.folder / f"result-{number}.json"
    deadline = time.monotonic() + timeout + GRACE
    stopped_at: float | None = None
    looked = time.monotonic()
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
            if alive is not None and now - looked >= 1.0:
                looked = now
                if not _living(alive, window.pid, None):
                    raise WindowGone(action, taken=not posted.exists())
            if now > deadline or (stopped_at is not None and now - stopped_at > GRACE):
                raise NoAnswer(action, taken=not posted.exists())
            time.sleep(_POLL)
    finally:
        # The stop file stays for the bridge, which removes it once it answered; it goes
        # here only for a job the window never took.
        leftovers = [answer, window.folder / f"script-{number}.py"]
        if posted.exists():
            leftovers += [posted, Path(job["stop"])]
        for leftover in leftovers:
            with contextlib.suppress(OSError):
                leftover.unlink()
