"""A Godot project's own files: finding it, what is in it, whether it must be imported
again, and its export presets."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

FILE = "project.godot"
PRESETS = "export_presets.cfg"
#: Folders that hold nothing of the game: Godot's cache, Cogito's record, git's.
_SKIPPED = {".godot", ".cogito", ".git", ".import", "node_modules"}
_MAX_FILES = 20_000
#: What `check` loads, scripts first: a scene that uses a broken script would take the
#: script's error as its own.
_CHECKED = (".gd", ".gdshader", ".tres", ".tscn")
_CLASS_NAME = re.compile(r"^\s*class_name\s+(\w+)|^\s*extends\s+\S+", re.MULTILINE)


class Unusable(Exception):
    """Why there is no project to work on, as the model is told it."""


def locate(start: Path, root: Path) -> Path:
    """The project `path` means: its folder, a file in it, or the only one under it."""
    folder = start if start.is_dir() else start.parent
    for candidate in (folder, *folder.parents):
        if (candidate / FILE).is_file():
            return candidate
        if candidate == root:
            break
    found = [path.parent for path in walk(folder) if path.name == FILE] if folder.is_dir() else []
    if len(found) == 1:
        return found[0]
    if found:
        named = ", ".join(str(path) for path in sorted(found)[:8])
        raise Unusable(f"There are {len(found)} Godot projects under {folder}: {named}. "
                       "Pass one of them as `path`.")
    raise Unusable(f"There is no Godot project (a {FILE}) in {folder}. Make one with action "
                   "new, or pass the project's folder as `path`.")


def walk(folder: Path) -> Iterator[Path]:
    """The project's files. A folder with a `.gdignore` is not one Godot looks at."""
    count = 0
    for here, folders, files in os.walk(folder):
        if ".gdignore" in files:
            folders[:] = []
            continue
        folders[:] = sorted(name for name in folders if name not in _SKIPPED)
        for name in sorted(files):
            count += 1
            if count > _MAX_FILES:
                return
            yield Path(here) / name


def res(project: Path, path: Path) -> str:
    return "res://" + path.relative_to(project).as_posix()


def checked(project: Path) -> list[str]:
    found = [path for path in walk(project) if path.suffix in _CHECKED]
    found.sort(key=lambda path: (_CHECKED.index(path.suffix), path.as_posix()))
    return [res(project, path) for path in found]


def signature(project: Path) -> str:
    """What an import depends on: the pictures, sounds and models as they are, and the
    classes the scripts name. A change inside a function needs no import, and importing
    takes seconds where a run takes a fraction of one."""
    digest = hashlib.sha256()
    for path in walk(project):
        try:
            if path.suffix == ".gd":
                said = ",".join(
                    match[0].strip() for match in _CLASS_NAME.finditer(
                        path.read_text("utf-8", "replace")))
                digest.update(f"{path}|{said}\n".encode())
            elif path.suffix not in {".tscn", ".cfg", ".godot", ".uid", ".import", ".md"}:
                status = path.stat()
                digest.update(f"{path}|{status.st_size}|{status.st_mtime_ns}\n".encode())
        except OSError:
            continue
    return digest.hexdigest()


def setting(project: Path, section: str, key: str) -> str:
    """One text setting of `project.godot`, or "": enough for the few this tool asks
    about. Godot itself writes and reads the rest."""
    try:
        text = (project / FILE).read_text("utf-8", "replace")
    except OSError:
        return ""
    inside = False
    for line in text.splitlines():
        if line.startswith("["):
            inside = line.strip() == f"[{section}]"
        elif inside and line.startswith(f"{key}="):
            value = line.partition("=")[2].strip()
            try:
                read = json.loads(value)
            except ValueError:
                return value
            return read if isinstance(read, str) else value
    return ""


# -- export presets -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Target:
    """A system a game is exported for. The names are Godot's own
    (`platform/*/export/export_plugin.cpp`, 4.7.1)."""

    platform: str
    suffix: str
    #: The template Godot looks for, `{kind}` being release or debug.
    template: str
    options: tuple[tuple[str, str], ...] = ()


TARGETS = {
    "linux": Target("Linux", ".x86_64", "linux_{kind}.x86_64",
                    (("binary_format/embed_pck", "true"),)),
    "windows": Target("Windows Desktop", ".exe", "windows_{kind}_x86_64.exe",
                      (("binary_format/embed_pck", "true"),)),
    "web": Target("Web", ".html", "web_nothreads_{kind}.zip",
                  (("variant/thread_support", "false"),)),
    "macos": Target("macOS", ".zip", "macos.zip",
                    (("application/bundle_identifier", '"{bundle}"'),)),
}


@dataclass(frozen=True, slots=True)
class Preset:
    name: str
    platform: str


def presets(project: Path) -> list[Preset]:
    try:
        text = (project / PRESETS).read_text("utf-8", "replace")
    except OSError:
        return []
    found: list[Preset] = []
    for block in re.split(r"^\[preset\.\d+\]\s*$", text, flags=re.MULTILINE)[1:]:
        head = block.split("\n[", 1)[0]
        name = re.search(r'^name="(.*)"', head, re.MULTILINE)
        platform = re.search(r'^platform="(.*)"', head, re.MULTILINE)
        if name and platform:
            found.append(Preset(name[1], platform[1]))
    return found


def add_preset(project: Path, target: Target, game: str) -> Preset:
    """Add a preset for ``target`` after the ones there are, which are left as they are.
    What it does not say takes Godot's defaults."""
    path = project / PRESETS
    text = path.read_text("utf-8") if path.is_file() else ""
    index = 1 + max((int(number) for number in re.findall(r"^\[preset\.(\d+)\]", text,
                                                          re.MULTILINE)), default=-1)
    word = re.sub(r"[^a-z0-9]", "", game.lower()) or "game"
    options = "\n".join(
        f"{key}={value.replace('{bundle}', f'com.example.{word}')}"
        for key, value in target.options)
    block = (
        f'[preset.{index}]\n\nname="{target.platform}"\nplatform="{target.platform}"\n'
        "runnable=true\ndedicated_server=false\ncustom_features=\"\"\n"
        'export_filter="all_resources"\ninclude_filter=""\nexclude_filter=""\n'
        f'export_path=""\n\n[preset.{index}.options]\n\n{options}\n'
    )
    path.write_text(f"{text.rstrip()}\n\n{block}".lstrip(), encoding="utf-8")
    return Preset(target.platform, target.platform)
