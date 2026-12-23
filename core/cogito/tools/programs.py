"""Programs the person installed: finding one, and running it.

A tool for someone else's program (LMMS, FL Studio, ffmpeg) is registered only where the
program is. Each tool's package says where its own program lives; this module holds the
ways of looking that they share: PATH, a Flatpak, an AppImage, the folders Windows and
macOS install into, and the Wine prefixes a Windows program lives in on Linux.

Nothing here runs a program to find it, and nothing is installed: a program that is
missing stays missing, and its tool is not shown.

Where each place comes from (read 2026-12-01, cogito-lab research/2026-12-01-fl-studio,
notes/detection.md): Flatpak's exported launchers (`exports/bin/APP_ID`), Wine's
`$WINEPREFIX` and `~/.wine`, winetricks' `~/.local/share/wineprefixes`, Bottles'
`bottles/NAME`, Lutris' game files (`prefix:`), PlayOnLinux' `wineprefix/NAME`,
CrossOver's bottles and Steam's `compatdata/ID/pfx`, and the text format of a prefix's
`system.reg` from Wine's own source.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import IO

from cogito import procs
from cogito.cancel import CancelToken

_TAIL = 800
#: How long a stopped program and what it started have to leave before SIGKILL.
_STOP_GRACE = 2.0
#: What of a log is read back: enough bytes for `_TAIL` characters of any width.
_READ = 4096
#: How far back a log that ends in blanks is read for what is before them (a choice).
_SCAN_CAP = 1 << 18
#: A program left running (an opened window) may write on for hours: its log is emptied
#: past this many bytes, every `_LOG_CHECK` seconds. Both are choices, not measurements.
_LOG_CAP = 1 << 20
_LOG_CHECK = 5.0


@dataclass(frozen=True, slots=True)
class Ran:
    #: None while the program is still running (an opened window); -1 stopped by the
    #: person; -2 timed out; 127 could not be started; 128 plus the signal when a signal
    #: from elsewhere ended it, as a shell says. A program can also exit 137 by itself:
    #: only `signal` tells the two apart.
    status: int | None
    output: str
    #: The person stopped it («Detener»), and it was closed.
    stopped: bool = False
    #: It ran past its timeout, and it was closed.
    timed_out: bool = False
    #: The signal a process outside this call ended it with, or 0.
    signal: int = 0


#: Starts ``argv`` and waits up to ``timeout`` seconds; ``detach`` leaves it running.
Runner = Callable[..., Ran]


def run(
    argv: Sequence[str],
    *,
    timeout: float,
    cancel: CancelToken | None = None,
    detach: bool = False,
    env: Mapping[str, str] | None = None,
    cwd: str | Path | None = None,
    inherit: bool = True,
    keep: int = _TAIL,
    quiet: bool = False,
) -> Ran:
    """Run ``argv``. A job is waited for and stopped with its children on a timeout or
    «Detener»; an opened window is watched for ``timeout`` seconds and left running.
    ``env`` is added to this process's environment, or is all of it without ``inherit``.
    ``keep`` is how many characters of its output are read back, from the end. ``quiet``
    opens no console for a command-line program on Windows."""
    log = tempfile.TemporaryFile()  # noqa: SIM115 -- a window left open keeps it
    handed_over = False
    try:
        try:
            process = subprocess.Popen(
                list(argv), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True, cwd=str(cwd) if cwd is not None else None,
                env={**(os.environ if inherit else {}), **env} if env else None,
                creationflags=procs.NEW_GROUP if quiet else 0,
            )
        except OSError as exc:
            return Ran(127, str(exc))
        waited = 0.0
        status: int | None = None
        stopped = timed_out = False
        killed = 0
        while True:
            try:
                status = process.wait(timeout=0.2)
                if status < 0:
                    killed, status = -status, 128 - status
                break
            except subprocess.TimeoutExpired:
                waited += 0.2
            if detach and waited >= timeout:
                break
            if (cancel is not None and cancel.cancelled) or (not detach and waited >= timeout):
                _stop(process)
                stopped = cancel is not None and cancel.cancelled
                timed_out = not stopped
                status = -1 if stopped else -2
                break
        text = _end_of(log, keep).decode("utf-8", "replace").strip()
        if status is None:
            # A window left open keeps writing to this log: keep it small.
            threading.Thread(target=_keep_small, args=(log, process), daemon=True).start()
            handed_over = True
    finally:
        if not handed_over:
            log.close()
    return Ran(status, text[-keep:], stopped, timed_out, killed)


def signal_name(number: int) -> str:
    """A signal's name, such as SIGTERM."""
    try:
        return signal.Signals(number).name
    except ValueError:
        return f"signal {number}"


