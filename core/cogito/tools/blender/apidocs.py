"""What the model can look up: `kit`'s helpers, read from their source, and the installed
Blender's own types and operators, written down by it once per install (`inblender/
apidump.py`) and searched here.

The API is asked of the installed Blender and not recalled, because the names change:
most failing scripts in 3DCodeBench failed on names from another version (arXiv
2606.01057), and retrieval over Blender's documentation cut LL3M's errors per generation
from 3.29 to 2.43 (arXiv 2508.08228); both are their numbers.
"""

from __future__ import annotations

import ast
import gzip
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from cogito.tools.ranking import Bm25, terms

_KIT = Path(__file__).resolve().parent / "inblender" / "kit.py"
#: Results of a search, and the properties shown for each.
HITS = 6
SHOWN = 10

KIT_HEAD = (
    "kit: helpers in metres and degrees, already imported in a script. `at` is where the "
    "centre of the new object goes; for mesh, lathe, extrude and tube, which take "
    "coordinates of their own, it is where their (0, 0, 0) goes. A helper that creates "
    "`name` replaces an object already called that, so a script can be sent again with "
    "corrected numbers; copies made by duplicate or mirror without a `name` get names of "
    "their own. Each returns the object. Where a helper takes an object, its name works "
    "too. All of `bpy` stays available."
)


def kit_reference() -> str:
    """Every public helper with its arguments and what it does, from `kit.py` itself."""
    tree = ast.parse(_KIT.read_text(encoding="utf-8"))
    lines = [KIT_HEAD]
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
            said = " ".join((ast.get_docstring(node) or "").split())
            lines.append(f"kit.{node.name}({_signature(node.args)}): {said}")
    return "\n".join(lines)


def _signature(arguments: ast.arguments) -> str:
    names = [argument.arg for argument in arguments.args]
    defaults = [None] * (len(names) - len(arguments.defaults)) + list(arguments.defaults)
    return ", ".join(
        name if default is None else f"{name}={ast.unparse(default)}"
        for name, default in zip(names, defaults, strict=True)
    )


# -- the installed Blender's API ----------------------------------------------------------


def cache_file(directory: Path, stamp: str) -> Path:
    """Where one install's API is kept: named by the install's stamp, so another Blender
    never reads it."""
    return directory / f"api-{hashlib.sha256(stamp.encode()).hexdigest()[:16]}.json.gz"


def save(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name(f".{path.name}.tmp")
    with gzip.open(scratch, "wt", encoding="utf-8") as handle:
        json.dump(data, handle)
    scratch.replace(path)


def load(path: Path) -> dict[str, Any] | None:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, EOFError):
        return None
    if not isinstance(data, dict) or "types" not in data or "operators" not in data:
        return None
    return data


def _default(value: Any) -> str:
    if isinstance(value, str):
        return repr(value)
    if isinstance(value, list):
        return "(" + ", ".join(_default(item) for item in value) + ")"
    return str(value)


def _property(prop: Mapping[str, Any], *, options: bool) -> str:
    kind = prop["type"]
    if prop.get("of"):
        kind = f"{kind} of {prop['of']}"
    if prop.get("length"):
        kind = f"{kind}[{prop['length']}]"
    text = f"{prop['id']}: {kind}"
    if "default" in prop:
        text += f" = {_default(prop['default'])}"
    if prop.get("readonly"):
        text += " (read-only)"
    if prop.get("enum") and options:
        text += " in " + ", ".join(prop["enum"])
    if prop.get("doc"):
        text += f" - {prop['doc']}"
    return text


