"""Finding and running Blender.

Blender is the person's install: Cogito neither ships nor downloads it, and the `blender`
tool is registered only where one is found (`find`).

A headless call is one process, `blender --background --factory-startup
--disable-autoexec --python-exit-code N --python DRIVER -- JOB`: no window; the person's
settings, startup file and add-ons are not loaded; drivers and text blocks inside a file
are not run. Arguments run in order, what follows `--` is the script's, and background
mode writes no preferences or recent files (Blender's manual and source, read 2026-12-01;
cogito-lab research/2026-12-01-blender/notes/blender-itself.md).

Opening is the program itself with the file, left running, with the person's settings.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from cogito import procs
from cogito.cancel import CancelToken
from cogito.guard import sandbox

#: Flathub's id for Blender. Its manifest gives the app the host's files
#: (`--filesystem=host`), so a job folder under the home directory is readable there;
#: a Flatpak's /tmp is its own.
FLATPAK_ID = "org.blender.Blender"
#: The person's own path to a Blender, for an install none of the places below covers.
OVERRIDE = "COGITO_BLENDER"
#: What Blender exits with when the driver itself raised (`--python-exit-code`): the
#: driver catches a script's errors and reports them, so this status is a fault of ours.
DRIVER_FAILED = 87
#: How long a call that changes or reads a scene may take, and the most the model may ask.
RUN_SECONDS = 180.0
MAX_SECONDS = 1800.0
#: How long the program is watched after it is opened: one that fails does so at once.
OPEN_WAIT = 3.0
#: The most of a process's output that is kept: a script may print a great deal, and the
#: loop clips what the model reads anyway.
_KEPT = 200_000

MISSING = (
    "Blender was not found on this machine any more, so nothing can be run or opened. It "
    "was not installed for the person: tell them to install it (Arch: `sudo pacman -S "
    "blender`; Debian/Ubuntu: `sudo apt install blender`; Fedora: `sudo dnf install "
    "blender`; Flatpak: `flatpak install flathub org.blender.Blender`; or blender.org)."
)


@dataclass(frozen=True, slots=True)
class Install:
    """A Blender found on this machine."""

    #: What starts it: the program, or `flatpak run org.blender.Blender`.
    argv: tuple[str, ...]
    #: Where it was found: "override", "path", "folder" or "flatpak".
    kind: str

    @property
    def sandboxed_by_itself(self) -> bool:
        """A Flatpak runs in its own sandbox, and bubblewrap cannot wrap it."""
        return self.kind == "flatpak"


@dataclass(frozen=True, slots=True)
class Ran:
    #: None while the program is still running (an opened window); -1 stopped by the
    #: person, -2 out of time, 127 could not be started.
    status: int | None
    output: str
    #: The process, for a window left open.
    pid: int = 0


#: Starts ``argv`` and waits up to ``timeout`` seconds; ``detach`` leaves it running.
Runner = Callable[..., Ran]


def find(env: Mapping[str, str] | None = None, *, system: str | None = None) -> Install | None:
    """The Blender this machine has, or None: the person's override, `blender` on PATH,
    the usual folders of each system, then the Flatpak. ``system`` is `sys.platform`."""
    environ = os.environ if env is None else env
    system = sys.platform if system is None else system
    override = environ.get(OVERRIDE, "").strip()
    if override and os.path.isfile(override):
        return Install((override,), "override")
    found = shutil.which("blender", path=environ.get("PATH"))
    if found:
        return Install((found,), "path")
    for candidate in _folders(environ, system):
        if _is(candidate, "file"):
            return Install((str(candidate),), "folder")
    if system.startswith("linux"):
        flatpak = shutil.which("flatpak", path=environ.get("PATH"))
        if flatpak and _flatpak_app(environ) is not None:
            return Install((flatpak, "run", FLATPAK_ID), "flatpak")
    return None


def _is(path: Path, kind: str) -> bool:
    """Whether ``path`` is a file (or a folder). A place that cannot be looked at (a
    library on a disk mounted for another user) is not one: finding Blender only ever
    answers "not found", never raises."""
    try:
        return path.is_file() if kind == "file" else path.is_dir()
    except (OSError, ValueError):
        return False


def _home(environ: Mapping[str, str]) -> Path:
    return Path(environ.get("HOME") or environ.get("USERPROFILE") or Path.home())


#: Steam's own list of its library folders, one `"path" "..."` line each.
_STEAM_PATH = re.compile(r'"path"\s+"((?:[^"\\]|\\.)*)"')


def _steam_libraries(roots: Sequence[Path]) -> list[Path]:
    """Every Steam library: each root itself, and the folders its `libraryfolders.vdf`
    names, since a library is often on another disk."""
    found: list[Path] = []
    for root in roots:
        found.append(root)
        try:
            listed = (root / "steamapps" / "libraryfolders.vdf").read_text("utf-8", "replace")
        except OSError:
            continue
        for match in _STEAM_PATH.finditer(listed):
            found.append(Path(match.group(1).replace("\\\\", "\\")))
    return list(dict.fromkeys(found))


def _folders(environ: Mapping[str, str], system: str) -> list[Path]:
    """Where an install that is not on PATH usually is. The official folders are from
    Blender's manual. Steam's is `steamapps/common/Blender` in a library (app 365670),
    seen on Linux on 2026-12-01; its Windows and macOS layouts are from memory, and a
    wrong guess only finds nothing."""
    home = _home(environ)
    if system == "win32":
        found: list[Path] = []
        for variable in ("ProgramFiles", "ProgramW6432"):
            root = environ.get(variable)
            if root:
                # `Blender Foundation\Blender 5.2\blender.exe`; the newest name first.
                found += sorted(
                    Path(root, "Blender Foundation").glob("Blender*/blender.exe"),
                    key=lambda path: _numbers(path.parent.name), reverse=True,
                )
        steam = environ.get("ProgramFiles(x86)")
        for library in _steam_libraries([Path(steam, "Steam")] if steam else []):
            found.append(library / "steamapps" / "common" / "Blender" / "blender.exe")
        return found
    if system == "darwin":
        inside = Path("Blender.app", "Contents", "MacOS", "Blender")
        steam = home / "Library" / "Application Support" / "Steam"
        return [
            Path("/Applications") / inside,
            home / "Applications" / inside,
            *(library / "steamapps" / "common" / "Blender" / inside
              for library in _steam_libraries([steam])),
        ]
    steam_roots = [home / ".steam" / "steam", home / ".local" / "share" / "Steam"]
    return [
        Path("/snap/bin/blender"),
        *(library / "steamapps" / "common" / "Blender" / "blender"
          for library in _steam_libraries(steam_roots)),
    ]


def _numbers(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", name))


def _flatpak_app(environ: Mapping[str, str]) -> Path | None:
    """The Flatpak's folder, in the system's or the person's installation."""
    data = environ.get("XDG_DATA_HOME") or str(_home(environ) / ".local" / "share")
    for root in (Path("/var/lib/flatpak"), Path(data) / "flatpak"):
        app = root / "app" / FLATPAK_ID
        if _is(app, "dir"):
            return app
    return None


