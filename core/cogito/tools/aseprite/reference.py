"""The vocabulary of the `aseprite` tool, given on demand.

The tool's definition is on every step, so it names the ops and leaves their fields, the
palettes, the export options, the program's commands and its Lua API to `help`. What the
program itself can say, it says: palettes come from its extensions, commands and their
menus from its `gui.xml` and `strings/en.ini`, API classes from its Lua registry, CLI
options from `aseprite --help`. Only the documented command parameters are a table here,
copied from github.com/aseprite/api `api/command/*.md` (read 2026-12-01), since the
install does not carry them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

# The help topics, each with its line in the overview. `help` takes a topic only if it is here.
TOPICS = {
    "ops": "every op of `write` with its fields.",
    "palettes": "the palettes this Aseprite has; `palettes NAME` shows one's colours.",
    "export": "the `options` of `export`, and the program's own command-line options.",
    "commands": "the program's menu commands; `commands WORD` finds some, with parameters.",
    "script": "what a `script` has to work with.",
    "api": "the Lua API's classes; `api Sprite` lists one's properties and methods.",
}

OVERVIEW = "Topics (send one as `query`):\n" + "\n".join(
    f"- {topic}: {line}" for topic, line in TOPICS.items()
)

OPS = (
    "`write` takes `cels` and `ops`. Coordinates are canvas pixels: x to the "
    "right, y down, (0, 0) the top left. A colour is `#rrggbb`, `#rrggbbaa`, a "
    "palette symbol (`0`-`9`, `a`-`z`, `A`-`Z`: entry n) or `transparent`.\n"
    "\n"
    "cels: [{\"layer\": \"body\", \"frame\": 1, \"rows\": [\"..33..\", \".3bb3.\", \"..33..\"],"
    " \"x\": 0, \"y\": 0}]\n"
    "  What the canvas shows of the cel: what was there is replaced, and a part of "
    "the cel past the canvas stays. Rows are strings of "
    "equal length, one symbol a pixel, `.` transparent; spaces and the rulers a "
    "result shows are ignored. A layer that does not exist is made above the "
    "others (name the bottom layer first), and frames are added up to the one "
    "named. `x`, `y` place smaller rows.\n"
    "\n"
    "Drawing ops work on one layer and frame(s). Give `layer` and `frame` once: "
    "the ops after it use the same layer and the same frames, every one of them "
    "after a list or `all`, until one names another. `frame` is a number, a list, "
    "`2-4` or `all`.\n"
    "- {\"op\": \"pixels\", \"color\": \"7\", \"points\": [[3, 4], [4, 4]]}\n"
    "- {\"op\": \"line\", \"color\": \"#ff004d\", \"points\": [[0, 0], [7, 7], [7, 12]]}   "
    "(two points or a path)\n"
    "- {\"op\": \"rect\", \"color\": \"c\", \"x\": 2, \"y\": 2, \"w\": 8, \"h\": 5, \"fill\": true}"
    "   (outline without `fill`)\n"
    "- {\"op\": \"ellipse\", \"color\": \"b\", \"x\": 2, \"y\": 2, \"w\": 9, \"h\": 9, \"fill\": "
    "true}   (its bounding box; or \"cx\", \"cy\", \"r\")\n"
    "- {\"op\": \"fill\", \"color\": \"3\", \"x\": 5, \"y\": 5}   (the paint bucket; "
    "\"contiguous\": false recolours every pixel of that colour)\n"
    "- {\"op\": \"paste\", \"x\": 4, \"y\": 6, \"rows\": [\"7.7\", \".7.\"]}   (rows over what "
    "is there; a `.` keeps the pixel under it, unless \"erase\": true)\n"
    "- {\"op\": \"erase\", \"x\": 0, \"y\": 0, \"w\": 4, \"h\": 4}   (what the canvas shows, "
    "in the box or all of it without one; a part of the cel past the canvas stays)\n"
    "- {\"op\": \"replace\", \"from\": \"8\", \"to\": \"e\"}\n"
    "- {\"op\": \"move\", \"dx\": 1, \"dy\": -2}   (the whole cel, its part past the canvas "
    "too; what goes past the box around the canvas and the cel is lost, and the result "
    "says so)\n"
    "- {\"op\": \"flip\", \"direction\": \"horizontal\"}   (or vertical)\n"
    "- {\"op\": \"outline\", \"color\": \"0\"}   (one pixel around what is drawn; "
    "\"corners\": true also diagonally)\n"
    "- {\"op\": \"copy\", \"from\": {\"frame\": 1}, \"frame\": 2}   (one cel to another; "
    "\"from\": {\"layer\": \"a\", \"frame\": 1} across layers)\n"
    "\n"
    "Structure ops:\n"
    "- {\"op\": \"layer\", \"name\": \"shadow\", \"opacity\": 128, \"blend\": \"multiply\", "
    "\"visible\": true, \"order\": \"bottom\"}   (makes the layer or changes it; also "
    "\"rename\", \"above\"/\"below\": another layer, \"group\": a group's name, \"kind\": "
    "\"group\")\n"
    "- {\"op\": \"remove_layer\", \"name\": \"shadow\"}\n"
    "- {\"op\": \"frame\", \"copy\": 1}   (a copy of frame 1 right after it; the ops "
    "after it draw on the copy. Without `copy` an empty frame at the end, or at "
    "\"at\"; \"count\" for several)\n"
    "- {\"op\": \"remove_frame\", \"frame\": [3, 4]}\n"
    "- {\"op\": \"duration\", \"ms\": 120}   (every frame, or \"frame\": ...; \"ms\": [100,"
    " 100, 200] sets them in order)\n"
    "- {\"op\": \"tag\", \"name\": \"walk\", \"from\": 1, \"to\": 4, \"direction\": \"pingpong\","
    " \"repeats\": 0}   (forward, reverse, pingpong, pingpong_reverse)\n"
    "- {\"op\": \"remove_tag\", \"name\": \"walk\"}\n"
    "- {\"op\": \"slice\", \"name\": \"hitbox\", \"x\": 2, \"y\": 2, \"w\": 12, \"h\": 14, "
    "\"pivot\": [8, 15], \"center\": [4, 4, 8, 8]}   (`center` makes it a 9-slice)\n"
    "- {\"op\": \"remove_slice\", \"name\": \"hitbox\"}\n"
    "- {\"op\": \"canvas\", \"width\": 32, \"height\": 32, \"anchor\": \"bottom\"}   (more or"
    " less room around the drawing; nothing is scaled)\n"
    "- {\"op\": \"crop\", \"x\": 0, \"y\": 0, \"w\": 16, \"h\": 16}   {\"op\": \"trim\"}   (trim "
    "cuts the empty border)\n"
    "- {\"op\": \"scale\", \"factor\": 2}   (every pixel larger, hard edges; or "
    "\"width\", \"height\")\n"
    "- {\"op\": \"rotate\", \"angle\": 90}   (the whole sprite, clockwise)\n"
    "- {\"op\": \"color_mode\", \"mode\": \"indexed\"}   (rgb, indexed, gray. In an "
    "indexed sprite one palette entry is the transparent colour; a grayscale one "
    "has no symbols, so convert to gray last)\n"
    "- {\"op\": \"palette\", \"add\": [\"#ff004d\"]}   (after the colours there; "
    "\"colors\": a name or a list replaces the palette)\n"
    "- {\"op\": \"command\", \"name\": \"HueSaturation\", \"params\": {\"hue\": 30}, \"layer\":"
    " \"body\", \"frame\": \"all\"}   (a command of the program that changes the "
    "sprite; the topic `commands` lists which run here. Any other runs in a "
    "script where the program runs in a sandbox)\n"
    "\n"
    "If one op fails, nothing is saved, and the error says which op and what to "
    "send."
)

EXPORT = (
    "export writes files from the sprite at `path`:\n"
    "- `output`: one file, the format from its extension: png, gif, webp, jpg, "
    "bmp, tga, pcx, ico, qoi, svg, css, fli, aseprite. A still format (png, "
    "jpg...) of several frames writes one file a frame (name1.png, name2.png...; "
    "or put {frame1} in the name, e.g. `walk_{frame1}.png`); gif, webp and fli "
    "hold the animation.\n"
    "- `sheet`: a sprite sheet image, and `data`: its JSON (frame rectangles, "
    "durations, tags, layers, slices).\n"
    "- `scale` (whole number), `tag` (only that animation), `layer` (only that "
    "layer), `frame` (a number or `2-4`).\n"
    "- `options`, an object: \"sheet_type\": horizontal | vertical | rows | columns"
    " | packed; \"columns\" or \"rows\": a number; \"data_format\": \"json-array\" "
    "(default) or \"json-hash\"; \"padding\": pixels between frames; "
    "\"border_padding\", \"inner_padding\"; \"extrude\": true (repeat each frame's edge"
    " one pixel, against bleeding); \"trim\": true; \"split_layers\", \"split_tags\", "
    "\"split_slices\": true (a file or sheet entry for each; use {layer}, {tag} or "
    "{slice} in the name); \"all_layers\": true (hidden layers too); "
    "\"ignore_empty\", \"merge_duplicates\", \"power_of_two\": true; \"filename_format\":"
    " the name of each frame in the JSON; \"overwrite\": true to replace a file "
    "this conversation did not write (it is kept for undo).\n"
    "Examples:\n"
    "  {\"action\": \"export\", \"path\": \"art/slime.aseprite\", \"output\": "
    "\"art/slime.gif\", \"scale\": 8}\n"
    "  {\"action\": \"export\", \"path\": \"art/hero.aseprite\", \"sheet\": \"art/hero.png\","
    " \"data\": \"art/hero.json\", \"options\": {\"sheet_type\": \"packed\", \"padding\": 1, "
    "\"extrude\": true}}\n"
    "  {\"action\": \"export\", \"path\": \"art/hero.aseprite\", \"output\": "
    "\"art/frames/{tag}_{frame1}.png\", \"options\": {\"split_tags\": true}}"
)

SCRIPT = (
    "script runs `code`, Lua 5.4, inside Aseprite without its window, for what "
    "the ops do not cover: tilemaps and tilesets, selections, filters, cel "
    "properties, user data, `app.command`.\n"
    "- `sprite` is the sprite at `path` (nil when the file does not exist: make "
    "one with `sprite = Sprite(32, 32)`). It is saved to `path` after the code "
    "runs without error.\n"
    "- `OUT` is a folder: a file the code saves there (`sprite:saveCopyAs(OUT .. "
    "\"/name.png\")`) is put beside `path`, if it is a kind of file Aseprite saves "
    "(a picture, a sprite, .svg, .css), and never under .git, .github, .githooks or "
    ".vscode. Any other file in OUT refuses the whole call and nothing is kept; sheet "
    "data (.json) comes from the `export` action's `data`. `PROJECT` is the project "
    "folder, for reading files.\n"
    "- `print(...)` comes back as the result. There is no window: `Dialog`, "
    "`app.alert` and `app.editor` do nothing here.\n"
    "- A command takes `ui = false`: `app.command.Outline{ ui = false, color = "
    "Color{ r = 0, g = 0, b = 0, a = 255 }, place = \"outside\" }`. It acts on "
    "`app.sprite`, `app.layer` and `app.frame`; set them first. It returns false,"
    " not an error, when it did not run. Where the program runs without a sandbox,"
    " a script gets only the commands the `command` op runs; any other is refused.\n"
    "- Pixels: `image:getPixel(x, y)` and `image:drawPixel(x, y, "
    "app.pixelColor.rgba(r, g, b, a))` on `cel.image`, whose (0, 0) is at "
    "`cel.position` on the canvas. `Image(sprite.spec)` then "
    "`image:drawSprite(sprite, frame)` gives a whole frame.\n"
    "- Frames count from 1; `frame.duration` is in seconds.\n"
    "The topic `api` lists every class of this Aseprite; `api Sprite` one class's"
    " properties and methods. The topic `commands` lists the commands."
)

#: Parameters of the documented commands (github.com/aseprite/api api/command/*.md).
COMMAND_PARAMS: dict[str, str] = {
    "AddColor": "source | color",
    "AutocropSprite": "byGrid",
    "BrightnessContrast": "channels, brightness, contrast",
    "CanvasSize": "left, top, right, bottom, bounds, trimOutside",
    "CelOpacity": "opacity",
    "ChangePixelFormat": "format, dithering, rgbmap, toGray, fitCriteria",
    "ColorCurve": "channels, curve",
    "ColorQuantization": "withAlpha, maxColors, useRange, algorithm",
    "ConvolutionMatrix": "channels, tiledMode, fromResource",
    "CopyColors": "before",
    "CropSprite": "x, y, width, height",
    "Despeckle": "channels, width, height, tiledMode",
    "FlattenLayers": "visibleOnly",
    "Flip": "target, orientation",
    "FrameProperties": "frame",
    "FrameTagProperties": "name",
    "HueSaturation": "channels, mode, hue, saturation, lightness, alpha",
    "InvertColor": "channels",
    "LayerOpacity": "opacity",
    "MaskByColor": "color, tolerance, mode",
    "ModifySelection": "modifier, quantity, brush",
    "MoveColors": "before",
    "MoveMask": "target, wrap, direction, units, quantity",
    "NewFrame": "content",
    "NewLayer": "name, group, reference, tilemap, gridBounds, top, before",
    "Outline": "channels, place, matrix, color, bgColor, tiledMode",
    "PaletteSize": "size",
    "ReplaceColor": "channels, from, to, tolerance",
    "Rotate": "target, angle",
    "SpriteSize": "width, height, scale, scaleX, scaleY, lockRatio, method",
}

# driver.lua's list of allowed commands as it is written there: an empty table, filled by
# a loop over quoted names, one or more to a line.
_COMMANDS = re.compile(
    r'^local COMMANDS = \{\}\nfor _, name in ipairs\(\{\n((?:  "[A-Za-z]+",(?: "[A-Za-z]+",)*\n)+)'
    r"\}\) do\n  COMMANDS\[name:lower\(\)\] = name\nend$",
    re.M,
)
# A plain assignment to COMMANDS, one of its entries or a field of it (`COMMANDS =`,
# `COMMANDS[...] =`, `COMMANDS.x =`): the definition has two, and a third stops the import.
# Other ways to change a table are not looked for.
_COMMANDS_SET = re.compile(r"\bCOMMANDS[ \t]*(?:\[[^\]\n]*\]|\.\w+)?[ \t]*=(?!=)")


def _driver_commands() -> tuple[str, ...]:
    """The commands driver.lua allows. The driver is what enforces the list, also in the
    person's window, so this reads it from there instead of keeping a copy."""
    driver = Path(__file__).with_name("driver.lua").read_text("utf-8")
    found = _COMMANDS.findall(driver)
    if len(found) != 1 or len(_COMMANDS_SET.findall(driver)) != 2:
        raise RuntimeError(
            "driver.lua must fill COMMANDS once, as `local COMMANDS = {}` then `for _, name in "
            'ipairs({` with lines of quoted names (`  "AutocropSprite", "CanvasSize",`), and '
            "add nothing to it elsewhere: reference.py reads the list from there."
        )
    return tuple(re.findall(r'"([A-Za-z]+)"', found[0]))


