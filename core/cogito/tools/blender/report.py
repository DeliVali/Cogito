"""What a call says to the model: the parts with their sizes, what changed, what looks
wrong, and an error with what to try next.

The numbers come from the driver's measurements (`inblender/scene.py`, `checks.py`). Adding
part measurements (centres, dimensions) to the views cut a model's shape error from 0.0150
to 0.0099 in 3DHarnessBench (arXiv 2609.06535; their numbers, from 10 instances with one
model on a reconstruction task). Here the model reads the measurements of what it just
built, which no paper we read measures.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

#: Objects listed one by one; a larger scene names the ones this call touched first.
LISTED = 40
#: The most of a script's own printing that is passed on.
PRINTED = 1500

_KIND = {
    "MESH": "mesh", "CURVE": "curve", "SURFACE": "surface", "FONT": "text", "META": "metaball",
    "LIGHT": "light", "CAMERA": "camera", "EMPTY": "empty", "ARMATURE": "armature",
    "LATTICE": "lattice", "GREASEPENCIL": "grease pencil", "VOLUME": "volume",
    "POINTCLOUD": "point cloud", "CURVES": "hair curves", "SPEAKER": "speaker",
    "LIGHT_PROBE": "light probe",
}


def number(value: float) -> str:
    """A length or coordinate, to the millimetre, without trailing zeros."""
    text = f"{float(value):.3f}".rstrip("0").rstrip(".")
    return "0" if text in {"", "-0"} else text


def triple(values: Sequence[float]) -> str:
    return ", ".join(number(value) for value in values)


def _centre(entry: Mapping[str, Any]) -> list[float]:
    if "min" in entry:
        return [(low + high) / 2 for low, high in zip(entry["min"], entry["max"], strict=True)]
    return list(entry["location"])


def object_line(name: str, entry: Mapping[str, Any]) -> str:
    kind = _KIND.get(entry["type"], entry["type"].lower())
    parts = [kind]
    if entry.get("tris"):
        size = entry["size"]
        centre = _centre(entry)
        parts.append(f"{number(size[0])} x {number(size[1])} x {number(size[2])} m")
        parts.append(f"centre ({triple(centre)})")
        if any(abs(a - b) > 0.0015 for a, b in zip(centre, entry["location"], strict=True)):
            parts.append(f"origin ({triple(entry['location'])})")
        parts.append(f"{entry['faces']:,} faces")
    else:
        parts.append(f"at ({triple(entry['location'])})")
    if any(abs(angle) > 0.05 for angle in entry.get("rotation", ())):
        parts.append(f"rotated ({triple(entry['rotation'])})")
    if entry.get("materials"):
        parts.append("material " + ", ".join(entry["materials"]))
    if entry.get("modifiers"):
        parts.append("modifiers " + ", ".join(kind.lower() for kind in entry["modifiers"]))
    if entry.get("parent"):
        parts.append(f"child of {entry['parent']}")
    if entry.get("hidden"):
        parts.append("hidden")
    return f"{name}: " + ", ".join(parts)


def whole(objects: Mapping[str, Mapping[str, Any]]) -> str:
    """The size of everything that shows, in a sentence, or "" when nothing does."""
    shown = [entry for entry in objects.values() if "min" in entry and not entry.get("hidden")]
    if not shown:
        return ""
    low = [min(entry["min"][axis] for entry in shown) for axis in range(3)]
    high = [max(entry["max"][axis] for entry in shown) for axis in range(3)]
    size = [high[axis] - low[axis] for axis in range(3)]
    triangles = sum(entry["tris"] for entry in shown)
    return (
        f"All together: {number(size[0])} x {number(size[1])} x {number(size[2])} m "
        f"(x, y, z), from z = {number(low[2])} to z = {number(high[2])}, "
        f"{triangles:,} triangles."
    )


def scene_lines(
    scene: Mapping[str, Any], *, first: Sequence[str] = (), limit: int = LISTED
) -> list[str]:
    """The scene's objects, those in ``first`` before the rest, with a count of what was
    left out."""
    objects = scene["objects"]
    if not objects:
        return ["The scene is empty."]
    order = [name for name in first if name in objects]
    order += [name for name in objects if name not in order]
    lines = [object_line(name, objects[name]) for name in order[:limit]]
    if len(order) > limit:
        lines.append(
            f"... and {len(order) - limit} more objects. Read one with `object`, or list "
            "them from a script: `print([o.name for o in bpy.data.objects])`."
        )
    total = whole(objects)
    if total:
        lines.append(total)
    return lines


def change_lines(changes: Mapping[str, Sequence[str]]) -> list[str]:
    lines = []
    for label, key in (("New", "created"), ("Changed", "changed"), ("Removed", "removed")):
        names = list(changes.get(key) or ())
        if names:
            more = f" and {len(names) - 30} more" if len(names) > 30 else ""
            listed = ", ".join(names[:30]) + more
            lines.append(f"{label}: {listed}.")
    return lines or ["Nothing in the scene changed."]


def check_lines(checks: Sequence[Mapping[str, Any]]) -> list[str]:
    """What the measurements found, in sentences the model can act on."""
    lines = []
    for check in checks:
        kind = check.get("kind")
        if kind == "connected":
            if check["parts"] > 1:
                lines.append(f"Checked by measuring: all {check['parts']} parts touch; "
                             "nothing floats.")
        elif kind == "floating":
            names = check["objects"]
            who = names[0] if len(names) == 1 else (
                ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
            )
            verb = "touches nothing" if len(names) == 1 else "touch each other and nothing else"
            line = f"{who} {verb}"
            if "nearest" in check:
                line += (
                    f": the nearest part is {check['nearest']}, {number(check['gap'])} m away. "
                    f"Moving {'it' if len(names) == 1 else 'them'} by ({triple(check['move'])}) "
                    "makes them touch."
                )
            else:
                line += "."
            lines.append(line)
        elif kind == "more_floating":
            lines.append(f"{check['groups']} more groups of parts touch nothing.")
        elif kind == "inside":
            lines.append(f"{check['object']} is entirely inside {check['container']}, so it "
                         "cannot be seen.")
        elif kind == "empty":
            lines.append(f"{check['object']} has no faces: nothing of it will show.")
        elif kind == "tiny":
            lines.append(f"{check['object']} is very small beside the rest "
                         f"({number(check['size'])} m at its largest).")
        elif kind == "too_dense":
            names = list(check.get("objects") or ())
            who = ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
            lines.append(
                f"{who} {'has' if len(names) == 1 else 'have'} more than "
                f"{int(check.get('faces') or 300_000):,} faces: only "
                f"{'its' if len(names) == 1 else 'their'} box was checked, so a part said to "
                "touch nothing may rest on it."
            )
        elif kind == "unchecked":
            lines.append(f"{check['parts']} parts: too many to check which ones touch.")
    return lines


def printed(text: str) -> str:
    """A script's own output, its start and end when it is long."""
    text = text.strip()
    if len(text) <= PRINTED:
        return text
    half = PRINTED // 2
    return f"{text[:half].rstrip()}\n... ({len(text) - PRINTED:,} characters left out) ...\n" \
           f"{text[-half:].lstrip()}"