#: Where snapd mounts each snap's revisions.
_SNAP = Path("/snap")


def stamp(install: Install, env: Mapping[str, str] | None = None) -> str:
    """Text that changes when the install does, so what was read from one Blender (its
    API) is not served for another: the program's path, size and time, or the Flatpak's
    deployed commit."""
    environ = os.environ if env is None else env
    if install.kind == "flatpak":
        app = _flatpak_app(environ)
        return f"flatpak:{os.path.realpath(app / 'current' / 'active') if app else ''}"
    program = install.argv[0]
    try:
        status = os.stat(program)
    except OSError:
        return f"{program}:missing"
    real = os.path.realpath(program)
    if os.path.basename(real) == "snap":
        # `/snap/bin/blender` leads to snapd's own program, which does not change when
        # the Blender snap does: its revision is where `/snap/blender/current` leads.
        current = _SNAP / Path(program).name / "current"
        return f"snap:{os.path.realpath(current)}"
    return f"{real}:{status.st_size}:{status.st_mtime_ns}"


# -- the files that run inside Blender ----------------------------------------------------

_INSIDE = Path(__file__).resolve().parent / "inblender"


def driver_folder(cache: Path) -> Path:
    """The folder holding `inblender`, the code that runs inside Blender, copied under
    ``cache`` and named by its content. Blender does not always see where Cogito is: a
    packaged Cogito can be mounted under /tmp, which a Flatpak and the sandbox both hide."""
    sources = sorted(_INSIDE.glob("*.py"))
    digest = hashlib.sha256()
    for source in sources:
        digest.update(source.name.encode())
        digest.update(source.read_bytes())
    folder = cache / f"driver-{digest.hexdigest()[:16]}"
    target = folder / "inblender"
    if (target / "driver.py").is_file() and not _intact(target, sources):
        # Something changed the copy (a script could, where the cache is inside a project
        # a call may write): it is moved away and made again, never run as it is.
        spoiled = cache / f".spoiled-{os.urandom(6).hex()}"
        with contextlib.suppress(OSError):
            os.replace(folder, spoiled)
        shutil.rmtree(spoiled, ignore_errors=True)
    if not (target / "driver.py").is_file():
        scratch = Path(tempfile.mkdtemp(prefix=".driver-", dir=_made(cache)))
        try:
            (scratch / "inblender").mkdir()
            for source in sources:
                shutil.copyfile(source, scratch / "inblender" / source.name)
            try:
                os.replace(scratch, folder)
            except OSError:
                # Another session put the same content there first.
                if not (target / "driver.py").is_file():
                    raise
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
    return folder