#: The commands the `command` op runs: the ones that change the sprite and nothing else.
OP_COMMANDS = _driver_commands()

#: The API's classes by the name a script writes, where the registry's differs.
CLASS_NAMES = {
    "doc::Sprite": "Sprite", "ImageObj": "Image", "FrameObj": "Frame", "PaletteObj": "Palette",
    "app::Color": "Color", "gfx::Point": "Point", "gfx::Rect": "Rectangle", "gfx::Size": "Size",
    "SelectionObj": "Selection", "BrushObj": "Brush", "RangeObj": "Range", "app::Site": "Site",
    "doc::ImageSpec": "ImageSpec", "base::Version": "Version", "ui::Window": "Window",
    "EditorObj": "Editor", "gfx::ColorSpace": "ColorSpace", "AppFS": "app.fs", "AppOS": "app.os",
    "AppCommand": "app.command", "AppPreferences": "app.preferences", "Clipboard": "app.clipboard",
    "Json": "json", "Theme": "app.theme",
}
_HIDDEN = re.compile(
    r"Iterator|^FILE\*$|^(Cels|Frames|Images|Layers|Palettes|Slices|Sprites|Tags)Obj$"
    r"|^Tilesets$|^JsonObj$|^App$|^Command$|^Section$|^Theme(Color|Dimension)$"
)


