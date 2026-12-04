"""The person's Aseprite: where it is, and running it.

Aseprite is the person's install. Its EULA forbids distributing copies (2b), so Cogito
neither ships nor downloads it: the tool is registered only where the program is found.
A Steam copy is not on PATH, so the Steam libraries are looked in too.

`aseprite -b` runs without a window and exits (tried on 1.3.18.6: a job takes 40-70 ms).
It reports most failures with exit status 0 (a missing input, an unknown option, a format
it cannot save), so a caller checks for what was to be written, not the status.
"""

from __future__ import annotations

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

#: One batch job: far above what any job this tool builds takes, and a stuck one must end.
BATCH_SECONDS = 120.0
#: A script the model wrote may loop.
SCRIPT_SECONDS = 60.0
#: How long the window is watched after it is started: one that fails does so at once.
OPEN_WAIT = 3.0
#: The most of the program's output a caller keeps.
_OUTPUT = 64 * 1024

MISSING = (
    "Aseprite is not installed here, so nothing was done. It was not installed for the "
    "person: tell them to install their copy (aseprite.org, Steam, itch.io; on Arch the "
    "AUR package `aseprite` builds it), then start a new conversation."
)

_LIBRARY = re.compile(r'"path"\s+"([^"]+)"')


@dataclass(frozen=True, slots=True)
class Ran:
    #: None while the program is still running (an opened window); -1 stopped by the
    #: person, -2 stopped at the timeout, 127 could not start.
    status: int | None
    output: str


#: Starts ``argv`` and waits up to ``timeout`` seconds; ``detach`` leaves it running.
Runner = Callable[..., Ran]


def _name() -> str:
    return "Aseprite.exe" if os.name == "nt" else "aseprite"


def steam_roots(home: Path, env: Mapping[str, str]) -> list[Path]:
    """Where a Steam client keeps its first library, by platform."""
    if sys.platform == "darwin":
        return [home / "Library/Application Support/Steam"]
    if os.name == "nt":
        roots = [Path(env.get(key, "")) / "Steam" for key in ("ProgramFiles(x86)", "ProgramFiles")
                 if env.get(key)]
        return roots or [Path(r"C:\Program Files (x86)\Steam")]
    return [
        home / ".local/share/Steam",
        home / ".steam/steam",
        home / ".steam/root",
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
    ]


def steam_libraries(home: Path, env: Mapping[str, str]) -> list[Path]:
    """Every Steam library folder: each root, and the ones its `libraryfolders.vdf` names
    (a library on another disk is listed only there)."""
    found: list[Path] = []
    for root in steam_roots(home, env):
        candidates = [root]
        try:
            text = (root / "steamapps" / "libraryfolders.vdf").read_text("utf-8", "replace")
        except OSError:
            text = ""
        candidates += [Path(match.replace("\\\\", "\\")) for match in _LIBRARY.findall(text)]
        for library in candidates:
            if library not in found:
                found.append(library)
    return found


def candidates(home: Path, env: Mapping[str, str]) -> list[Path]:
    """The places an install usually is, after PATH."""
    places: list[Path] = []
    for library in steam_libraries(home, env):
        folder = library / "steamapps" / "common" / "Aseprite"
        if sys.platform == "darwin":
            places.append(folder / "Aseprite.app/Contents/MacOS/aseprite")
        else:
            places.append(folder / _name())
    if sys.platform == "darwin":
        places += [
            Path("/Applications/Aseprite.app/Contents/MacOS/aseprite"),
            home / "Applications/Aseprite.app/Contents/MacOS/aseprite",
        ]
    elif os.name == "nt":
        places += [Path(env.get(key, "")) / "Aseprite" / "Aseprite.exe"
                   for key in ("ProgramFiles", "ProgramFiles(x86)") if env.get(key)]
    return places


def find(env: Mapping[str, str] | None = None, home: Path | None = None) -> str:
    """The Aseprite program: on PATH, in a Steam library or in the usual folder; or ""."""
    env = os.environ if env is None else env
    on_path = shutil.which(_name(), path=env.get("PATH")) or shutil.which(
        "aseprite", path=env.get("PATH")
    )
    if on_path:
        return on_path
    try:
        home = home or Path.home()
    except RuntimeError:
        return ""
    for place in candidates(home, env):
        try:
            if place.is_file() and os.access(place, os.X_OK):
                return str(place)
        except OSError:
            continue
    return ""


def data_dir(binary: str) -> Path | None:
    """The program's `data` folder (palettes, `gui.xml`, strings), as its own resource
    finder looks for it (src/app/resource_finder.cpp, read 2026-12-01)."""
    if not binary:
        return None
    try:
        folder = Path(binary).resolve().parent
    except OSError:
        return None
    for place in (
        folder / "data",
        folder.parent / "share" / "aseprite" / "data",
        folder.parent / "Resources" / "data",
    ):
        if (place / "gui.xml").is_file():
            return place
    return None


def from_steam(binary: str) -> bool:
    """Whether this is Steam's build, which shows the person as in the program to their
    friends each time it starts unless `--noinapp` is given."""
    try:
        folder = Path(binary).resolve().parent
    except OSError:
        return False
    return any((folder / name).exists() for name in (
        "steam_appid.txt", "libsteam_api.so", "steam_api64.dll", "libsteam_api.dylib",
    ))


def batch(binary: str, *arguments: str) -> list[str]:
    """The command for one windowless run."""
    quiet = ["--noinapp"] if from_steam(binary) else []
    return [binary, *quiet, "-b", *arguments]


def window(binary: str, path: Path) -> list[str]:
    return [binary, str(path)]


def run(
    argv: Sequence[str],
    *,
    timeout: float,
    cancel: CancelToken | None = None,
    detach: bool = False,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Ran:
    """Run ``argv``. A batch job is waited for and stopped with its children at the
    timeout or «Detener»; an opened window is watched for a moment and left running."""
    with tempfile.TemporaryFile() as log:
        try:
            process = subprocess.Popen(
                list(argv), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True, cwd=str(cwd) if cwd else None,
                env=dict(env) if env is not None else None,
            )
        except OSError as exc:
            return Ran(127, str(exc))
        waited = 0.0
        status: int | None = None
        step = 0.02
        while True:
            try:
                status = process.wait(timeout=step)
                break
            except subprocess.TimeoutExpired:
                waited += step
                step = min(step * 2, 0.2)
            if detach and waited >= timeout:
                break
            if (cancel is not None and cancel.cancelled) or (not detach and waited >= timeout):
                _stop(process)
                status = -1 if cancel is not None and cancel.cancelled else -2
                break
        log.seek(0, os.SEEK_END)
        size = log.tell()
        log.seek(max(0, size - _OUTPUT))
        text = log.read().decode("utf-8", "replace").strip()
    return Ran(status, text)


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
