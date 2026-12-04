"""Finding OpenShot, and running its command line.

OpenShot 4.1 (2026-10-31) has a command line made for scripts and agents: the editor's own
executable followed by `--cli` (its guide, doc/agent_cli.rst at v4.1.1, read 2026-12-02).
A command prints JSON on stdout, or an error as JSON on stderr with exit status 1; a
command the parser refuses exits 2 with text. Editing happens in a session, a host process
that keeps one project open: `session serve` runs one in the foreground, `--session ID`
picks it, and `OPENSHOT_SESSION_DIR` is the folder its record (address and token) is kept
in.

OpenShot is the person's install: Cogito neither ships nor downloads it. It is looked for
where each kind of install puts it (`candidates`), and its version is asked once per
install (`--version`, which opens no window) and kept, since an OpenShot before 4.1 has no
command line and would open its editor instead. Where no 4.1 is found the tool is not
registered.

Tried against the 4.1.1 AppImage on Linux (2026-12-02). The Windows, macOS, Flatpak and
Snap places follow OpenShot's guide and packaging files and were not run.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from cogito import procs
from cogito.cancel import CancelToken
from cogito.config import paths
from cogito.tools import programs

__all__ = [
    "FLATPAK_ID", "MINIMUM", "MISSING", "Called", "Caller", "Install", "Spawner", "call",
    "candidates", "client_env", "end", "find", "headless_env", "identity", "owner_alive",
    "spawn", "version_of", "window_env",
]

#: OpenShot's Flatpak (xdg/org.openshot.OpenShot.desktop in its repository).
FLATPAK_ID = "org.openshot.OpenShot"
#: The first release with `--cli` (its release notes, 2026-10-31).
MINIMUM = (4, 1)
#: The most a command's output may weigh: OpenShot's own message limit (protocol.py).
_MAX_OUTPUT = 8 * 1024 * 1024
#: Asking the version starts Python and prints; a build that takes longer is not usable.
_VERSION_SECONDS = 30.0
#: How long a version that could not be asked twice in a row is not asked again, so an
#: install that never answers does not cost 30 s on every `find` (a choice).
_VERSION_RETRY_SECONDS = 300.0

MISSING = (
    "OpenShot 4.1 or newer is not installed, so video cannot be edited here. It was not "
    "installed for the person: tell them to get it from openshot.org/download (on Linux, "
    "the AppImage kept in ~/Applications and made executable), then call again."
)


@dataclass(frozen=True, slots=True)
class Install:
    """An OpenShot that has the command line."""

    #: The words that start it: one program, to which `--cli ...` or a project is added.
    argv: tuple[str, ...]
    version: str

    @property
    def program(self) -> str:
        return self.argv[0]


@dataclass(frozen=True, slots=True)
class Called:
    """One command, done."""

    #: The exit status; -1 stopped by the person, -2 timed out, 127 could not be started.
    status: int
    out: str
    err: str


#: Runs one command and keeps what it printed.
Caller = Callable[..., Called]
#: Starts a program that is left running, returning its process.
Spawner = Callable[..., "subprocess.Popen[bytes]"]


# -- where OpenShot can be -------------------------------------------------------------


def candidates(
    env: Mapping[str, str] | None = None, *, home: Path | None = None,
    system: str | None = None,
) -> list[str]:
    """Every OpenShot program found on this machine, the likeliest first, without running
    any: on PATH (a package, or a Snap's launcher), an AppImage, the Flatpak's exported
    launcher; on Windows the console program its guide names for the command line, on
    macOS the app bundle's."""
    env = os.environ if env is None else env
    found: list[str] = []
    if programs.is_windows(system):
        for folder in programs.windows_folders(env):
            binary = folder / "OpenShot Video Editor" / "openshot-qt-cmd.exe"
            if binary.is_file():
                found.append(str(binary))
        if on_path := programs.on_path("openshot-qt-cmd", env=env):
            found.append(on_path)
        return list(dict.fromkeys(found))
    if programs.is_mac(system):
        for app in programs.mac_apps("OpenShot*.app", home=home):
            binary = app / "Contents" / "MacOS" / "openshot-qt"
            if binary.is_file():
                found.append(str(binary))
        return found
    if on_path := programs.on_path("openshot-qt", env=env):
        found.append(on_path)
    if image := programs.appimage("openshot", home=home):
        found.append(image)
    launcher, _files = programs.flatpak(FLATPAK_ID, home=home)
    if launcher:
        found.append(launcher)
    return list(dict.fromkeys(found))


_VERSION = re.compile(r"\b(\d+)\.(\d+)(?:\.(\d+))?\b")


def _numbers(version: str) -> tuple[int, ...]:
    match = _VERSION.search(version)
    return tuple(int(part) for part in match.groups(default="0")) if match else ()


def _stamp(program: str) -> str:
    try:
        status = os.stat(program)
    except OSError:
        return ""
    return f"{status.st_mtime_ns}:{status.st_size}"


def _version_failure(called: Called) -> str:
    """Why `--version` gave no version, in a few words, kept beside the failure."""
    if called.status == -2:
        return f"timed out after {_VERSION_SECONDS:.0f} s"
    if called.status == 127:
        return f"could not be started: {called.err.strip()[:200]}"
    if called.status != 0:
        first = (called.err.strip() or called.out.strip()).splitlines()[:1]
        return f"exited {called.status}" + (f": {first[0][:200]}" if first else "")
    return "printed no version"


def version_of(
    program: str, *, caller: Caller | None = None, cache: Path | None = None
) -> str:
    """The version ``program`` reports for itself (`4.1.1`), or "" when it does not say.

    Asked once for each install and kept in ``cache`` under the program's path, time and
    size, so a conversation does not start OpenShot to learn what it already knows, and an
    update is asked again. Only an answer with a version is kept: a failure (a timeout, an
    error, no version printed) is asked again at once, and after a second one in a row it
    is kept for a few minutes with its cause."""
    stamp = _stamp(program)
    if not stamp:
        return ""
    cache = paths.cache_dir() / "video" / "versions.json" if cache is None else cache
    known: dict[str, dict] = {}
    try:
        loaded = json.loads(cache.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            known = {
                str(key): value for key, value in loaded.items() if isinstance(value, dict)
            }
    except (OSError, ValueError):
        pass
    kept = known.get(program) or {}
    if kept.get("stamp") != stamp:
        kept = {}
    version = kept.get("version")
    if isinstance(version, str) and version:
        return version
    failures = kept.get("failures")
    failures = failures if isinstance(failures, int) and failures > 0 else 0
    at = kept.get("at")
    if (
        failures >= 2 and isinstance(at, (int, float))
        and 0 <= time.time() - at < _VERSION_RETRY_SECONDS
    ):
        return ""
    # No display and Qt's windowless platform: a build too old to know `--version` could
    # not open its editor on the person's screen.
    called = (caller or call)(
        [program, "--version"], env=headless_env(None), timeout=_VERSION_SECONDS
    )
    match = _VERSION.search(called.out) if called.status == 0 else None
    version = match.group(0) if match else ""
    if version:
        known[program] = {"stamp": stamp, "version": version}
    else:
        known[program] = {
            "stamp": stamp, "version": "", "failures": failures + 1, "at": time.time(),
            "cause": _version_failure(called),
        }
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        scratch = cache.with_name(f".{cache.name}.{os.getpid()}.tmp")
        scratch.write_text(json.dumps(known), encoding="utf-8")
        os.replace(scratch, cache)
    except OSError:
        pass
    return version


def find(
    env: Mapping[str, str] | None = None, *, home: Path | None = None,
    system: str | None = None, caller: Caller | None = None, cache: Path | None = None,
) -> Install | None:
    """The first OpenShot here that has the command line (4.1 or newer), or None."""
    for program in candidates(env, home=home, system=system):
        version = version_of(program, caller=caller, cache=cache)
        if _numbers(version)[:2] >= MINIMUM:
            return Install((program,), version)
    return None


# -- the environment a command runs in ---------------------------------------------------


def _base_env(env: Mapping[str, str] | None) -> dict[str, str]:
    """The person's environment for a program of theirs: without Cogito's virtualenv, and
    without the Python settings a frozen program must not inherit."""
    base = paths.user_environment(env)
    for name in ("PYTHONHOME", "PYTHONPATH"):
        base.pop(name, None)
    # AppImageLauncher would take a command meant for the image and show its own dialog
    # (OpenShot's guide, "Linux AppImage").
    base["APPIMAGELAUNCHER_DISABLE"] = "1"
    return base


def headless_env(
    registry: Path | None, env: Mapping[str, str] | None = None, *, home: Path | None = None
) -> dict[str, str]:
    """For a session of the tool's own and the commands sent to it: no display at all, so
    nothing can appear on the person's screen, and a session folder of its own, so its
    record is not among the person's editors'.

    With ``home``, OpenShot's own folder (`~/.openshot_qt`: its settings, recent
    projects, logs, caches) is kept there instead of in the person's home, which their
    own OpenShot uses. Their fonts and configuration are still found where they are."""
    base = _base_env(env)
    for name in ("DISPLAY", "WAYLAND_DISPLAY"):
        base.pop(name, None)
    base["QT_QPA_PLATFORM"] = "offscreen"
    if registry is not None:
        base["OPENSHOT_SESSION_DIR"] = str(registry)
    if home is not None:
        real = Path(base.get("HOME") or Path.home())
        base.setdefault("XDG_DATA_HOME", str(real / ".local" / "share"))
        base.setdefault("XDG_CONFIG_HOME", str(real / ".config"))
        base.setdefault("XDG_CACHE_HOME", str(real / ".cache"))
        base["HOME"] = str(home)
    return base


def client_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """For a command sent to the person's own editor: their session folder, and no window
    of the command's own."""
    base = _base_env(env)
    base["QT_QPA_PLATFORM"] = "offscreen"
    return base


def window_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """For the editor the person looks at: their desktop as it is."""
    return _base_env(env)


# -- running -----------------------------------------------------------------------------


def identity(pid: int) -> str:
    """``pid`` and when it started, which together name one process: a pid alone may be
    given to another process once it has ended. "" where that cannot be read."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return ""
    # The name, in parentheses, may hold spaces: the fields after it are counted from
    # its closing one. The start time is the 22nd field.
    fields = stat[stat.rfind(")") + 2:].split()
    return f"{pid} {fields[19]}" if len(fields) > 19 else ""


def owner_alive(owner: str) -> bool | None:
    """Whether the process ``owner`` names (an `identity`) is still that process. None
    when it cannot be told: ``owner`` is empty (`identity` could not read one) or names
    no pid."""
    try:
        pid = int(owner.split()[0])
    except (ValueError, IndexError):
        return None
    if not pid:
        return None
    return identity(pid) == owner


def started_at(owner: str) -> float | None:
    """When the process ``owner`` names (an `identity`) started, as a wall-clock time.
    None where that cannot be read (``owner`` is empty, or there is no `/proc/stat`)."""
    try:
        ticks = int(owner.split()[1])
        boot = next(
            float(line.split()[1])
            for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines()
            if line.startswith("btime ")
        )
        return boot + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def _read(stream, limit: int = _MAX_OUTPUT) -> str:
    stream.seek(0)
    data = stream.read(limit + 1)
    return data[:limit].decode("utf-8", "replace")


def call(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    timeout: float,
    cancel: CancelToken | None = None,
    stdin: bytes | None = None,
    cwd: str | Path | None = None,
) -> Called:
    """Run one command to its end and keep its stdout and stderr apart: stdout is the
    answer, stderr the error. It is stopped, with what it started, on a timeout or
    «Detener»."""
    with (
        tempfile.TemporaryFile() as out,
        tempfile.TemporaryFile() as err,
        tempfile.TemporaryFile() as given,
    ):
        if stdin is not None:
            given.write(stdin)
            given.seek(0)
        try:
            process = subprocess.Popen(
                list(argv),
                stdin=given if stdin is not None else subprocess.DEVNULL,
                stdout=out, stderr=err, start_new_session=True, env=dict(env),
                cwd=str(cwd) if cwd is not None else None,
            )
        except (OSError, ValueError) as exc:
            # ValueError: an argument that holds a NUL, which no command line can carry.
            return Called(127, "", str(exc))
        waited = 0.0
        while True:
            try:
                status = process.wait(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                waited += 0.1
            stopped = cancel is not None and cancel.cancelled
            if stopped or waited >= timeout:
                end(process)
                status = -1 if stopped else -2
                break
        return Called(status, _read(out), _read(err))


def spawn(
    argv: Sequence[str], *, env: Mapping[str, str], log: Path,
    cwd: str | Path | None = None,
) -> subprocess.Popen[bytes]:
    """Start a program that stays running (a session's host), its output written to
    ``log``, in a process group of its own so `end` stops all of it."""
    with log.open("wb") as output:
        return subprocess.Popen(
            list(argv), stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            start_new_session=True, env=dict(env),
            cwd=str(cwd) if cwd is not None else None,
        )


def end(process: subprocess.Popen[bytes], grace: float = 3.0) -> None:
    """Stop ``process`` and what it started, and return once none of it is left. It leads
    a session of its own, so on POSIX its process group is all of it: an AppImage's
    runtime, its mount and the program, which goes on for a moment after the runtime it
    was started by has ended."""
    if os.name != "posix":
        if process.poll() is None:
            procs.terminate_trees([process.pid], grace=grace)
        return
    if process.poll() is None:
        for signal_number in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, signal_number)
            except OSError:
                break
            try:
                process.wait(timeout=grace)
                break
            except subprocess.TimeoutExpired:
                continue
    # The rest of its group: given a moment to end by itself, then ended.
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        try:
            os.killpg(process.pid, 0)
        except OSError:
            return
        time.sleep(0.05)
    with contextlib.suppress(OSError):
        os.killpg(process.pid, signal.SIGKILL)
