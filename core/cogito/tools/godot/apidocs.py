"""The installed Godot's own class reference, kept and searched (`docs`).

`--dump-extension-api-with-docs` writes every class, method, property, signal and constant
with its text (4.7.1: 11.9 MB in 2.2 s, 1,036 classes). A model remembers Godot 3 and
early Godot 4 together (`KinematicBody2D`, `move_and_slide(velocity)`), so what it is told
comes from the Godot that will run the game. Kept compressed for each version.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

_MEMBERS = 60
_MATCHES = 12
_TEXT = 1200
_BRIEF = 160

#: Godot 3's names that a model still writes, and what they are now (the manual's
#: "Upgrading from Godot 3 to Godot 4" page, read 2026-12-23).
RENAMED = {
    "KinematicBody2D": "CharacterBody2D", "KinematicBody": "CharacterBody3D",
    "Spatial": "Node3D", "Sprite": "Sprite2D", "AnimatedSprite": "AnimatedSprite2D",
    "Position2D": "Marker2D", "RigidBody": "RigidBody3D", "StaticBody": "StaticBody3D",
    "Area": "Area3D", "Camera": "Camera3D", "MeshInstance": "MeshInstance3D",
    "CollisionShape": "CollisionShape3D", "RayCast": "RayCast3D", "Particles2D": "GPUParticles2D",
    "Particles": "GPUParticles3D", "Light2D": "PointLight2D", "PoolStringArray":
    "PackedStringArray", "PoolVector2Array": "PackedVector2Array", "Reference": "RefCounted",
    "VisibilityNotifier2D": "VisibleOnScreenNotifier2D", "Navigation2D": "NavigationServer2D",
    "OpenSimplexNoise": "FastNoiseLite", "Tween node": "create_tween()", "File": "FileAccess",
    "Directory": "DirAccess", "WindowDialog": "Window", "ToolButton": "Button",
}


def cache_file(folder: Path, version: str) -> Path:
    return folder / f"api-{re.sub(r'[^A-Za-z0-9.]', '_', version)}.json.gz"


def load(path: Path) -> dict[str, Any] | None:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, ValueError, EOFError):
        return None
    return data if isinstance(data, dict) and "classes" in data else None


def save(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, scratch = tempfile.mkstemp(dir=path.parent, prefix=".api-")
    os.close(descriptor)
    try:
        with gzip.open(scratch, "wt", encoding="utf-8", compresslevel=5) as file:
            json.dump(data, file)
        os.replace(scratch, path)
    except BaseException:
        Path(scratch).unlink(missing_ok=True)
        raise


def _plain(text: str, limit: int = _TEXT) -> str:
    """Godot's own markup as plain text: `[member velocity]` is `velocity`."""
    text = re.sub(r"\[codeblocks?\]|\[/codeblocks?\]|\[/?gdscript[^\]]*\]", "\n", text)
    text = re.sub(r"\[csharp\].*?\[/csharp\]", "", text, flags=re.DOTALL)
    text = re.sub(r"\[(?:method|member|signal|constant|enum|param|annotation|theme_item|"
                  r"constructor|operator) ([^\]]+)\]", r"`\1`", text)
    text = re.sub(r"\[url=[^\]]*\](.*?)\[/url\]", r"\1", text)
    text = re.sub(r"\[/?(?:b|i|u|code|kbd|center|br)(?: [^\]]*)?\]", "", text)
    text = re.sub(r"\[(\w+)\]", r"\1", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


def _type(raw: str) -> str:
    return raw.replace("typedarray::", "Array of ").replace("enum::", "").replace(
        "bitfield::", "")


def _signature(method: Mapping[str, Any]) -> str:
    said = []
    for argument in method.get("arguments") or ():
        default = argument.get("default_value")
        said.append(f"{argument['name']}: {_type(argument['type'])}"
                    + (f" = {default}" if default is not None else ""))
    if method.get("is_vararg"):
        said.append("...")
    back = (method.get("return_value") or {}).get("type") or method.get("return_type") or "void"
    kind = "static " if method.get("is_static") else ""
    return f"{kind}{method['name']}({', '.join(said)}) -> {_type(back)}"


class Reference:
    def __init__(self, data: Mapping[str, Any]) -> None:
        self._classes: dict[str, Mapping[str, Any]] = {}
        for entry in (*data.get("builtin_classes", ()), *data.get("classes", ())):
            self._classes[entry["name"]] = entry
        self._functions = {entry["name"]: entry for entry in data.get("utility_functions", ())}
        self._lower = {name.lower(): name for name in (*self._classes, *self._functions)}
        self._enums = {entry["name"]: entry for entry in data.get("global_enums", ())}

    def search(self, query: str) -> str:
        query = query.strip().strip("`").removesuffix("()")
        if query in RENAMED and query not in self._classes:
            now = RENAMED[query]
            found = self._class(now) if now in self._classes else ""
            return f"`{query}` is Godot 3's name. In Godot 4 it is `{now}`.\n{found}".strip()
        owner, dot, member = query.partition(".")
        if dot and (name := self._lower.get(owner.lower())) in self._classes:
            told = self._member(str(name), member.strip())
            if told:
                return told
        if (name := self._lower.get(query.lower())) is not None:
            return self._class(name) if name in self._classes else self._function(name)
        for enum, entry in self._enums.items():
            if enum.lower() == query.lower():
                values = ", ".join(value["name"] for value in entry["values"][:80])
                return f"enum {enum}: {values}"
        return self._words(query)

    def _lineage(self, name: str) -> list[str]:
        chain: list[str] = []
        while name and name in self._classes and name not in chain:
            chain.append(name)
            name = self._classes[name].get("inherits") or ""
        return chain

    def _class(self, name: str) -> str:
        entry = self._classes[name]
        chain = self._lineage(name)
        lines = [f"{name}" + (f" < {' < '.join(chain[1:])}" if chain[1:] else "")]
        if entry.get("is_instantiable") is False:
            lines[0] += " (cannot be instantiated)"
        if said := _plain(entry.get("description") or entry.get("brief_description") or "", 700):
            lines.append(said)
        fields = entry.get("properties") or entry.get("members") or ()
        self._add(lines, "Properties", (
            f"{field['name']}: {_type(field['type'])}" for field in fields))
        # A property's own setter and getter say nothing the property does not.
        own = {kind + field["name"] for field in fields for kind in ("set_", "get_", "is_")}
        own |= {str(field.get(kind)) for field in fields for kind in ("setter", "getter")}
        self._add(lines, "Methods", (
            _signature(method) for method in entry.get("methods") or ()
            if method["name"] not in own))
        self._add(lines, "Signals", (
            _signature(signal).removesuffix(" -> void") for signal in entry.get("signals") or ()))
        self._add(lines, "Enums", (
            f"{enum['name']}: {', '.join(value['name'] for value in enum['values'][:12])}"
            for enum in entry.get("enums") or ()))
        lines.append(f"What it inherits is under {', '.join(chain[1:4]) or 'nothing'}. For one "
                     f"member in full: `{name}.member`.")
        return "\n".join(lines)

    @staticmethod
    def _add(lines: list[str], title: str, listed: Iterable[str]) -> None:
        found = list(listed)
        if not found:
            return
        more = f"; and {len(found) - _MEMBERS} more" if len(found) > _MEMBERS else ""
        lines.append(f"{title}: {'; '.join(found[:_MEMBERS])}{more}")

    def _member(self, name: str, member: str) -> str:
        for owner in self._lineage(name):
            entry = self._classes[owner]
            for kind in ("methods", "properties", "members", "signals", "constants"):
                for item in entry.get(kind) or ():
                    if item["name"].lower() == member.lower():
                        return self._full(owner, kind, item)
            for enum in entry.get("enums") or ():
                if enum["name"].lower() == member.lower():
                    return f"{owner}.{enum['name']}:\n" + "\n".join(
                        f"- {value['name']}: {_plain(value.get('description') or '', _BRIEF)}"
                        for value in enum["values"])
        return ""

    def _full(self, owner: str, kind: str, item: Mapping[str, Any]) -> str:
        if kind == "methods":
            head = _signature(item)
        elif kind == "signals":
            head = "signal " + _signature(item).removesuffix(" -> void")
        else:
            head = f"{item['name']}: {_type(item.get('type') or 'int')}" + (
                f" = {item['value']}" if "value" in item else "")
        return f"{owner}.{head}\n{_plain(item.get('description') or '')}".strip()

    def _function(self, name: str) -> str:
        entry = self._functions[name]
        return f"{_signature(entry)}\n{_plain(entry.get('description') or '')}".strip()

    def _words(self, query: str) -> str:
        words = [word for word in re.split(r"[^a-z0-9]+", query.lower()) if len(word) > 1]
        if not words:
            return "Name a class, `Class.member`, a function, or words to look for."
        scored: list[tuple[float, str, str]] = []

        def weigh(label: str, name: str, text: str, bonus: float) -> None:
            low, body = name.lower(), text.lower()
            score = sum(3.0 if word in low else 1.0 if word in body else 0.0 for word in words)
            if score and all(word in low or word in body for word in words):
                score += 5.0
            if score:
                scored.append((score + bonus - len(name) / 200, label, _plain(text, _BRIEF)))

        for name, entry in self._classes.items():
            weigh(name, name, entry.get("brief_description") or "", 0.5)
            for kind in ("methods", "properties", "signals"):
                for item in entry.get(kind) or ():
                    weigh(f"{name}.{item['name']}", f"{name}.{item['name']}",
                          item.get("description") or "", 0.0)
        for name, entry in self._functions.items():
            weigh(f"{name}()", name, entry.get("description") or "", 0.2)
        if not scored:
            return (f"Nothing in this Godot's reference matches `{query}`. Name a class "
                    "(`CharacterBody2D`), a member (`Node.get_node`) or other words. Words of "
                    "the language itself (`@export`, `await`, `match`) are not in it.")
        scored.sort(key=lambda found: (-found[0], found[1]))
        return "\n".join([f"For `{query}`:", *(
            f"- {label}: {text}" for _score, label, text in scored[:_MATCHES])])