def failure(error: Mapping[str, Any], output: str, *, unchanged: str) -> str:
    """A script's error: what it was, where, what to try, and that nothing was saved."""
    lines = [unchanged, f"{error.get('type', 'Error')}: {error.get('message', '')}".rstrip()]
    trace = list(error.get("trace") or ())
    if trace:
        lines += [f"  {entry}" for entry in trace]
    elif error.get("line"):
        lines.append(f"  line {error['line']}: {error.get('source', '')}")
    lines += list(error.get("hints") or ())
    said = printed(output)
    if said:
        lines += ["Printed before it failed:", said]
    return "\n".join(lines)


def detail_lines(detail: Mapping[str, Any]) -> list[str]:
    """One object's modifiers, materials and data, a line each."""
    lines = []
    for modifier in detail.get("modifiers") or ():
        settings = {k: v for k, v in modifier.items() if k not in {"name", "type"}}
        described = ", ".join(f"{key}={value}" for key, value in list(settings.items())[:12])
        lines.append(f"Modifier {modifier['name']} ({modifier['type'].lower()})"
                     + (f": {described}" if described else ""))
    for material in detail.get("materials") or ():
        shader = material.get("principled") or {}
        described = ", ".join(
            f"{key} {_value(value)}" for key, value in shader.items()
            if key in {"Base Color", "Metallic", "Roughness", "Alpha", "Emission Strength",
                       "Transmission Weight", "Transmission"}
        )
        images = f"; images {', '.join(material['images'])}" if material.get("images") else ""
        lines.append(
            f"Material {material['name']}" + (f": {described}" if described else "") + images
        )
    mesh = detail.get("mesh")
    if mesh:
        lines.append(
            f"Mesh data: {mesh['verts']:,} vertices, {mesh['edges']:,} edges, "
            f"{mesh['faces']:,} faces before modifiers"
            + "".join(
                f"; {label} {', '.join(mesh[key])}"
                for label, key in (("UV maps", "uv_layers"), ("vertex groups", "vertex_groups"),
                                   ("shape keys", "shape_keys"))
                if mesh.get(key)
            )
        )
    for key, label in (("light", "Light"), ("camera", "Camera"), ("action", "Animation")):
        if detail.get(key):
            values = ", ".join(f"{k} {_value(v)}" for k, v in detail[key].items())
            lines.append(f"{label}: {values}")
    if detail.get("children"):
        lines.append("Children: " + ", ".join(detail["children"][:30]))
    if detail.get("constraints"):
        lines.append("Constraints: " + ", ".join(
            f"{item['name']} ({item['type'].lower()})" for item in detail["constraints"]
        ))
    if detail.get("custom"):
        lines.append("Custom properties: " + ", ".join(
            f"{key}={value}" for key, value in list(detail["custom"].items())[:12]
        ))
    return lines


def _value(value: Any) -> str:
    if isinstance(value, float):
        return number(value)
    if isinstance(value, (list, tuple)):
        return "(" + ", ".join(_value(item) for item in value) + ")"
    return str(value)