def ended(status: int, signal_number: int = 0) -> str:
    """How a program ended, in words: the signal that ended it, else its exit status."""
    if signal_number:
        return f"ended by signal {signal_name(signal_number)}"
    return f"exit status {status}"


def _end_of(log: IO[bytes], keep: int = _TAIL) -> bytes:
    """The last bytes of the log that are not blank. Not read whole, and not through the
    file's offset, which a program still writing to it shares. A log that ends in a long
    run of blanks (a progress bar cleared with spaces) is read further back, up to
    `_SCAN_CAP`, so the message before it is not lost."""
    descriptor = log.fileno()
    size = os.fstat(descriptor).st_size
    # Enough bytes for ``keep`` characters of any width.
    needed = max(_READ, keep * 4)
    window = needed
    while True:
        start = max(0, size - window)
        if hasattr(os, "pread"):
            data = os.pread(descriptor, size - start, start)
        else:
            log.seek(start)
            data = log.read()
        if len(data.rstrip()) >= needed or start == 0 or window >= max(needed, _SCAN_CAP):
            return data
        window += _READ


def _keep_small(log: IO[bytes], process: subprocess.Popen[bytes]) -> None:
    """While the program runs, empty its log whenever it passes `_LOG_CAP`. It writes on
    from where it was, so the file is a hole before that and takes no space."""
    try:
        while True:
            try:
                process.wait(timeout=_LOG_CHECK)
                return
            except subprocess.TimeoutExpired:
                pass
            if os.fstat(log.fileno()).st_size > _LOG_CAP:
                os.ftruncate(log.fileno(), 0)
    except OSError:
        pass
    finally:
        log.close()


def _stop(process: subprocess.Popen[bytes]) -> None:
    """End the program and what it started. It leads a session of its own, so on POSIX
    its process group is all of it."""
    if os.name != "posix":
        procs.terminate_trees([process.pid], grace=2.0)
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except OSError:
        process.poll()
        return
    # The leader leaving is not the group leaving: a child may ignore SIGTERM.
    deadline = time.monotonic() + _STOP_GRACE
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=_STOP_GRACE)
    while _group_alive(process.pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    if process.poll() is None or _group_alive(process.pid):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            return
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=_STOP_GRACE)


def _group_alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except OSError:
        return False
    return True


# -- where a program can be ------------------------------------------------------------


def home_of(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("HOME") or env.get("USERPROFILE") or Path.home())


def on_path(*names: str, env: Mapping[str, str] | None = None) -> str:
    """The first of ``names`` found on PATH, or ""."""
    path = (os.environ if env is None else env).get("PATH")
    for name in names:
        if found := shutil.which(name, path=path):
            return found
    return ""


def flatpak(
    app_id: str, *, home: Path | None = None, system_root: Path = Path("/var/lib/flatpak")
) -> tuple[str, Path | None]:
    """The launcher Flatpak exports for ``app_id`` and the folder of the app's own files,
    or ("", None). The launcher is a script that runs the app in its sandbox."""
    home = home_of() if home is None else home
    for root in (home / ".local" / "share" / "flatpak", system_root):
        launcher = root / "exports" / "bin" / app_id
        if launcher.is_file():
            files = root / "app" / app_id / "current" / "active" / "files"
            return str(launcher), files if files.is_dir() else None
    return "", None


def appimage(stem: str, *, home: Path | None = None, folders: Sequence[Path] = ()) -> str:
    """An AppImage whose name starts with ``stem`` (any case) and may be run, in the
    folders people keep them in, or "". The newest name wins."""
    home = home_of() if home is None else home
    places = list(folders) or [
        home / "Applications", home / "AppImages", home / ".local" / "bin", Path("/opt"),
    ]
    found: list[Path] = []
    for folder in places:
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            name = entry.name.lower()
            if (
                name.startswith(stem.lower())
                and name.endswith(".appimage")
                and entry.is_file()
                and os.access(entry, os.X_OK)
            ):
                found.append(entry)
    return str(max(found, key=lambda path: version_numbers(path.name))) if found else ""


def windows_folders(env: Mapping[str, str] | None = None) -> list[Path]:
    """The folders programs are installed into on Windows, as its environment names
    them."""
    env = os.environ if env is None else env
    folders: list[Path] = []
    for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        if value := env.get(name):
            folders.append(Path(value))
    if local := env.get("LOCALAPPDATA"):
        folders.append(Path(local) / "Programs")
    return list(dict.fromkeys(folders))


