"""Where FL Studio is installed on this machine.

FL Studio is a Windows and macOS program; on Linux it lives in a Wine prefix. It is the
person's install: Cogito ships and downloads none of it, and where it is missing the
tools are not registered.

Where it is looked for (cogito-lab research/2026-12-01-fl-studio, notes/detection.md, and
FL Studio 2026.2's own installer run in a Wine prefix on 2026-12-01):

- Windows: `Program Files\\Image-Line\\FL Studio*\\FL64.exe`, then the path the installer
  writes to `HKLM\\Software\\Image-Line\\Shared\\Paths` as `FL Studio`.
- macOS: `/Applications/FL Studio*.app`, whose files are under `Contents/Resources/FL`
  (the manual; not tried on a Mac).
- Linux: the same folder and the same registry value inside each Wine prefix
  (`programs.wine_prefixes`), read from the prefix's files without running Wine.

FL Studio keeps what the person makes under `Documents\\Image-Line\\FL Studio`. In a Wine
prefix `Documents` is a link to the person's own folder.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from cogito.tools import programs

_SHARED_PATHS = "Software\\Image-Line\\Shared\\Paths"
_SHARED_PATHS_32 = "Software\\Wow6432Node\\Image-Line\\Shared\\Paths"
_UNINSTALL = (
    "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\FL Studio",
    "Software\\Wow6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\FL Studio",
)

MISSING = (
    "FL Studio was not found on this machine, so the project cannot be opened or rendered "
    "here. It was not installed for the person: tell them to install it from "
    "image-line.com (on Linux, in a Wine prefix), then call again."
)


@dataclass(frozen=True, slots=True)
class Install:
    #: `FL64.exe`, or the app bundle on macOS.
    exe: Path
    #: The folder that holds `Data` and `Plugins`.
    root: Path
    #: As the installer names it (`26.2.0.5858`), else the folder's own (`2026`).
    version: str
    #: "windows", "mac" or "wine".
    system: str
    #: The Wine prefix it lives in, on Linux.
    prefix: programs.Prefix | None = None
    #: The `Documents` folder FL Studio keeps the person's files under.
    documents: Path | None = None

    @property
    def factory(self) -> Path:
        """FL Studio's own content: templates, samples, presets."""
        return self.root / "Data"

    @property
    def user_data(self) -> Path | None:
        return self.documents / "Image-Line" / "FL Studio" if self.documents else None

    @property
    def label(self) -> str:
        where = f" in the Wine prefix {self.prefix.path}" if self.prefix else ""
        return f"FL Studio {self.version}".rstrip() + where


#: Reads `HKLM\\KEY` on Windows: the values by name, or {} (injected in tests).
Registry = Callable[[str], Mapping[str, str]]


def find(
    env: Mapping[str, str] | None = None, *, home: Path | None = None,
    system: str | None = None, registry: Registry | None = None,
) -> Install | None:
    """The newest FL Studio on this machine, or None."""
    env = os.environ if env is None else env
    found: list[Install] = []
    if programs.is_windows(system):
        found = _windows(env, registry or _windows_registry)
    elif programs.is_mac(system):
        found = _mac(programs.home_of(env) if home is None else home)
    else:
        for prefix in programs.wine_prefixes(env, home):
            found += _wine(prefix, env)
    return max(found, key=lambda install: _numbers(install.version), default=None)


def _numbers(text: str) -> tuple[int, ...]:
    """The numbers of a version, with the year `2026` read as its release, `26`."""
    numbers = [int(part) for part in re.findall(r"\d+", text)]
    if numbers and numbers[0] >= 2000:
        numbers[0] %= 100
    return tuple(numbers)


def _folder_version(root: Path) -> str:
    """The version an install's folder names (`FL Studio 2026`), or "" for a folder the
    person named themselves."""
    name = root.name
    return name.removeprefix("FL Studio").strip() if name.startswith("FL Studio") else ""