@dataclass(frozen=True, slots=True)
class Command:
    name: str
    title: str = ""
    menu: str = ""
    variants: tuple[str, ...] = field(default_factory=tuple)


def _strings(path: Path) -> dict[str, dict[str, str]]:
    sections: dict[str, dict[str, str]] = {}
    current: dict[str, str] = {}
    try:
        text = path.read_text("utf-8", "replace")
    except OSError:
        return sections
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            current = sections.setdefault(line[1:-1], {})
        elif "=" in line and not line.startswith(("#", ";")):
            name, _, value = line.partition("=")
            current[name.strip()] = value.strip()
    return sections


def _plain(text: str) -> str:
    """A menu's text without its accelerator mark and dots."""
    return text.replace("&", "").replace("...", "").replace("…", "").strip()


def commands(data: Path | None) -> dict[str, Command]:
    """Every command the program's menus and shortcuts name, with its menu path."""
    if data is None:
        return {}
    try:
        root = ET.parse(data / "gui.xml").getroot()
    except (OSError, ET.ParseError):
        return {}
    strings = _strings(data / "strings" / "en.ini")
    titles, menus = strings.get("commands", {}), strings.get("main_menu", {})
    found: dict[str, Command] = {}
    variants: dict[str, list[str]] = {}

    def text_of(node: ET.Element) -> str:
        raw = node.get("text") or ""
        if raw.startswith("@."):
            raw = menus.get(raw[2:], raw[2:])
        return _plain(raw)

    def note(node: ET.Element, menu: str) -> None:
        name = node.get("command")
        if not name:
            return
        params = [f"{p.get('name')}={p.get('value')}" for p in node.findall("param")]
        if params:
            listed = variants.setdefault(name, [])
            shown = ", ".join(params)
            if shown not in listed:
                listed.append(shown)
        known = found.get(name)
        title = _plain(titles.get(name, "")).replace("{0}", "").replace("  ", " ").strip()
        if known is None or (menu and not known.menu):
            found[name] = Command(name, title, menu)

    def walk(node: ET.Element, trail: tuple[str, ...]) -> None:
        for child in node:
            if child.tag == "menu":
                label = text_of(child)
                walk(child, (*trail, label) if label else trail)
            elif child.tag == "item":
                note(child, " > ".join((*trail, text_of(child))) if trail else "")
            else:
                walk(child, trail)

    for menu in root.iter("menu"):
        if menu.get("id") == "main_menu":
            walk(menu, ())
            break
    for node in root.iter():
        if node.tag in ("key", "item") and node.get("command"):
            note(node, "")
    return {
        name: Command(name, command.title, command.menu, tuple(variants.get(name, ())))
        for name, command in sorted(found.items())
    }