class ApiIndex:
    """One Blender's types and operators, by name and by words."""

    def __init__(self, data: Mapping[str, Any]) -> None:
        self.version = str(data.get("version", ""))
        self._types: Mapping[str, Any] = data["types"]
        self._operators: Mapping[str, Any] = data["operators"]
        self._entries: list[tuple[str, str]] = (
            [("type", name) for name in self._types]
            + [("operator", name) for name in self._operators]
        )
        self._ranking: Bm25 | None = None

    # -- one entry ------------------------------------------------------------------------

    def _chain(self, name: str) -> list[str]:
        found = []
        base = self._types.get(name, {}).get("base")
        while base and base in self._types and base not in found:
            found.append(base)
            base = self._types[base].get("base")
        return found

    def type_text(self, name: str, *, wanted: frozenset[str] = frozenset(), full: bool) -> str:
        entry = self._types[name]
        bases = self._chain(name)
        head = f"bpy.types.{name}" + (f" ({bases[0]})" if bases else "")
        lines = [f"{head}: {entry.get('doc') or 'no description'}"]
        props = list(entry.get("props") or ())
        if not full:
            matching = [p for p in props if wanted & set(terms(f"{p['id']} {p.get('doc', '')}"))]
            props = (matching + [p for p in props if p not in matching])[:SHOWN]
        lines += [f"  .{_property(prop, options=full)}" for prop in props]
        left = len(entry.get("props") or ()) - len(props)
        funcs = list(entry.get("funcs") or ())
        for function in funcs if full else funcs[:4]:
            lines.append(
                f"  .{function['id']}({', '.join(function['args'])})"
                + (f" - {function['doc']}" if function.get("doc") else "")
            )
        left += len(funcs) - (len(funcs) if full else min(4, len(funcs)))
        if left > 0:
            lines.append(f"  ... {left} more: ask docs for `{name}` to see all.")
        if full and bases:
            inherited = [
                prop["id"] for base in bases for prop in self._types[base].get("props") or ()
            ]
            if inherited:
                lines.append(f"  Also, from {', '.join(bases)}: {', '.join(inherited[:60])}.")
        return "\n".join(lines)

    def operator_text(self, name: str, *, full: bool) -> str:
        entry = self._operators[name]
        arguments = entry.get("args") or ()
        call = ", ".join(
            f"{arg['id']}={_default(arg['default'])}" if "default" in arg else arg["id"]
            for arg in arguments
        )
        lines = [f"bpy.ops.{name}({call}): {entry.get('doc') or entry.get('name') or ''}"]
        if full:
            lines += [f"  {_property(arg, options=True)}" for arg in arguments]
        return "\n".join(lines)

    # -- by name, by words ----------------------------------------------------------------

    def lookup(self, query: str) -> str | None:
        """The whole entry when ``query`` is a type's or an operator's name."""
        name = query.strip().strip("`").removesuffix("()")
        for prefix in ("bpy.types.", "bpy.ops.", "bpy."):
            name = name.removeprefix(prefix)
        if name in self._types:
            return self.type_text(name, full=True)
        if name in self._operators:
            return self.operator_text(name, full=True)
        folded = name.lower()
        for known in self._types:
            if known.lower() == folded:
                return self.type_text(known, full=True)
        return None

    def _text(self, kind: str, name: str) -> str:
        if kind == "type":
            entry = self._types[name]
            props = " ".join(prop["id"] for prop in entry.get("props") or ())
            return f"{name} {name} {entry.get('doc', '')} {props}"
        entry = self._operators[name]
        arguments = " ".join(arg["id"] for arg in entry.get("args") or ())
        return f"{name} {name} {entry.get('name', '')} {entry.get('doc', '')} {arguments}"

    def search(self, query: str, limit: int = HITS) -> str:
        """The entries that match ``query`` best, or a line saying none do."""
        exact = self.lookup(query)
        if exact is not None:
            return exact
        wanted = terms(query)
        if not wanted:
            return "Give `query` a type, an operator or a few words, e.g. `bevel modifier`."
        if self._ranking is None:
            self._ranking = Bm25([terms(self._text(kind, name)) for kind, name in self._entries])
        scores = self._ranking.scores(wanted)
        ranked = sorted(range(len(scores)), key=lambda index: scores[index], reverse=True)
        chosen = [index for index in ranked[:limit] if scores[index] > 0]
        if not chosen:
            return (
                f"Nothing in Blender {self.version}'s API matches `{query}`. Try other "
                "words, or a type's name (e.g. `BevelModifier`, `Object`, `Mesh`)."
            )
        parts = []
        for index in chosen:
            kind, name = self._entries[index]
            parts.append(
                self.type_text(name, wanted=frozenset(wanted), full=False) if kind == "type"
                else self.operator_text(name, full=False)
            )
        return f"Blender {self.version}, read from the installed program:\n" + "\n".join(parts)