def _windows(env: Mapping[str, str], registry: Registry) -> list[Install]:
    documents = Path(env.get("USERPROFILE") or Path.home()) / "Documents"
    roots: list[Path] = []
    for folder in programs.windows_folders(env):
        try:
            roots += sorted((folder / "Image-Line").glob("FL Studio*"))
        except OSError:
            continue
    for key in (_SHARED_PATHS, _SHARED_PATHS_32):
        if named := registry(key).get("FL Studio"):
            roots.append(Path(named).parent)
    found = []
    for root in dict.fromkeys(roots):
        exe = root / "FL64.exe"
        if exe.is_file():
            found.append(Install(exe, root, _folder_version(root), "windows", None, documents))
    return found


def _windows_registry(key: str) -> Mapping[str, str]:
    try:
        import winreg
    except ImportError:
        return {}
    values: dict[str, str] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as handle:
            index = 0
            while True:
                try:
                    name, value, _kind = winreg.EnumValue(handle, index)
                except OSError:
                    break
                if isinstance(value, str):
                    values[name] = value
                index += 1
    except OSError:
        return {}
    return values


def _mac(home: Path) -> list[Install]:
    found = []
    for app in programs.mac_apps("FL Studio*.app", home=home):
        root = app / "Contents" / "Resources" / "FL"
        if root.is_dir():
            version = _folder_version(app.with_suffix(""))
            found.append(Install(app, root, version, "mac", None, home / "Documents"))
    return found


def _wine(prefix: programs.Prefix, env: Mapping[str, str]) -> list[Install]:
    roots: list[Path] = []
    for folder in ("Program Files", "Program Files (x86)"):
        try:
            roots += sorted((prefix.drive_c / folder / "Image-Line").glob("FL Studio*"))
        except OSError:
            continue
    versions: dict[str, str] = {}
    marked = any(
        (prefix.drive_c / folder / "Image-Line").is_dir()
        for folder in ("Program Files", "Program Files (x86)")
    )
    if marked and not any((root / "FL64.exe").is_file() for root in roots):
        # Installed somewhere else: the installer wrote where. Its shared files are
        # under `Image-Line` either way, so a prefix without that folder is not read.
        for key in (_SHARED_PATHS, _SHARED_PATHS_32):
            named = programs.wine_registry(prefix.path, key).get(key, {}).get("FL Studio")
            where = programs.unix_path(prefix.path, named) if named else None
            if where is not None:
                roots.append(where.parent)
    found = []
    for root in dict.fromkeys(roots):
        exe = root / "FL64.exe"
        if not exe.is_file():
            continue
        if not versions:
            versions = _wine_versions(prefix.path)
        version = versions.get(root.name) or _folder_version(root)
        if not version and len(versions) == 1:
            # A folder of the person's own naming: the one install the prefix records.
            version = next(iter(versions.values()))
        found.append(Install(exe, root, version, "wine", prefix, _wine_documents(prefix, env)))
    return found


def _wine_versions(prefix: Path) -> dict[str, str]:
    """Each installed FL Studio's version, by its folder's name, from the prefix's
    uninstall entries."""
    versions: dict[str, str] = {}
    for key in _UNINSTALL:
        for name, values in programs.wine_registry(prefix, key).items():
            shown = values.get("DisplayName") or name.rsplit("\\", 1)[-1]
            if version := values.get("DisplayVersion"):
                versions[shown] = version
    return versions


def _wine_documents(prefix: programs.Prefix, env: Mapping[str, str]) -> Path | None:
    users = prefix.drive_c / "users"
    names = [name for name in (env.get("USER"), env.get("LOGNAME")) if name]
    try:
        names += sorted(
            entry.name for entry in users.iterdir()
            if entry.is_dir() and entry.name.lower() != "public"
        )
    except OSError:
        return None
    for name in dict.fromkeys(names):
        documents = users / name / "Documents"
        if documents.is_dir():
            try:
                return documents.resolve()
            except OSError:
                return documents
    return None
