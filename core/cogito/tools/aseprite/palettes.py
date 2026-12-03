"""The palettes the person's Aseprite has, by name.

Aseprite ships its palettes as extensions: a folder with a `package.json` whose
`contributes.palettes` names each `.gpl` file (64 of them in 1.3.18.6: DB16, DB32, PICO-8,
ARNE16, NES, Game Boy...). The person's own extensions are in their config folder. Reading
them from the install keeps the list true to what the program offers; nothing is copied
into Cogito.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import grid
from .grid import SYMBOLS, GridError, hex_text, parse_hex

#: A new sprite's palette when the call gives none: the program's own default.
DEFAULT = "db32"
#: Aseprite's limit, and the format's.
MAX_COLOURS = 256

_GPL_ROW = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\d+)(?:\s+(\d+))?(?:\s+(.*))?$")


class PaletteError(ValueError):
    """A palette the model named that cannot be used, with what to send."""


@dataclass(frozen=True, slots=True)
class Preset:
    name: str
    path: Path


def key(name: str) -> str:
    """A palette's name as it is matched: `PICO-8`, `pico8` and `Pico 8` are one."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def user_folder(env: Mapping[str, str] | None = None) -> Path | None:
    """The person's Aseprite config folder (src/app/resource_finder.cpp: the
    `ASEPRITE_USER_FOLDER` variable first, then the platform's)."""
    env = os.environ if env is None else env
    if env.get("ASEPRITE_USER_FOLDER"):
        return Path(env["ASEPRITE_USER_FOLDER"])
    try:
        home = Path.home()
    except RuntimeError:
        return None
    if os.name == "nt":
        return Path(env["APPDATA"]) / "Aseprite" if env.get("APPDATA") else None
    if sys.platform == "darwin":
        return home / "Library/Application Support/Aseprite"
    return Path(env.get("XDG_CONFIG_HOME") or home / ".config") / "aseprite"


def presets(folders: Sequence[Path | None]) -> dict[str, Preset]:
    """Every palette the extensions under ``folders`` contribute, by matching key. A
    folder is an `extensions` directory; the first to name a palette keeps it."""
    found: dict[str, Preset] = {}
    for folder in folders:
        if folder is None:
            continue
        try:
            packages = sorted(folder.glob("*/package.json"))
        except OSError:
            continue
        for package in packages:
            try:
                declared = json.loads(package.read_text("utf-8"))
                listed = declared["contributes"]["palettes"]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            for item in listed if isinstance(listed, list) else []:
                if not isinstance(item, dict):
                    continue
                name, relative = item.get("id"), item.get("path")
                if not isinstance(name, str) or not isinstance(relative, str):
                    continue
                path = (package.parent / relative).resolve()
                if path.suffix.lower() == ".gpl" and path.is_file():
                    found.setdefault(key(name), Preset(name, path))
    return found


def folders_of(data: Path | None, user: Path | None) -> list[Path | None]:
    return [data / "extensions" if data else None, user / "extensions" if user else None]


def load_gpl(path: Path) -> list[list[int]]:
    """A GIMP palette's colours. Aseprite's extension adds an alpha column and a
    `Channels: RGBA` header (docs/gpl-palette-extension.md)."""
    try:
        text = path.read_text("utf-8", "replace")
    except OSError as exc:
        raise PaletteError(f"The palette file {path} could not be read: {exc}") from None
    colours: list[list[int]] = []
    alpha = "channels: rgba" in text.lower()
    for line in text.splitlines()[1:]:
        match = _GPL_ROW.match(line)
        if match is None:
            continue
        red, green, blue = (min(int(match.group(i)), 255) for i in (1, 2, 3))
        opacity = min(int(match.group(4)), 255) if alpha and match.group(4) else 255
        colours.append([red, green, blue, opacity])
    if not colours:
        raise PaletteError(f"The palette file {path} holds no colours.")
    return colours[:MAX_COLOURS]


