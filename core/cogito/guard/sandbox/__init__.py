"""Runs a process that can write only the paths it was given.

Benchmark runs, and later the harness's own validation runs, execute inside bubblewrap:
the filesystem read-only, the paths they need bound writable, the paths they must not see
replaced by an empty tmpfs, and no network. Codex CLI and Claude Code use the same
primitive on Linux. Measured on this machine: about 1 ms per sandbox against 271 ms for a
Docker container (2026-09-23).

The interactive shell does not use it, because full control of the machine is the product.
The sandbox is for runs whose results are measured or whose side effects must be discarded.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

BINARY = "bwrap"

#: Every sandbox starts from these. `available` probes with them too, so its answer holds.
_BASE_MOUNTS = (
    "--ro-bind", "/", "/",
    "--dev", "/dev",
    "--proc", "/proc",
    "--tmpfs", "/tmp",
)


#: The variables that name a D-Bus bus. A sandbox that hides the sockets unsets them too.
BUS_VARIABLES = ("DBUS_SESSION_BUS_ADDRESS", "DBUS_SYSTEM_BUS_ADDRESS")


def desktop_sockets() -> list[Path]:
    """The folders holding the desktop's sockets, for ``hidden``: the person's runtime
    folder (session bus, systemd, Wayland, PipeWire, gpg-agent) and the system bus. A
    socket is reachable through a read-only bind, and through the session bus a process
    can ask systemd to run a command outside the sandbox. Abstract sockets are already
    cut off by the sandbox's own network namespace."""
    found: list[Path] = []
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    getuid = getattr(os, "getuid", None)
    candidates = [runtime] if runtime else []
    if getuid is not None:
        candidates.append(f"/run/user/{getuid()}")
    candidates.append("/run/dbus")
    for candidate in candidates:
        path = Path(candidate)
        if path.is_absolute() and path.is_dir() and path.resolve() not in found:
            found.append(path.resolve())
    return found


class SandboxUnavailable(RuntimeError):
    """bubblewrap is missing, or this kernel will not give it a user namespace."""


def available() -> tuple[bool, str]:
    """Whether a sandbox can be created here, and if not, why.

    Finding the binary is not enough: Ubuntu's AppArmor blocks unprivileged user
    namespaces by default, and bwrap then exists but fails. So this starts one with the
    same mounts `prefix` uses, since a kernel can allow a bare namespace and refuse /proc.
    """
    path = shutil.which(BINARY)
    if path is None:
        return False, "bwrap not on PATH"
    try:
        probe = subprocess.run(
            [path, *_BASE_MOUNTS, "--unshare-all", "--", "true"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if probe.returncode != 0:
        return False, (probe.stderr.strip() or f"exit {probe.returncode}")[:200]
    return True, path


def prefix(
    *,
    writable: Sequence[Path],
    hidden: Sequence[Path] = (),
    network: bool = False,
    read_only: Sequence[Path] = (),
    visible: Sequence[Path] = (),
    devices: Sequence[Path] = (),
    unset: Sequence[str] = (),
) -> list[str]:
    """The argv that runs whatever follows it inside the sandbox. Ends with ``--``.

    Hidden paths are mounted first and writable paths bound after, so a writable
    directory inside a hidden one is reachable and nothing else there is. ``read_only``
    paths are bound last, over whatever a writable bind exposed. The project's `.cogito/`
    stays readable inside a writable project, and nothing run here can delete, move or
    write it, however the command is spelled. Codex CLI's sandbox does the same for `.git`
    and `.codex` inside a writable root. Each path must exist when the sandbox starts.

    ``visible`` paths are bound read-only before the writable ones: a folder the
    sandbox's own /tmp would hide, shown without undoing a writable bind inside it.
    ``devices`` are device nodes the sandbox's own /dev lacks (a GPU's), bound as they
    are. ``unset`` are environment variables the command does not get (`BUS_VARIABLES`
    with ``hidden=desktop_sockets()``). A caller that passes neither gets the same argv
    as before.
    """
    path = shutil.which(BINARY)
    if path is None:
        raise SandboxUnavailable("bwrap not on PATH")
    argv = [path, *_BASE_MOUNTS]
    for directory in hidden:
        argv += ["--tmpfs", str(Path(directory).resolve())]
    for directory in visible:
        resolved = str(Path(directory).resolve())
        argv += ["--ro-bind", resolved, resolved]
    for directory in writable:
        resolved = str(Path(directory).resolve())
        argv += ["--bind", resolved, resolved]
    for directory in read_only:
        resolved = str(Path(directory).resolve())
        argv += ["--ro-bind", resolved, resolved]
    for node in devices:
        argv += ["--dev-bind", str(node), str(node)]
    for name in unset:
        argv += ["--unsetenv", name]
    argv.append("--unshare-all")
    if network:
        argv.append("--share-net")
    argv += ["--die-with-parent", "--"]
    return argv
