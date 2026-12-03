"""Running LMMS: rendering a project to audio, and opening it for the person.

`lmms render PROJECT -f FORMAT -o FILE` renders without a window (LMMS 1.2.2
src/core/main.cpp builds a `QCoreApplication` for it), so it needs no display. Opening is
the program itself with the project as its argument, left running in a session of its own.

LMMS is the person's install: Cogito neither ships nor downloads it. It is looked for
where each kind of install puts it (`find`), and where it is missing the tool is not
registered.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from cogito.tools import programs
from cogito.tools.programs import Ran, Runner, run

__all__ = [
    "FLATPAK_ID", "FORMATS", "MISSING", "RENDER_SECONDS", "Ran", "Runner", "find", "libs",
    "open_command", "render_command", "run", "shares",
]

#: What `lmms render -f` takes in LMMS 1.2.2, tried on 2026-11-18. It refuses flac
#: ("Invalid output format flac").
FORMATS = ("wav", "ogg", "mp3")
#: A render is slower than the song for nothing this tool writes; ten minutes is a song
#: of well over that at any tempo, and a stuck render must end.
RENDER_SECONDS = 600.0
#: LMMS's Flatpak (its manifest on Flathub; read 2026-12-01).
FLATPAK_ID = "io.lmms.LMMS"

MISSING = (
    "LMMS is not installed, so the project cannot be rendered or opened here. It was not "
    "installed for the person: tell them to install it (Arch: `sudo pacman -S lmms "
    "soundfont-fluid`; Debian/Ubuntu: `sudo apt install lmms fluid-soundfont-gm`; "
    "Fedora: `sudo dnf install lmms fluid-soundfont-gm`; or lmms.io), then call again."
)


def find(env: Mapping[str, str] | None = None, *, home: Path | None = None,
         system: str | None = None) -> str:
    """The LMMS program on this machine, or "": on PATH, then where each kind of install
    puts it (Windows' `Program Files\\LMMS`, macOS' `LMMS.app`, the Flatpak's exported
    launcher, an AppImage). Only the PATH and package layouts were tried against a real
    install (Arch's 1.2.2); the others follow LMMS's packaging files (cogito-lab
    research/2026-12-01-fl-studio, notes/detection.md)."""
    env = os.environ if env is None else env
    if found := programs.on_path("lmms", env=env):
        return found
    if programs.is_windows(system):
        for folder in programs.windows_folders(env):
            if (binary := folder / "LMMS" / "lmms.exe").is_file():
                return str(binary)
        return ""
    if programs.is_mac(system):
        for app in programs.mac_apps("LMMS*.app", home=home):
            if (binary := app / "Contents" / "MacOS" / "lmms").is_file():
                return str(binary)
        return ""
    launcher, _files = programs.flatpak(FLATPAK_ID, home=home)
    return launcher or programs.appimage("lmms", home=home)


def _roots(binary: str) -> list[Path]:
    """The folders an install keeps `share/lmms` and `lib/lmms` under, for the install
    ``binary`` belongs to and then the usual ones."""
    roots: list[Path] = []
    if binary:
        path = Path(binary)
        if path.name == FLATPAK_ID:
            # `ROOT/exports/bin/io.lmms.LMMS`: the app's files are under `ROOT/app`.
            app = path.parent.parent.parent / "app" / FLATPAK_ID
            roots.append(app / "current" / "active" / "files")
        roots.append(path.resolve().parent.parent)
    return [*roots, Path("/usr"), Path("/usr/local")]


def shares(binary: str = "") -> list[Path]:
    """The folders that hold LMMS's own presets and samples: `share/lmms` under each
    install root, and `data` beside the program on Windows."""
    found = [root / "share" / "lmms" for root in _roots(binary)]
    if binary:
        found.insert(1, Path(binary).resolve().parent / "data")
    return found


def libs(binary: str = "") -> list[Path]:
    """The folders LMMS's own plugin libraries are under (`lib/lmms`, `lib64/lmms`)."""
    return [root / name / "lmms" for root in _roots(binary) for name in ("lib", "lib64")]


def render_command(lmms: str, project: Path, output: Path, fmt: str) -> list[str]:
    return [lmms, "render", str(project), "-f", fmt, "-o", str(output)]


def open_command(lmms: str, project: Path) -> list[str]:
    return [lmms, str(project)]