def from_argument(value: object, known: Mapping[str, Preset]) -> tuple[list[list[int]], str]:
    """A call's `palette` as colours and what to call it: a preset's name, or a list of
    `#rrggbb`. A file is the caller's to resolve (`looks_like_file`)."""
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("#") or "," in text:
            value = [part for part in re.split(r"[\s,]+", text) if part]
        else:
            preset = known.get(key(text))
            if preset is None:
                raise PaletteError(
                    f"There is no palette `{text}`. {listing(known, text)} Or give `palette` "
                    'as a list of colours, e.g. ["#000000", "#ffffff", "#ff004d"].'
                )
            return load_gpl(preset.path), preset.name
    if isinstance(value, (list, tuple)) and value:
        if len(value) > MAX_COLOURS:
            raise PaletteError(
                f"A palette has at most {MAX_COLOURS} colours; this has {len(value)}."
            )
        colours: list[list[int]] = []
        for item in value:
            if isinstance(item, str):
                try:
                    colours.append(list(parse_hex(item)))
                except GridError as exc:
                    raise PaletteError(str(exc)) from None
            elif isinstance(item, (list, tuple)) and len(item) in (3, 4):
                # Held as a colour given alone is: each channel a number from 0 to 255.
                try:
                    colours.append(grid.colour(item)["rgba"])
                except GridError as exc:
                    raise PaletteError(str(exc)) from None
            else:
                raise PaletteError(
                    f"`{item}` is not a colour of a palette: each is `#rrggbb` or `#rrggbbaa`."
                )
        return colours, f"{len(colours)} colours"
    raise PaletteError(
        "`palette` is a palette's name (help with the query `palettes` lists them), a list "
        'of colours such as ["#000000", "#ffffff"], or a palette file.'
    )


def looks_like_file(value: object) -> bool:
    """Whether a `palette` string names a file rather than a preset."""
    return isinstance(value, str) and (
        "/" in value or "\\" in value
        or Path(value.strip()).suffix.lower() in (
            ".gpl", ".pal", ".act", ".col", ".hex", ".png", ".aseprite", ".ase", ".gif", ".bmp",
        )
    )


def listing(known: Mapping[str, Preset], query: str = "") -> str:
    """The palettes by name, the ones nearest ``query`` first when one is given."""
    if not known:
        return "This Aseprite has no palette presets."
    names = sorted((preset.name for preset in known.values()), key=str.lower)
    if query:
        wanted = key(query)
        near = [name for name in names if wanted and (wanted in key(name) or key(name) in wanted)]
        if near:
            return f"Close names: {', '.join(near)}."
    return f"Palettes ({len(names)}): {', '.join(names)}."


def shifts(colours: Sequence[Sequence[int]]) -> bool:
    """Whether a new indexed sprite puts a transparent entry 0 before these colours, as
    the driver does when the first is not transparent and there is room."""
    return bool(colours) and len(colours) < MAX_COLOURS and colours[0][3] != 0


def describe(name: str, colours: Sequence[Sequence[int]]) -> str:
    """One palette as the symbols a sprite made with it would use."""
    shown = " ".join(
        f"{SYMBOLS[index]}={hex_text(colour)}"
        for index, colour in enumerate(colours[: len(SYMBOLS)])
    )
    more = "" if len(colours) <= len(SYMBOLS) else (
        f" (and {len(colours) - len(SYMBOLS)} more, which have no symbol: use them as "
        "`#rrggbb` in ops)"
    )
    later = ""
    if shifts(colours):
        first = " ".join(
            f"{SYMBOLS[index + 1]}={hex_text(colour)}" for index, colour in enumerate(colours[:2])
        )
        later = (
            ". In a new sprite with color_mode indexed a transparent entry 0 comes first, so "
            f"there each colour is one symbol later: {first}{' ...' if len(colours) > 2 else ''}"
        )
    return f"{name}, {len(colours)} colours: {shown}{more}{later}"
