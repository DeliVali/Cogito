"""Models in and out of a scene, by file format.

The operators are looked up in the running Blender and given only the keywords they
really take, so a renamed option does not fail a call. Which operators exist is from the
5.3 API pages (read 2026-12-01; cogito-lab research/2026-12-01-blender/notes/
blender-itself.md, section 4): OBJ, STL, PLY, USD and Alembic are built in, glTF and FBX
export are add-ons that ship with Blender, and Collada was removed in 5.0.
"""

from __future__ import annotations

import os

import addon_utils
import bpy

from . import kit, views

#: Extension -> (import operators to try, export operators to try, add-on that has them,
#: keywords for the export).
FORMATS: dict[str, tuple[tuple[str, ...], tuple[str, ...], str, dict]] = {
    ".glb": (("import_scene.gltf",), ("export_scene.gltf",), "io_scene_gltf2",
             {"export_format": "GLB", "export_apply": True, "use_selection": True}),
    ".gltf": (("import_scene.gltf",), ("export_scene.gltf",), "io_scene_gltf2",
              {"export_format": "GLTF_SEPARATE", "export_apply": True, "use_selection": True}),
    ".fbx": (("wm.fbx_import", "import_scene.fbx"), ("export_scene.fbx",), "io_scene_fbx",
             {"use_selection": True, "use_mesh_modifiers": True}),
    ".obj": (("wm.obj_import",), ("wm.obj_export",), "",
             {"export_selected_objects": True, "apply_modifiers": True}),
    ".stl": (("wm.stl_import",), ("wm.stl_export",), "",
             {"export_selected_objects": True, "apply_modifiers": True}),
    ".ply": (("wm.ply_import",), ("wm.ply_export",), "",
             {"export_selected_objects": True, "apply_modifiers": True}),
    ".usd": (("wm.usd_import",), ("wm.usd_export",), "", {"selected_objects_only": True}),
    ".usda": (("wm.usd_import",), ("wm.usd_export",), "", {"selected_objects_only": True}),
    ".usdc": (("wm.usd_import",), ("wm.usd_export",), "", {"selected_objects_only": True}),
    ".usdz": (("wm.usd_import",), ("wm.usd_export",), "", {"selected_objects_only": True}),
    ".abc": (("wm.alembic_import",), ("wm.alembic_export",), "", {"selected": True}),
    ".dae": (("wm.collada_import",), ("wm.collada_export",), "", {"selected": True}),
    ".svg": (("import_curve.svg",), (), "io_curve_svg", {}),
}


def _operator(idname: str):
    module, _, name = idname.partition(".")
    found = getattr(getattr(bpy.ops, module, None), name, None)
    if found is None:
        return None
    try:
        found.get_rna_type()
    except Exception:  # noqa: BLE001
        # A name `bpy.ops` answers for any spelling: only a registered operator has a type.
        return None
    return found


def _find(names: tuple[str, ...], addon: str):
    for attempt in range(2):
        for name in names:
            found = _operator(name)
            if found is not None:
                return found, name
        if attempt == 0 and addon:
            try:
                addon_utils.enable(addon, default_set=False)
            except Exception:  # noqa: BLE001
                break
    return None, ""


def _call(operator, **keywords):
    """Call an operator with the keywords it has; the others are left out."""
    known = {prop.identifier for prop in operator.get_rna_type().properties}
    return operator(**{key: value for key, value in keywords.items() if key in known})


def supported() -> dict[str, list[str]]:
    """The formats this Blender can read and write."""
    reads, writes = [], []
    for suffix, (imports, exports, addon, _options) in FORMATS.items():
        if _find(imports, addon)[0] is not None:
            reads.append(suffix)
        if exports and _find(exports, addon)[0] is not None:
            writes.append(suffix)
    return {"import": reads, "export": writes}


def bring(source: str, name: str | None, scale_to: float | None, at) -> dict:
    """Import ``source``. The new objects are grouped under ``name`` when given, scaled so
    their largest side is ``scale_to`` metres, and set on the ground at ``at``."""
    suffix = os.path.splitext(source)[1].lower()
    if suffix not in FORMATS:
        return {"ok": False, "reason": "format", "formats": supported()["import"]}
    operator, used = _find(FORMATS[suffix][0], FORMATS[suffix][2])
    if operator is None:
        return {"ok": False, "reason": "format", "formats": supported()["import"]}
    before = set(bpy.data.objects.keys())
    try:
        _call(operator, filepath=source)
    except RuntimeError as exc:
        return {"ok": False, "reason": "failed", "message": str(exc).strip()}
    new = [obj for obj in bpy.data.objects if obj.name not in before]
    if not new:
        return {"ok": False, "reason": "empty"}
    try:
        return _place(new, name, scale_to, at, used)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": "failed", "message": f"{type(exc).__name__}: {exc}"}


def _free_name(name: str, own=None) -> str:
    """``name``, or the first `name.001`, `name.002`... no object but ``own`` has."""

    def free(candidate: str) -> bool:
        found = bpy.data.objects.get(candidate)
        return found is None or found == own

    if free(name):
        return name
    number = 1
    while not free(f"{name}.{number:03d}"):
        number += 1
    return f"{name}.{number:03d}"


