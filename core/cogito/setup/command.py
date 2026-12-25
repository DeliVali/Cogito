"""Windows: `cogito` in any new terminal, by the person's own PATH (HKCU, no administrator).

``python -m cogito.setup.command add|remove FOLDER``, run by the installer and the uninstaller
(desktop/packaging/windows/installer.nsh). The value is read and written unexpanded and whole:
an installer script that cuts a long PATH, or turns ``%USERPROFILE%`` into text, breaks every
other program on it. Linux gets the command from the package and macOS from a link.
"""

from __future__ import annotations

import sys


def _same(one: str, other: str) -> bool:
    return one.strip().strip('"').rstrip("\\/").lower() == other.strip().rstrip("\\/").lower()


def without(path: str, folder: str) -> str:
    return ";".join(part for part in path.split(";") if part.strip() and not _same(part, folder))


def changed(path: str, folder: str, *, add: bool) -> str:
    """`path` with `folder` at its end, once, or without it. Everything else as it was."""
    present = any(_same(part, folder) for part in path.split(";"))
    if add == present:
        return path
    if add:
        return f"{path.rstrip(';')};{folder}" if path.strip(";") else folder
    return without(path, folder)


def apply(folder: str, *, add: bool) -> None:
    import ctypes
    import winreg

    access = winreg.KEY_READ | winreg.KEY_WRITE
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", 0, access) as key:
        try:
            path, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            path, kind = "", winreg.REG_EXPAND_SZ
        if not isinstance(path, str) or kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
            return
        wanted = changed(path, folder, add=add)
        if wanted == path:
            return
        winreg.SetValueEx(key, "Path", 0, kind, wanted)
    # Explorer reads it again, so a terminal opened from now on has it.
    broadcast, setting_changed, abort_if_hung = 0xFFFF, 0x001A, 0x0002
    ctypes.windll.user32.SendMessageTimeoutW(
        broadcast, setting_changed, 0, "Environment", abort_if_hung, 2000, None
    )


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in ("add", "remove") or sys.platform != "win32":
        print("usage: python -m cogito.setup.command add|remove FOLDER (Windows)", file=sys.stderr)
        return 2
    apply(sys.argv[2], add=sys.argv[1] == "add")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
