"""The running Blender's own API, written down: every type with its properties and
functions, and every operator with its keywords.

The core keeps it per install and searches it for `blender` action docs, so what the model
reads is the installed version's API and not a remembered one. Retrieval over Blender's
documentation cut errors per generation from 3.29 to 2.43 in LL3M (arXiv 2508.08228, their
numbers); there it was the manual of one fixed version.
"""

from __future__ import annotations

import bpy


def _property(prop) -> dict:
    entry = {"id": prop.identifier, "type": prop.type.lower()}
    if prop.description:
        entry["doc"] = prop.description
    if prop.is_readonly:
        entry["readonly"] = True
    if prop.type == "ENUM":
        entry["enum"] = [item.identifier for item in prop.enum_items][:60]
        if getattr(prop, "is_enum_flag", False):
            entry["flag"] = True
    if prop.type in {"POINTER", "COLLECTION"} and prop.fixed_type is not None:
        entry["of"] = prop.fixed_type.identifier
    if getattr(prop, "is_array", False):
        entry["length"] = prop.array_length
        default = [round(v, 5) if isinstance(v, float) else v for v in prop.default_array]
        if default:
            entry["default"] = default
    elif prop.type in {"BOOLEAN", "INT", "FLOAT", "STRING", "ENUM"}:
        default = prop.default
        if isinstance(default, float):
            default = round(default, 5)
        elif isinstance(default, (set, frozenset)):
            default = sorted(default)
        if default not in ("", None):
            entry["default"] = default
    if prop.type in {"INT", "FLOAT"} and not getattr(prop, "is_array", False):
        entry["range"] = [prop.soft_min, prop.soft_max]
    return entry


def dump() -> dict:
    types = {}
    for name in dir(bpy.types):
        cls = getattr(bpy.types, name, None)
        rna = getattr(cls, "bl_rna", None)
        if rna is None:
            continue
        own = {prop.identifier for prop in rna.properties}
        base = rna.base
        inherited = {prop.identifier for prop in base.properties} if base is not None else set()
        entry = {
            "doc": rna.description,
            "base": base.identifier if base is not None else "",
            "props": [
                _property(prop) for prop in rna.properties
                if prop.identifier in own - inherited and prop.identifier != "rna_type"
            ],
            "funcs": [
                {
                    "id": function.identifier,
                    "doc": function.description,
                    "args": [
                        parameter.identifier for parameter in function.parameters
                        if not parameter.is_output
                    ],
                }
                for function in rna.functions
            ],
        }
        types[name] = entry
    operators = {}
    for module in dir(bpy.ops):
        if module.startswith("_"):
            continue
        for name in dir(getattr(bpy.ops, module)):
            try:
                rna = getattr(getattr(bpy.ops, module), name).get_rna_type()
            except Exception:  # noqa: BLE001
                continue
            operators[f"{module}.{name}"] = {
                "name": rna.name,
                "doc": rna.description,
                "args": [
                    _property(prop) for prop in rna.properties if prop.identifier != "rna_type"
                ],
            }
    return {
        "version": bpy.app.version_string,
        "build": bpy.app.build_hash.decode("ascii", "replace"),
        "types": types,
        "operators": operators,
    }
