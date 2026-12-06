"""A scene as numbers: each object's kind, place, evaluated size and counts, what changed
between two readings, and one object in detail.

Sizes are of the evaluated geometry (modifiers applied) in world space, so they are what
the person sees, not what the mesh data holds.
"""

from __future__ import annotations

import hashlib
import math

import bpy
import numpy as np

#: Kinds whose evaluated geometry is a mesh.
SOLID = frozenset({"MESH", "CURVE", "SURFACE", "FONT", "META"})


def world_vertices(obj, depsgraph):
    """The object's evaluated vertices in world space as an (n, 3) array, with its face
    and triangle counts; (None, 0, 0) for an object that has no geometry."""
    if obj.type not in SOLID:
        return None, 0, 0
    evaluated = obj.evaluated_get(depsgraph)
    try:
        mesh = evaluated.to_mesh()
    except RuntimeError:
        return None, 0, 0
    if mesh is None:
        return None, 0, 0
    try:
        count = len(mesh.vertices)
        if count == 0:
            return np.zeros((0, 3)), 0, 0
        flat = np.empty(count * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", flat)
        matrix = np.array(evaluated.matrix_world, dtype=np.float64)
        world = flat.reshape(count, 3).astype(np.float64) @ matrix[:3, :3].T + matrix[:3, 3]
        mesh.calc_loop_triangles()
        return world, len(mesh.polygons), len(mesh.loop_triangles)
    finally:
        evaluated.to_mesh_clear()


def _rounded(values, digits: int = 4) -> list[float]:
    return [round(float(value), digits) + 0.0 for value in values]


def _hidden(obj) -> bool:
    if obj.hide_render:
        return True
    try:
        return bool(obj.hide_get())
    except RuntimeError:
        # Not in the view layer.
        return True


def snapshot() -> dict:
    """Every object of the scene in view, by name."""
    scene = bpy.context.scene
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    objects: dict[str, dict] = {}
    for obj in scene.objects:
        world = obj.matrix_world
        entry = {
            "type": obj.type,
            "parent": obj.parent.name if obj.parent else "",
            "collection": obj.users_collection[0].name if obj.users_collection else "",
            "hidden": _hidden(obj),
            "location": _rounded(world.translation),
            "rotation": [round(math.degrees(angle), 2) + 0.0 for angle in world.to_euler()],
            "scale": _rounded(world.to_scale()),
            "materials": [slot.material.name for slot in obj.material_slots if slot.material],
            "modifiers": [modifier.type for modifier in obj.modifiers],
            "size": [0.0, 0.0, 0.0],
            "verts": 0,
            "faces": 0,
            "tris": 0,
            "digest": "",
        }
        vertices, faces, tris = world_vertices(obj, depsgraph)
        if vertices is not None and len(vertices):
            low, high = vertices.min(axis=0), vertices.max(axis=0)
            entry.update(
                min=_rounded(low), max=_rounded(high), size=_rounded(high - low),
                verts=len(vertices), faces=faces, tris=tris,
                digest=hashlib.sha1(np.round(vertices, 5).tobytes()).hexdigest()[:12],
            )
        objects[obj.name] = entry
    return {
        "objects": objects,
        "scene": scene.name,
        "camera": scene.camera.name if scene.camera else "",
        "unit": scene.unit_settings.system,
        "unit_scale": round(scene.unit_settings.scale_length, 6),
        "engine": scene.render.engine,
        "resolution": [scene.render.resolution_x, scene.render.resolution_y],
        "frames": [scene.frame_start, scene.frame_end],
        "counts": {
            "materials": len(bpy.data.materials),
            "images": len(bpy.data.images),
            "collections": len(bpy.data.collections),
        },
    }


#: What makes an object count as changed, besides its geometry.
_COMPARED = ("type", "parent", "location", "rotation", "scale", "materials", "modifiers",
             "digest", "hidden")


def changes(before: dict, after: dict) -> dict:
    """Names created, changed and removed between two snapshots."""
    old, new = before["objects"], after["objects"]
    return {
        "created": [name for name in new if name not in old],
        "removed": [name for name in old if name not in new],
        "changed": [
            name for name in new
            if name in old and any(old[name].get(key) != new[name].get(key) for key in _COMPARED)
        ],
    }


# -- one object in detail -----------------------------------------------------------------

#: A Principled BSDF's inputs worth reading back, by the names they have had.
_SHADER_INPUTS = (
    "Base Color", "Metallic", "Roughness", "IOR", "Alpha", "Emission Color", "Emission",
    "Emission Strength", "Transmission Weight", "Transmission", "Coat Weight", "Clearcoat",
    "Subsurface Weight", "Subsurface", "Specular IOR Level", "Specular",
)


def _plain(value):
    """A property's value as JSON."""
    if isinstance(value, (bool, int, str)) or value is None:
        return value
    if isinstance(value, float):
        return round(value, 5)
    if isinstance(value, bpy.types.ID):
        return value.name
    try:
        return [_plain(item) for item in value][:16]
    except TypeError:
        return str(value)


def _properties(struct, skip=("rna_type", "name", "type")) -> dict:
    """The values of a struct's own properties that differ from their defaults."""
    found = {}
    for prop in struct.bl_rna.properties:
        name = prop.identifier
        if name in skip or prop.type in {"COLLECTION"}:
            continue
        try:
            value = getattr(struct, name)
        except (AttributeError, RuntimeError):
            continue
        if prop.type == "POINTER":
            if isinstance(value, bpy.types.ID):
                found[name] = value.name
            continue
        default = getattr(prop, "default_array", None) if getattr(prop, "is_array", False) else None
        if default is not None and len(default):
            if [round(float(a), 5) for a in value] != [round(float(b), 5) for b in default]:
                found[name] = _plain(value)
        elif hasattr(prop, "default"):
            same = (
                math.isclose(value, prop.default, rel_tol=1e-5, abs_tol=1e-7)
                if isinstance(value, float) else value == prop.default
            )
            if not same:
                found[name] = _plain(value)
    return found


def _material(material) -> dict:
    entry: dict = {"name": material.name, "users": material.users}
    tree = material.node_tree
    if tree is None:
        entry["color"] = _rounded(material.diffuse_color)
        return entry
    entry["nodes"] = sorted({node.bl_idname for node in tree.nodes})
    for node in tree.nodes:
        if node.type == "BSDF_PRINCIPLED":
            values = {}
            for name in _SHADER_INPUTS:
                socket = node.inputs.get(name)
                if socket is None or not hasattr(socket, "default_value"):
                    continue
                values[name] = "(linked)" if socket.is_linked else _plain(socket.default_value)
            entry["principled"] = values
        elif node.type == "TEX_IMAGE" and node.image is not None:
            entry.setdefault("images", []).append(node.image.filepath or node.image.name)
    return entry


def detail(name: str) -> dict | None:
    """Everything worth reading about one object, or None when there is none by that name."""
    obj = bpy.data.objects.get(name)
    if obj is None:
        return None
    found: dict = {
        "name": obj.name,
        "type": obj.type,
        "data": obj.data.name if obj.data is not None else "",
        "children": [child.name for child in obj.children],
        "collections": [collection.name for collection in obj.users_collection],
        "modifiers": [
            {"name": modifier.name, "type": modifier.type, **_properties(modifier)}
            for modifier in obj.modifiers
        ],
        "constraints": [
            {"name": constraint.name, "type": constraint.type} for constraint in obj.constraints
        ],
        "materials": [_material(slot.material) for slot in obj.material_slots if slot.material],
        # An object's own keys: `in obj` is not the same test for a Blender ID.
        "custom": {
            key: _plain(obj[key]) for key in obj.keys()  # noqa: SIM118
            if not key.startswith("_")
        },
    }
    if obj.animation_data is not None and obj.animation_data.action is not None:
        action = obj.animation_data.action
        found["action"] = {"name": action.name, "frames": _rounded(action.frame_range, 1)}
    if obj.type == "MESH":
        mesh = obj.data
        found["mesh"] = {
            "verts": len(mesh.vertices), "edges": len(mesh.edges), "faces": len(mesh.polygons),
            "uv_layers": [layer.name for layer in mesh.uv_layers],
            "vertex_groups": [group.name for group in obj.vertex_groups],
            "shape_keys": (
                [key.name for key in mesh.shape_keys.key_blocks] if mesh.shape_keys else []
            ),
            "attributes": [attribute.name for attribute in mesh.attributes
                           if not attribute.name.startswith(".")],
        }
    elif obj.type == "LIGHT":
        light = obj.data
        found["light"] = {"kind": light.type, "energy": round(light.energy, 3),
                          "color": _rounded(light.color)}
    elif obj.type == "CAMERA":
        camera = obj.data
        found["camera"] = {"kind": camera.type, "lens": round(camera.lens, 2),
                           "ortho_scale": round(camera.ortho_scale, 3)}
    return found