def mac_apps(pattern: str, *, home: Path | None = None, root: Path = Path("/")) -> list[Path]:
    """App bundles matching ``pattern`` (`FL Studio*.app`), the newest name first."""
    home = home_of() if home is None else home
    found: list[Path] = []
    for folder in (root / "Applications", home / "Applications"):
        try:
            found += [path for path in folder.glob(pattern) if path.is_dir()]
        except OSError:
            continue
    return sorted(found, key=lambda path: version_numbers(path.name), reverse=True)


def version_numbers(text: str) -> tuple[int, ...]:
    """The numbers in a version or a folder's name, with a first number that is a year
    (`2026`) read as its release (`26`): `FL Studio 2026` sorts after `FL Studio 21` and
    before `FL Studio 26.1`."""
    numbers = [int(part) for part in re.findall(r"\d+", text)]
    if numbers and numbers[0] >= 2000:
        numbers[0] %= 100
    return tuple(numbers)


def newest(paths: Iterable[Path]) -> Path | None:
    """The path whose name holds the highest numbers, or None."""
    listed = list(paths)
    return max(listed, key=lambda path: version_numbers(path.name)) if listed else None


# -- Wine ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Prefix:
    """A Wine prefix: the folder that holds a Windows program's `drive_c` and registry."""

    path: Path
    #: What made it, which decides how a program in it is started: "wine" (plain Wine and
    #: winetricks), "bottles", "lutris", "playonlinux", "crossover", "proton".
    kind: str = "wine"
    #: The bottle's name for Bottles, whose own command starts a program in it.
    name: str = ""

    @property
    def drive_c(self) -> Path:
        return self.path / "drive_c"


#: `WINEPREFIX="/a path"` as Wine writes it, or unquoted with its spaces escaped.
_EXEC_PREFIX = re.compile(r'WINEPREFIX=(?:"([^"]+)"|((?:\\.|\S)+))')
_LUTRIS_PREFIX = re.compile(r"^\s*prefix:\s*['\"]?(.+?)['\"]?\s*$")


def wine_prefixes(
    env: Mapping[str, str] | None = None, home: Path | None = None
) -> list[Prefix]:
    """Every Wine prefix this module knows how to find, without running Wine: the one
    the environment names, Wine's default, winetricks', Bottles', Lutris', PlayOnLinux',
    CrossOver's, Steam's, and the ones Wine's own menu entries name."""
    env = os.environ if env is None else env
    home = home_of(env) if home is None else home
    data = Path(env.get("XDG_DATA_HOME") or home / ".local" / "share")
    config = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
    found: list[Prefix] = []

    def add(path: Path, kind: str = "wine", name: str = "") -> None:
        if (path / "drive_c").is_dir() and all(path != known.path for known in found):
            found.append(Prefix(path, kind, name))

    def each(folder: Path) -> list[Path]:
        try:
            return sorted(entry for entry in folder.iterdir() if entry.is_dir())
        except OSError:
            return []

    if named := env.get("WINEPREFIX"):
        add(Path(named))
    add(home / ".wine")
    for entry in each(data / "wineprefixes"):
        add(entry)
    for bottles in (
        data / "bottles" / "bottles",
        home / ".var" / "app" / "com.usebottles.bottles" / "data" / "bottles" / "bottles",
    ):
        for entry in each(bottles):
            add(entry, "bottles", entry.name)
    try:
        games = sorted((config / "lutris" / "games").glob("*.yml"))
    except OSError:
        games = []
    for game in games:
        for line in _lines(game, limit=400):
            if match := _LUTRIS_PREFIX.match(line):
                add(Path(match.group(1)).expanduser(), "lutris")
    for entry in each(home / "Games"):
        add(entry, "lutris")
    for entry in each(home / ".PlayOnLinux" / "wineprefix"):
        add(entry, "playonlinux")
    for bottles in (
        home / ".cxoffice",
        home / "Library" / "Application Support" / "CrossOver" / "Bottles",
    ):
        for entry in each(bottles):
            add(entry, "crossover", entry.name)
    for steam in (data / "Steam", home / ".steam" / "steam", home / ".steam" / "root"):
        for entry in each(steam / "steamapps" / "compatdata"):
            add(entry / "pfx", "proton")
    # A prefix kept anywhere else is named by the menu entry Wine wrote for the program.
    try:
        entries = sorted((data / "applications" / "wine").rglob("*.desktop"))
    except OSError:
        entries = []
    for entry in entries[:500]:
        for line in _lines(entry, limit=60):
            if line.startswith("Exec=") and (match := _EXEC_PREFIX.search(line)):
                named = match.group(1) or re.sub(r"\\(.)", r"\1", match.group(2))
                add(Path(named))
    return found