def _intact(target: Path, sources: Sequence[Path]) -> bool:
    """Whether the copy in ``target`` holds exactly ``sources``, byte for byte. Compiled
    files are removed first, so one planted beside a source is never loaded."""
    shutil.rmtree(target / "__pycache__", ignore_errors=True)
    try:
        names = {entry.name for entry in target.iterdir()}
        if names != {source.name for source in sources}:
            return False
        for source in sources:
            copy = target / source.name
            if copy.is_symlink() or copy.read_bytes() != source.read_bytes():
                return False
    except OSError:
        return False
    return True


def _made(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    return directory


# -- commands -----------------------------------------------------------------------------


def headless_command(install: Install, driver: Path, job: Path) -> list[str]:
    """One call: no window, factory settings, nothing inside a file run by itself."""
    return [
        *install.argv, "--background", "--factory-startup", "--disable-autoexec", "-noaudio",
        "--python-exit-code", str(DRIVER_FAILED), "--python", str(driver), "--", str(job),
    ]


def open_command(
    install: Install, blend: Path, bridge: Path | None = None, folder: Path | None = None
) -> list[str]:
    """The person's Blender with the file. ``bridge`` is run in it once the file is loaded
    (arguments run in order), with ``folder`` as its own argument after `--`: the place it
    takes jobs from; then the file's stamp now, `MTIME_NS:SIZE`, so a change made while
    Blender is still loading is loaded again at the bridge's first tick. Drivers and text
    blocks inside the file are not run by themselves, whatever the person's setting: a
    model's script wrote the file."""
    argv = [*install.argv, "--disable-autoexec", str(blend)]
    if bridge is not None and folder is not None:
        argv += ["--python", str(bridge), "--", str(folder)]
        try:
            status = os.stat(blend)
            argv.append(f"{status.st_mtime_ns}:{status.st_size}")
        except OSError:
            pass
    return argv


#: The device nodes a renderer needs, bound into the sandbox when they exist: the
#: sandbox's own /dev has none of them.
_GPU_NODES = ("/dev/dri", "/dev/nvidiactl", "/dev/nvidia-uvm", "/dev/nvidia-uvm-tools",
              "/dev/nvidia-modeset")


def confined(
    argv: Sequence[str],
    install: Install,
    *,
    writable: Sequence[Path],
    read_only: Sequence[Path] = (),
    visible: Sequence[Path] = (),
    usable: Callable[[], tuple[bool, str]] = sandbox.available,
) -> tuple[list[str], bool]:
    """``argv`` inside a sandbox that can write only ``writable`` and has no network, and
    whether there is one: Linux with a bubblewrap that starts, and a Blender that is not
    a Flatpak. Elsewhere ``argv`` comes back as it was, and `unconfined` says why, for the
    result to say so. ``visible`` are folders it must read that the sandbox's own /tmp
    would hide.

    The person's runtime folder (`/run/user/UID`) and the system bus are hidden, and the
    bus addresses unset: through the session bus a script could ask systemd to run a
    command outside the sandbox (`systemd-run --user`), and a socket is reachable through
    a read-only bind."""
    if unconfined(install, usable) is not None:
        return list(argv), False
    nodes = [*_GPU_NODES, *(str(path) for path in sorted(Path("/dev").glob("nvidia[0-9]*")))]
    prefix = sandbox.prefix(
        writable=writable, read_only=read_only, visible=visible, network=False,
        devices=[Path(node) for node in nodes if os.path.exists(node)],
        hidden=sandbox.desktop_sockets(), unset=sandbox.BUS_VARIABLES,
    )
    return [*prefix, *argv], True


def unconfined(
    install: Install,
    usable: Callable[[], tuple[bool, str]] = sandbox.available,
    *,
    system: str | None = None,
) -> str | None:
    """Why a call with this Blender runs without the sandbox, or None when it has one.
    Such a call can write outside the project and reach the network; the scan of the
    script (`scan.refusal`) is then the only check, and it stops honest mistakes only."""
    system = sys.platform if system is None else system
    if not system.startswith("linux"):
        return "there is no sandbox on this system"
    if install.sandboxed_by_itself:
        return "this Blender is a Flatpak, which bubblewrap cannot wrap"
    works, why = usable()
    if not works:
        return f"bubblewrap cannot start here: {why}"
    return None


#: What the result says, once a session, when a call ran without the sandbox.
UNCONFINED = (
    "This call ran without the sandbox ({why}): the script could write outside the "
    "project and reach the network."
)


# -- running ------------------------------------------------------------------------------


def run(
    argv: Sequence[str],
    *,
    timeout: float,
    cancel: CancelToken | None = None,
    detach: bool = False,
    env: Mapping[str, str] | None = None,
) -> Ran:
    """Run ``argv``. A call is waited for and stopped with its children on a timeout or
    «Detener»; an opened window is watched for a moment and left running."""
    with tempfile.TemporaryFile() as log:
        try:
            process = subprocess.Popen(
                list(argv), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True, env=dict(env) if env is not None else None,
            )
        except OSError as exc:
            return Ran(127, str(exc))
        waited = 0.0
        status: int | None = None
        while True:
            try:
                status = process.wait(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                waited += 0.1
            if detach and waited >= timeout:
                break
            stopped = cancel is not None and cancel.cancelled
            if stopped or (not detach and waited >= timeout):
                _stop(process)
                status = -1 if stopped else -2
                break
        size = log.seek(0, os.SEEK_END)
        log.seek(max(0, size - _KEPT))
        text = log.read().decode("utf-8", "replace")
    return Ran(status, text, process.pid if status is None else 0)


def _stop(process: subprocess.Popen[bytes]) -> None:
    """End the program and what it started. It leads a session of its own, so on POSIX
    its process group is all of it."""
    if os.name != "posix":
        procs.terminate_trees([process.pid], grace=2.0)
        return
    for signal_number in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, signal_number)
        except OSError:
            return
        try:
            process.wait(timeout=2.0)
            return
        except subprocess.TimeoutExpired:
            continue
