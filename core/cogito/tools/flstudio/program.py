"""Running FL Studio: opening a project for the person, and rendering one to audio.

FL Studio renders from its command line: `FL64.exe /R /E<format> PROJECT` writes
`PROJECT.<format>` beside the project and closes (its manual, "Command line export
options", read 2026-12-01). It is not headless: the program opens its window, shows the
render and closes. Tried on 2026-12-01 with FL Studio 2026.2 under Wine 11.21: a project
this tool wrote was rendered to wav in a few seconds and the program closed by itself; a
demo that names a plugin the install lacks waited on a dialog the person must answer.

`/R` overwrites an audio file already there in place, with no dialog, and has no switch for
another output name (tried on 2026-12-02), so the tool renders a copy of the project under
a name of its own and moves the audio over the real name when the render is done.

On Linux the program is started through Wine in the prefix it was found in, and the
project's path is given as the prefix sees it (`Z:\\home\\...`). Only plain Wine prefixes
were tried. A Bottles prefix goes through `bottles-cli`, by its documentation. Its `-a` is one
string a shell may read, so a path with `$`, a quote or a backtick in it is refused and the
person renames it. Lutris, Proton, PlayOnLinux and CrossOver keep a Wine of their own, and
starting the program with another one would rewrite their prefix, so there the person opens
the project.
The macOS form is the manual's and was not tried.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from cogito.tools import programs

from .install import Install

#: What `/E` takes among the formats the render dialog offers.
FORMATS = ("wav", "mp3", "ogg", "flac")
#: FL Studio renders faster than the song plays; ten minutes is a stuck dialog.
RENDER_SECONDS = 600.0
#: How long `open` waits on the program it started, to see whether it closes at once.
OPEN_WAIT = 3.0


@dataclass(frozen=True, slots=True)
class Command:
    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)


def open_command(
    install: Install, project: Path, env: Mapping[str, str] | None = None
) -> Command | str:
    """How FL Studio is started with ``project``, or why it cannot be started here."""
    return _command(install, project, [], env)


def render_command(
    install: Install, project: Path, fmt: str, env: Mapping[str, str] | None = None
) -> Command | str:
    return _command(install, project, ["/R", f"/E{fmt}"], env)


#: What a shell still reads between double quotes, and anything that is not text.
_SHELL_TEXT = set('"$`!')


def _shell_text(*paths: str) -> str:
    """The first character in ``paths`` that a shell would read inside double quotes, named
    for the person, or ""."""
    for path in paths:
        for char in path:
            if char in _SHELL_TEXT or not char.isprintable():
                return repr(char)
    return ""


def _command(
    install: Install, project: Path, switches: list[str], env: Mapping[str, str] | None
) -> Command | str:
    if install.system == "windows":
        return Command([str(install.exe), *switches, str(project)])
    if install.system == "mac":
        if not switches:
            return Command(["open", "-a", str(install.exe), str(project)])
        dashed = ["-" + switch.lstrip("/") for switch in switches]
        return Command(["open", "-W", str(install.exe), "--args", *dashed, f"-F{project}"])
    prefix = install.prefix
    if prefix is None:
        return "This FL Studio has no Wine prefix to run in."
    words, extra = programs.wine_command(prefix, env)
    if not words:
        if prefix.kind == "wine":
            return (
                "Wine is not on PATH, so FL Studio cannot be started here. The person "
                "opens the project themselves."
            )
        return (
            f"FL Studio is in a {prefix.kind} prefix, which only its own launcher should "
            "start. The person opens the project in FL Studio themselves."
        )
    seen = programs.windows_path(prefix.path, project)
    if not seen:
        return (
            f"{project} is not reachable from FL Studio's Wine prefix (no drive of it leads "
            "there). Move the project into the person's home folder."
        )
    if prefix.kind == "bottles":
        if bad := _shell_text(str(project), seen):
            return (
                "Bottles takes FL Studio's arguments as one string, and the project's path has "
                f"{bad} in it, which a shell reads. Give the project and its folders names "
                "without it (rename them), or the person opens the project in FL Studio "
                "themselves."
            )
        arguments = " ".join([*switches, f'"{seen}"'])
        return Command([*words, str(install.exe), "-a", arguments], extra)
    return Command([*words, str(install.exe), *switches, seen], extra)