def _lines(path: Path, *, limit: int) -> list[str]:
    try:
        with path.open(encoding="utf-8", errors="replace") as file:
            return [line.rstrip("\n") for _, line in zip(range(limit), file, strict=False)]
    except OSError:
        return []


_REGISTRY_READS: dict[tuple[str, int, int, str], dict[str, dict[str, str]]] = {}
_REG_VALUE = re.compile(r'^"((?:[^"\\]|\\.)*)"="((?:[^"\\]|\\.)*)"\s*$')


def wine_registry(
    prefix: Path, key_prefix: str, *, hive: str = "system.reg"
) -> dict[str, dict[str, str]]:
    """The text values under every key of a prefix's registry file that starts with
    ``key_prefix`` (`Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\`), by key,
    read from the file as Wine writes it: `[Key\\\\Sub] 123`, then `"Name"="value"`."""
    wanted = key_prefix.lower()
    try:
        status = (prefix / hive).stat()
    except OSError:
        return {}
    # A prefix's registry is several megabytes and is asked about for each conversation.
    cached = (str(prefix / hive), status.st_mtime_ns, status.st_size, wanted)
    if cached in _REGISTRY_READS:
        return _REGISTRY_READS[cached]
    keys: dict[str, dict[str, str]] = {}
    current: dict[str, str] | None = None
    try:
        with (prefix / hive).open(encoding="utf-8", errors="replace") as file:
            for line in file:
                if line.startswith("["):
                    name = line[1 : line.rfind("]")].replace("\\\\", "\\")
                    current = keys.setdefault(name, {}) if name.lower().startswith(wanted) else None
                elif current is not None and (match := _REG_VALUE.match(line)):
                    current[match.group(1)] = _unescaped(match.group(2))
    except OSError:
        return {}
    if len(_REGISTRY_READS) > 256:
        _REGISTRY_READS.clear()
    _REGISTRY_READS[cached] = keys
    return keys


def _unescaped(text: str) -> str:
    return re.sub(r"\\(.)", lambda match: match.group(1), text)


def unix_path(prefix: Path, windows: str) -> Path | None:
    """Where a Windows path (`C:\\Program Files\\X`) is on this machine, through the
    prefix's drive links, or None when its drive is not one of them."""
    pure = PureWindowsPath(windows)
    drive = pure.drive.lower()
    if len(drive) != 2 or drive[1] != ":":
        return None
    root = prefix / "dosdevices" / drive
    if not root.exists():
        if drive != "c:":
            return None
        root = prefix / "drive_c"
    return root.joinpath(*pure.parts[1:])


def windows_path(prefix: Path, path: Path) -> str:
    """``path`` as a program in the prefix sees it (`Z:\\home\\me\\song.flp`), through the
    drive whose folder holds it most closely, or "" when no drive reaches it."""
    try:
        target = path.resolve()
    except OSError:
        return ""
    best: tuple[int, str, Path] | None = None
    try:
        drives = sorted((prefix / "dosdevices").iterdir())
    except OSError:
        drives = []
    for link in drives:
        letter = link.name.lower()
        if len(letter) != 2 or letter[1] != ":":
            continue
        try:
            folder = link.resolve()
        except OSError:
            continue
        if target == folder or folder in target.parents:
            depth = len(folder.parts)
            if best is None or depth > best[0]:
                best = (depth, letter.upper(), folder)
    if best is None:
        return ""
    _, letter, folder = best
    return str(PureWindowsPath(letter + "\\", *target.relative_to(folder).parts))


def wine_command(
    prefix: Prefix, env: Mapping[str, str] | None = None
) -> tuple[list[str], dict[str, str]]:
    """How a Windows program in ``prefix`` is started: the words that go before its path
    and the environment they need, or ([], {}) for a prefix only its own launcher should
    start (Lutris, Proton, PlayOnLinux, CrossOver keep their own Wine, and another one
    would rewrite the prefix)."""
    if prefix.kind == "wine":
        wine = on_path("wine", "wine64", env=env)
        return ([wine], {"WINEPREFIX": str(prefix.path)}) if wine else ([], {})
    if prefix.kind == "bottles" and prefix.name:
        if cli := on_path("bottles-cli", env=env):
            return [cli, "run", "-b", prefix.name, "-e"], {}
        if on_path("flatpak", env=env) and ".var/app/com.usebottles.bottles" in str(prefix.path):
            return [
                "flatpak", "run", "--command=bottles-cli", "com.usebottles.bottles",
                "run", "-b", prefix.name, "-e",
            ], {}
    return [], {}


def is_windows(system: str | None = None) -> bool:
    return (sys.platform if system is None else system) in {"win32", "cygwin"}


def is_mac(system: str | None = None) -> bool:
    return (sys.platform if system is None else system) == "darwin"
