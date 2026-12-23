"""The person's Godot: where it is, its version, and the commands that run it.

Godot is the person's install, never shipped or downloaded. It is one file with no
installer, so many people keep it where they unpacked it: besides PATH, Steam and the
package managers' folders, the folders people unpack into are looked in for its official
file names (`Godot_v4.7.1-stable_linux.x86_64`).

What each command does was read in the manual's command line page and in `main/main.cpp`
of 4.7.1, and tried on 4.7.1 (2026-12-23):

- `--headless` draws nothing and needs no display; `--fixed-fps 60` with it advances the
  game's clock a sixtieth of a second a frame however fast frames go, so three seconds of
  play take a fraction of one.
- `--script` runs the driver as the main loop with the project's autoloads in the tree.
- A picture needs a window: no display driver of Godot's draws without one.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from cogito.guard import sandbox
from cogito.tools import programs
from cogito.tools.programs import Ran, Runner

OVERRIDE = "COGITO_GODOT"
FLATPAK_ID = "org.godotengine.Godot"
#: The wall-clock seconds a call may take. A short game takes under one.
RUN_SECONDS = 90.0
#: The first import of a project with many pictures or models, and an export.
LONG_SECONDS = 600.0

MISSING = (
    "Godot is not installed here, so nothing was done. It was not installed for the "
    "person: tell them to get Godot 4 (godotengine.org, Steam, or their system's package "
    "manager), then start a new conversation."
)

#: The names of the official builds: `Godot_v4.7.1-stable_linux.x86_64`,
#: `Godot_v4.7.1-stable_win64.exe`, and the .NET ones with `_mono_`.
_OFFICIAL = re.compile(
    r"Godot_v4[\d.]*-[a-z]+\d*(_mono)?_(linux[._](x86_64|arm64)|win64\.exe|windows_arm64\.exe)",
    re.IGNORECASE,
)
_GPU_NODES = ("/dev/dri", "/dev/nvidiactl", "/dev/nvidia-uvm", "/dev/nvidia-uvm-tools",
              "/dev/nvidia-modeset")


@dataclass(frozen=True, slots=True)
class Install:
    #: What starts it: the program, or `flatpak run ...`.
    command: tuple[str, ...]
    #: "override", "path", "folder", "steam" or "flatpak".
    kind: str

    @property
    def sandboxed_by_itself(self) -> bool:
        return self.kind == "flatpak"


@dataclass(frozen=True, slots=True)
class Version:
    #: `4.7.1.stable`, or `4.7.1.stable.mono`: the name of its folder of export templates.
    folder: str
    major: int
    minor: int

    @property
    def feature(self) -> str:
        """What a project says it was made with (`config/features`)."""
        return f"{self.major}.{self.minor}"


# -- finding it ---------------------------------------------------------------------------


def find(env: Mapping[str, str] | None = None, *, system: str | None = None) -> Install | None:
    """The Godot this machine has, or None. Nothing is started to find it."""
    environ = os.environ if env is None else env
    system = sys.platform if system is None else system
    override = environ.get(OVERRIDE, "").strip()
    if override and os.path.isfile(override):
        return Install((override,), "override")
    if found := programs.on_path("godot", "godot4", "godot-4", "godot-mono", env=environ):
        return Install((found,), "path")
    for place, kind in _places(environ, system):
        if _is_file(place):
            return Install((str(_with_console(place)),), kind)
    if system.startswith("linux"):
        launcher, _files = programs.flatpak(FLATPAK_ID, home=programs.home_of(environ))
        if launcher:
            return Install((launcher,), "flatpak")
    return None


def _is_file(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except (OSError, ValueError):
        return False


def _with_console(path: Path) -> Path:
    """On Windows, the build's small console program when it is beside it: the main one is
    a windowed program, whose output does not always reach who started it."""
    if path.suffix.lower() != ".exe":
        return path
    console = path.with_name(f"{path.stem}_console.exe")
    return console if _is_file(console) else path


def _places(environ: Mapping[str, str], system: str) -> Iterator[tuple[Path, str]]:
    home = programs.home_of(environ)
    if system == "darwin":
        for app in programs.mac_apps("Godot*.app", home=home):
            yield app / "Contents" / "MacOS" / "Godot", "folder"
        yield (home / "Library/Application Support/Steam/steamapps/common/Godot Engine"
               / "Godot.app/Contents/MacOS/Godot"), "steam"
        return
    if system == "win32":
        folders = [
            home / "scoop" / "apps" / "godot" / "current",
            *(folder / "Godot" for folder in programs.windows_folders(environ)),
        ]
        for folder in folders:
            yield folder / "godot.exe", "folder"
        if local := environ.get("LOCALAPPDATA"):
            packages = Path(local) / "Microsoft" / "WinGet" / "Packages"
            folders += _listed(packages, "GodotEngine.GodotEngine*")
        folders += [home / "Downloads", home / "Desktop", home / "Godot"]
        yield from ((path, "folder") for path in _unpacked(folders))
        for root in programs.windows_folders(environ):
            steam = root / "Steam" / "steamapps" / "common" / "Godot Engine"
            for path in _listed(steam, "godot*.exe"):
                yield path, "steam"
        return
    folders = [
        home / "Applications", home / "bin", home / ".local" / "bin", home / "godot",
        home / "Godot", home / "Downloads", home / "Descargas", Path("/opt"),
        Path("/opt/godot"),
    ]
    yield from ((path, "folder") for path in _unpacked(folders))
    for steam in (home / ".local/share/Steam", home / ".steam/steam"):
        for path in _listed(steam / "steamapps/common/Godot Engine", "godot*"):
            yield path, "steam"


def _listed(folder: Path, pattern: str) -> list[Path]:
    try:
        return sorted(folder.glob(pattern))
    except OSError:
        return []


def _unpacked(folders: Sequence[Path]) -> list[Path]:
    """The official builds unpacked in ``folders`` or one folder below, newest first."""
    found: list[Path] = []
    for folder in folders:
        for path in [*_listed(folder, "Godot_v4*"), *_listed(folder, "Godot_v4*/Godot_v4*")]:
            if _OFFICIAL.fullmatch(path.name):
                found.append(path)
    return sorted(found, key=lambda path: programs.version_numbers(path.name.split("-")[0]),
                  reverse=True)


# -- its version --------------------------------------------------------------------------


def parse_version(text: str) -> Version | None:
    """What `--version` prints: `4.7.1.stable.official.a13da4feb`,
    `4.7.1.stable.mono.official...`, `4.7.1.stable.arch_linux`."""
    match = re.search(
        r"^(\d+)\.(\d+)((?:\.\d+)*)\.([a-z]+\d*)(\.mono)?(?:\.|$)", text.strip(), re.MULTILINE
    )
    if match is None:
        return None
    major, minor, patch, status, mono = match.groups()
    return Version(f"{major}.{minor}{patch}.{status}{mono or ''}", int(major), int(minor))


def version_of(install: Install, runner: Runner = programs.run) -> Version | None:
    ran = runner([*install.command, "--version"], timeout=30.0)
    return parse_version(ran.output) if isinstance(ran, Ran) else None


def data_dir(
    install: Install, env: Mapping[str, str] | None = None, *, system: str | None = None
) -> Path:
    """Where this Godot keeps its own data, the export templates among it."""
    environ = os.environ if env is None else env
    system = sys.platform if system is None else system
    home = programs.home_of(environ)
    if install.sandboxed_by_itself:
        return home / ".var" / "app" / FLATPAK_ID / "data" / "godot"
    if system == "darwin":
        return home / "Library" / "Application Support" / "Godot"
    if system == "win32":
        return Path(environ.get("APPDATA") or home / "AppData" / "Roaming") / "Godot"
    return Path(environ.get("XDG_DATA_HOME") or home / ".local" / "share") / "godot"


# -- confining it -------------------------------------------------------------------------


def unconfined(
    install: Install,
    usable: Callable[[], tuple[bool, str]] = sandbox.available,
    *,
    system: str | None = None,
) -> str | None:
    """Why a run with this Godot has no sandbox, or None when it has one."""
    system = sys.platform if system is None else system
    if not system.startswith("linux"):
        return "there is no sandbox on this system"
    if install.sandboxed_by_itself:
        return "this Godot is a Flatpak, which bubblewrap cannot wrap"
    works, why = usable()
    return None if works else f"bubblewrap cannot start here: {why}"


def has_display(env: Mapping[str, str] | None = None, *, system: str | None = None) -> bool:
    environ = os.environ if env is None else env
    system = sys.platform if system is None else system
    if not system.startswith("linux"):
        return True
    return bool(environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY"))


def display_paths(env: Mapping[str, str] | None = None) -> list[Path]:
    """What a confined program needs to open a window: the display's own sockets and the
    X11 key, and nothing else of the person's runtime folder."""
    environ = os.environ if env is None else env
    found = [Path("/tmp/.X11-unix")] if environ.get("DISPLAY") else []
    if key := environ.get("XAUTHORITY"):
        found.append(Path(key))
    elif environ.get("DISPLAY"):
        found.append(programs.home_of(environ) / ".Xauthority")
    runtime, wayland = environ.get("XDG_RUNTIME_DIR"), environ.get("WAYLAND_DISPLAY")
    if wayland and runtime:
        found.append(Path(runtime) / wayland)
    return [path for path in found if path.exists()]


def confined(
    argv: Sequence[str],
    *,
    writable: Sequence[Path],
    read_only: Sequence[Path] = (),
    visible: Sequence[Path] = (),
    window: bool = False,
) -> list[str]:
    """``argv`` in a sandbox that writes only ``writable`` and has no network. A game is a
    program the model wrote, and GDScript deletes files and starts programs
    (`DirAccess.remove_absolute`, `OS.execute`) out of sight of the guard's shell rules.
    With ``window`` it reaches the display, and still not the session bus."""
    nodes = [*_GPU_NODES, *(str(path) for path in sorted(Path("/dev").glob("nvidia[0-9]*")))]
    shown = [*visible, *(display_paths() if window else ())]
    return [
        *sandbox.prefix(
            writable=writable, read_only=read_only, visible=shown, network=False,
            devices=[Path(node) for node in nodes if window and os.path.exists(node)],
            hidden=sandbox.desktop_sockets(), unset=sandbox.BUS_VARIABLES,
        ),
        *argv,
    ]