def commands_text(known: Mapping[str, Command], query: str) -> str:
    """The commands, or the ones a word finds, with their parameters."""
    if not known:
        return (
            "This install's command list could not be read. A command runs as "
            '{"op": "command", "name": "Outline", "params": {...}}; see aseprite.org/api.'
        )
    words = [word for word in re.split(r"[\s,]+", query.lower()) if word and word != "commands"]
    if not words:
        groups: dict[str, list[str]] = {}
        for command in known.values():
            top = command.menu.split(" > ")[0] if command.menu else "Other (shortcuts only)"
            groups.setdefault(top, []).append(command.name)
        lines = [
            f"{len(known)} commands of this Aseprite, by menu. `commands WORD` shows the ones "
            "matching, with their parameters.",
            'As an op, {"op": "command", "name": NAME, "params": {...}} in `write`, these run '
            f"(they change the sprite and nothing else): {', '.join(OP_COMMANDS)}.",
            "Any other runs in a script (action script): `app.command.NAME{ui = false, ...}`, "
            "where the program runs in a sandbox; without one a script runs these only.",
        ]
        for top, names in groups.items():
            lines.append(f"{top}: {', '.join(names)}")
        return "\n".join(lines)
    hits = [
        command for command in known.values()
        if all(word in f"{command.name} {command.title} {command.menu}".lower() for word in words)
    ]
    if not hits:
        return (
            f"No command matches `{' '.join(words)}`. Call help with the query `commands` "
            "for all of them."
        )
    lines = []
    for command in hits[:25]:
        line = f"- {command.name}"
        if command.title and command.title.lower() != command.name.lower():
            line += f" ({command.title})"
        if command.menu:
            line += f", menu {command.menu}"
        params = COMMAND_PARAMS.get(command.name)
        if params:
            line += f". Parameters: {params}"
        if command.variants:
            line += f". As the menus call it: {'; '.join(command.variants[:6])}"
        line += (
            ". Runs as an op" if command.name in OP_COMMANDS
            else ". In a script only, where the program runs in a sandbox"
        )
        lines.append(line)
    if len(hits) > 25:
        lines.append(f"... and {len(hits) - 25} more; add a word.")
    lines.append(
        "A command acts on the layer and frame the op names, once for each frame; one that "
        "changes the whole sprite, a whole layer or the selection (SpriteSize, CanvasSize, "
        "DuplicateLayer, MaskAll...) runs once. Flip and Rotate run once, or once for each "
        'frame when `params.target` is "mask" (the selected pixels). `ui` is always false here. A '
        "command with no parameters listed takes none or is not documented: try it, and "
        "the result says if it did not run."
    )
    return "\n".join(lines)