def _place(new: list, name: str | None, scale_to, at, used: str) -> dict:
    """Name, scale and set down what an import brought in. An object already called
    ``name`` is never replaced: the import takes a free name and says so."""
    roots = [obj for obj in new if obj.parent is None or obj.parent not in new]
    top = roots[0] if len(roots) == 1 else None
    if name:
        if top is not None:
            # One root, a mesh or the empty a grouped model came back with: it is the
            # model, and takes the name when it is free.
            if top.name != name:
                top.name = _free_name(name, top)
        else:
            top = kit.group(_free_name(name), roots, at=(0, 0, 0))
    names = [obj.name for obj in new] + ([top.name] if top is not None and top not in new else [])
    box = views.extent([obj.name for obj in new])
    if box is not None and (scale_to or at is not None):
        low, high = box
        largest = float(max(high - low))
        movers = [top] if top is not None else roots
        if scale_to and largest > 1e-9:
            factor = float(scale_to) / largest
            for obj in movers:
                obj.scale = [value * factor for value in obj.scale]
                obj.location = [value * factor for value in obj.location]
            low, high = views.extent([obj.name for obj in new])
        if at is not None:
            centre = (low + high) / 2
            shift = (at[0] - centre[0], at[1] - centre[1], at[2] - low[2])
            for obj in movers:
                bpy.context.view_layer.update()
                world = obj.matrix_world.copy()
                for axis in range(3):
                    world.translation[axis] += shift[axis]
                obj.matrix_world = world
    done = {"ok": True, "operator": used, "objects": names, "root": top.name if top else ""}
    if name and top is not None and top.name != name:
        # Another object was already called that, and is left as it was.
        done["name_taken"] = name
    return done


def send(target: str, names: list[str] | None) -> dict:
    """Export the visible objects, or ``names``, to ``target``."""
    suffix = os.path.splitext(target)[1].lower()
    entry = FORMATS.get(suffix)
    if entry is None or not entry[1]:
        return {"ok": False, "reason": "format", "formats": supported()["export"]}
    operator, used = _find(entry[1], entry[2])
    if operator is None:
        return {"ok": False, "reason": "format", "formats": supported()["export"]}
    scene = bpy.context.scene
    layer = bpy.context.view_layer
    # Objects in a collection excluded from the view layer cannot be selected, so the
    # exporter would skip them: only those the view layer holds are chosen.
    layer.update()
    usable = {obj.name for obj in layer.objects if obj is not None}
    missing = [name for name in names or [] if scene.objects.get(name) is None]
    if missing:
        return {"ok": False, "reason": "missing", "missing": missing,
                "objects": [obj.name for obj in scene.objects][:60]}
    excluded = [name for name in names or [] if name not in usable]
    if excluded:
        return {"ok": False, "reason": "excluded", "excluded": excluded,
                "message": f"{', '.join(excluded)} sit in a collection excluded from the "
                           "view layer (unticked in the outliner), so they cannot be "
                           "exported; tick the collection or move them out of it"}
    wanted = views.with_children(names)
    chosen = []
    for obj in layer.objects:
        if obj is None:
            continue
        obj.select_set(False)
        if wanted is not None:
            if obj.name in wanted:
                chosen.append(obj)
        elif not obj.hide_render and obj.type not in {"CAMERA", "LIGHT"}:
            chosen.append(obj)
    if not chosen:
        return {"ok": False, "reason": "nothing"}
    selected = []
    for obj in chosen:
        try:
            obj.hide_set(False)
            obj.select_set(True)
        except RuntimeError:
            continue
        selected.append(obj)
    if not selected:
        return {"ok": False, "reason": "nothing"}
    chosen = selected
    layer.objects.active = chosen[0]
    folder = os.path.dirname(target) or "."
    there = _listing(folder)
    try:
        with bpy.context.temp_override(
            active_object=chosen[0], object=chosen[0], selected_objects=chosen
        ):
            _call(operator, filepath=target, **entry[3])
    except RuntimeError as exc:
        return {"ok": False, "reason": "failed", "message": str(exc).strip()}
    now = _listing(folder)
    name = os.path.basename(target)
    written = [target] if name in now and now[name] != there.get(name) else []
    if suffix == ".gltf" and written:
        # A separate glTF writes its buffer and textures beside it: the files this
        # export made or changed, not older ones with a like name.
        written += [
            os.path.join(folder, other) for other in sorted(now)
            if other != name and now[other] != there.get(other)
        ]
    if not written:
        return {"ok": False, "reason": "failed", "message": "the exporter wrote no file"}
    depsgraph = bpy.context.evaluated_depsgraph_get()
    triangles = 0
    for obj in chosen:
        triangles += _triangles(obj, depsgraph)
    return {
        "ok": True, "operator": used, "objects": [obj.name for obj in chosen],
        "files": [{"path": path, "bytes": os.path.getsize(path)} for path in written],
        "triangles": triangles, "open_edges": _open_edges(chosen, depsgraph),
    }


def _listing(folder: str) -> dict[str, tuple[int, int]]:
    """The files in ``folder``, with when each was written and its size."""
    found = {}
    try:
        entries = os.scandir(folder)
    except OSError:
        return found
    with entries:
        for entry in entries:
            try:
                if entry.is_file():
                    status = entry.stat()
                    found[entry.name] = (status.st_mtime_ns, status.st_size)
            except OSError:
                continue
    return found


def _triangles(obj, depsgraph) -> int:
    from . import scene as scenes

    return scenes.world_vertices(obj, depsgraph)[2]


def _open_edges(objects, depsgraph) -> int:
    """Edges that do not join exactly two faces: a mesh with any is not watertight, which
    a 3D print needs."""
    import bmesh

    total = 0
    for obj in objects:
        if obj.type != "MESH":
            continue
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            built = bmesh.new()
            built.from_mesh(mesh)
            total += sum(1 for edge in built.edges if not edge.is_manifold)
            built.free()
        finally:
            evaluated.to_mesh_clear()
    return total