def api_text(api: Mapping[str, Any], query: str) -> str:
    """The Lua API as this Aseprite's registry has it: all classes, or one."""
    classes: Mapping[str, Any] = api.get("classes", {})
    friendly = {
        CLASS_NAMES.get(name, name): members
        for name, members in classes.items() if not _HIDDEN.search(name)
    }
    words = [word for word in re.split(r"[\s,]+", query) if word and word.lower() != "api"]
    if not words:
        enums = ", ".join(sorted(api.get("enums", {})))
        return (
            f"Aseprite {api.get('version', '?')}, API {api.get('api', '?')}. Classes: "
            f"{', '.join(sorted(friendly, key=str.lower))}.\n"
            f"app has: {', '.join(api.get('app', []))}.\n"
            f"Constants: {enums}.\n"
            "`api NAME` lists a class's properties and methods, or a constant's values."
        )
    lines = []
    for word in words[:4]:
        wanted = word.lower().removeprefix("app.") if word.lower() not in (
            name.lower() for name in friendly
        ) else word.lower()
        match = next((name for name in friendly if name.lower() == word.lower()), None) or next(
            (name for name in friendly if name.lower() == wanted), None
        )
        if match is not None:
            members = friendly[match]
            lines.append(
                f"{match}\n  properties: {', '.join(members.get('properties', [])) or '(none)'}\n"
                f"  methods: {', '.join(members.get('methods', [])) or '(none)'}"
            )
            continue
        enum = next((name for name in api.get("enums", {}) if name.lower() == word.lower()), None)
        if enum is not None:
            lines.append(f"{enum}: {', '.join(api['enums'][enum])}")
            continue
        if word.lower() == "app":
            lines.append(f"app: {', '.join(api.get('app', []))}")
            continue
        near = [name for name in friendly if word.lower() in name.lower()]
        lines.append(
            f"There is no class `{word}`."
            + (
                f" Close: {', '.join(near)}." if near
                else " Call help with the query `api` for all."
            )
        )
    return "\n".join(lines)
