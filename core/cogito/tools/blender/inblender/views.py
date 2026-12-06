"""Pictures of a scene: the fixed views (the preview the window shows, and `look`) and the
final render.

A view is drawn by the engine that needs the least from the scene: Workbench, which shows
solid shapes in their materials' colours under its own light, so a scene with no lamp and
no camera still shows. Workbench and EEVEE both need a GPU context; Cycles on the CPU is
the one engine documented to need none (Blender's manual, read 2026-12-01), so it stands in
where the others cannot draw. Each view is written as its own image; the core puts them on
one sheet and labels them.

The views are fixed, not chosen by the model: giving a model its own camera moved results
by +16.4% for one model and -16.5% for another (3DHarnessBench, arXiv 2609.06535, their
numbers).
"""

from __future__ import annotations

import math
import os

import bpy
import numpy as np
from mathutils import Vector

from . import scene as scenes

#: Each view: where the camera stands from the model's centre, and which way is up.
VIEWS = {
    "persp": ((1.0, -1.0, 0.75), (0.0, 0.0, 1.0)),
    "front": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
    "back": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    "right": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "left": ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "top": ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0)),
    "bottom": ((0.0, 0.0, -1.0), (0.0, 1.0, 0.0)),
}
#: How much of a view the model fills.
_FILL = 0.86
_BACKGROUND = (0.93, 0.93, 0.95)


def with_children(names) -> set[str] | None:
    """``names`` and every object under them: a group or an imported root stands for its
    parts. None stays None, for every visible object."""
    if names is None:
        return None
    found = set(names)
    for name in names:
        obj = bpy.data.objects.get(name)
        if obj is not None:
            found.update(child.name for child in obj.children_recursive)
    return found


def extent(names: list[str] | None = None):
    """The box around the visible shapes (or around ``names`` and their parts), as
    (low, high), or None when nothing has a shape."""
    names = with_children(names)
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    low = high = None
    for obj in bpy.context.scene.objects:
        if names is not None:
            if obj.name not in names:
                continue
        elif obj.hide_render:
            continue
        vertices = scenes.world_vertices(obj, depsgraph)[0]
        if vertices is None or not len(vertices):
            continue
        first, last = vertices.min(axis=0), vertices.max(axis=0)
        low = first if low is None else np.minimum(low, first)
        high = last if high is None else np.maximum(high, last)
    if low is None:
        return None
    return low, high


def _rotation(direction: Vector, up: Vector):
    """The rotation of a camera that looks along ``direction`` with ``up`` upwards."""
    forward = direction.normalized()
    side = forward.cross(up)
    if side.length < 1e-6:
        side = forward.cross(Vector((0.0, 1.0, 0.0)))
    side.normalize()
    above = side.cross(forward)
    from mathutils import Matrix

    return Matrix((
        (side.x, above.x, -forward.x),
        (side.y, above.y, -forward.y),
        (side.z, above.z, -forward.z),
    )).to_euler()


def _camera(view: str, low, high):
    """A camera that frames the box from one of the fixed views."""
    stand, up = VIEWS[view]
    centre = Vector((low + high) / 2)
    radius = max(float(np.linalg.norm(high - low)) / 2, 1e-4)
    data = bpy.data.cameras.new(f"cogito.view.{view}")
    obj = bpy.data.objects.new(f"cogito.view.{view}", data)
    bpy.context.scene.collection.objects.link(obj)
    away = Vector(stand).normalized()
    obj.rotation_euler = _rotation(-away, Vector(up))
    if view == "persp":
        data.type = "PERSP"
        data.lens = 50.0
        data.sensor_width = 36.0
        half = math.atan(18.0 / data.lens)
        distance = radius / math.sin(half) / _FILL
    else:
        data.type = "ORTHO"
        # The box seen from this side: its width and height across the view.
        corners = [
            Vector((x, y, z)) - centre
            for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])
        ]
        rotation = obj.rotation_euler.to_matrix().inverted()
        seen = [rotation @ corner for corner in corners]
        width = max(abs(point.x) for point in seen) * 2
        height = max(abs(point.y) for point in seen) * 2
        data.ortho_scale = max(width, height, 1e-4) / _FILL
        distance = radius * 3 + 1.0
    obj.location = centre + away * distance
    data.clip_start = max(distance / 2000.0, 1e-4)
    data.clip_end = distance + radius * 4 + 10.0
    return obj


def _png(scene, size: tuple[int, int]) -> None:
    render = scene.render
    render.resolution_x, render.resolution_y = size
    render.resolution_percentage = 100
    render.use_border = False
    # With stereoscopy on, Blender writes NAME_L and NAME_R instead of the one file.
    render.use_multiview = False
    settings = render.image_settings
    if hasattr(settings, "media_type"):
        # Since 5.0 the kind of file comes before its format.
        settings.media_type = "IMAGE"
    settings.file_format = "PNG"
    settings.color_mode = "RGB"
    settings.compression = 60


def _backdrop(scene) -> None:
    """A plain light background, and with it Cycles' only light when it stands in."""
    made = bpy.data.worlds.new("cogito.view")
    made.use_nodes = False
    made.color = _BACKGROUND
    scene.world = made


def _sync_colours() -> None:
    """Workbench draws a material's viewport colour, which a script that only set the
    shader's Base Color left white: copy one to the other."""
    for material in bpy.data.materials:
        tree = material.node_tree
        if tree is None:
            continue
        for node in tree.nodes:
            if node.type == "BSDF_PRINCIPLED":
                socket = node.inputs.get("Base Color")
                if socket is not None and not socket.is_linked:
                    value = socket.default_value
                    material.diffuse_color = (value[0], value[1], value[2], 1.0)
                break


def _workbench(scene) -> None:
    scene.render.engine = "BLENDER_WORKBENCH"
    shading = scene.display.shading
    shading.light = "STUDIO"
    shading.color_type = "MATERIAL"
    shading.show_cavity = True
    shading.show_object_outline = True
    shading.show_shadows = False
    scene.display.render_aa = "FXAA"
    scene.render.film_transparent = False
    _sync_colours()


def _cycles(scene, samples: int) -> None:
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    scene.cycles.use_denoising = False
    scene.cycles.max_bounces = 2
    scene.render.film_transparent = False


def _eevee(scene, samples: int) -> None:
    names = {item.identifier for item in
             bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items}
    # The engine was BLENDER_EEVEE_NEXT from 4.2 to 4.5 and BLENDER_EEVEE before and after.
    scene.render.engine = "BLENDER_EEVEE" if "BLENDER_EEVEE" in names else "BLENDER_EEVEE_NEXT"
    if hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = samples


def _stamp(path: str):
    try:
        status = os.stat(path)
    except OSError:
        return None
    return status.st_mtime_ns, status.st_size


def _draw(scene, path: str) -> bool:
    """Render to ``path``. Only a file this render wrote counts: one left there by an
    earlier render does not."""
    before = _stamp(path)
    scene.render.filepath = path
    try:
        bpy.ops.render.render(write_still=True)
    except RuntimeError:
        return False
    after = _stamp(path)
    return after is not None and after != before and after[1] > 0


def tiles(out_dir: str, views: list[str], names: list[str] | None, size: int,
          engine: str = "workbench") -> dict:
    """Draw each of ``views`` to its own PNG in ``out_dir``. Returns what was drawn, by
    which engine, and the box that was framed; nothing when the scene has no shape."""
    box = extent(names)
    if box is None:
        return {"tiles": [], "engine": "", "reason": "nothing with a shape is visible"}
    low, high = box
    scene = bpy.context.scene
    _png(scene, (size, size))
    scene.view_settings.view_transform = "Standard"
    _backdrop(scene)
    shown = with_children(names)
    if shown is not None:
        # Only the parts asked for are drawn, with what is under them.
        for obj in scene.objects:
            if obj.name not in shown:
                obj.hide_render = True
    engines = [engine] if engine == "cycles" else [engine, "cycles"]
    drawn: list[dict] = []
    used = ""
    for candidate in engines:
        if candidate == "workbench":
            _workbench(scene)
        elif candidate == "eevee":
            _eevee(scene, 16)
        else:
            _cycles(scene, 12)
        drawn = []
        for view in views:
            scene.camera = _camera(view, low, high)
            path = os.path.join(out_dir, f"view-{view}.png")
            if not _draw(scene, path):
                drawn = []
                break
            drawn.append({"view": view, "path": path})
        if drawn:
            used = candidate
            break
    return {
        "tiles": drawn, "engine": used, "size": size,
        "low": [round(float(value), 4) for value in low],
        "high": [round(float(value), 4) for value in high],
        "reason": "" if drawn else "no engine could draw here",
    }


def final(path: str, engine: str, samples: int | None, width: int, height: int,
          camera: str | None) -> dict:
    """The scene's own render to ``path``: its camera, lights and materials. A scene with
    no camera gets a three-quarter one for this picture, and one with no light gets a
    plain sky, and the result says so; neither is saved."""
    scene = bpy.context.scene
    notes: list[str] = []
    chosen = bpy.data.objects.get(camera) if camera else scene.camera
    if camera and (chosen is None or chosen.type != "CAMERA"):
        cameras = [obj.name for obj in scene.objects if obj.type == "CAMERA"]
        return {"ok": False, "reason": f"no camera is called {camera!r}", "cameras": cameras}
    if chosen is None:
        box = extent(None)
        if box is None:
            return {"ok": False, "reason": "nothing with a shape is visible"}
        chosen = _camera("persp", *box)
        notes.append("no_camera")
    scene.camera = chosen
    lights = [obj for obj in scene.objects if obj.type == "LIGHT" and not obj.hide_render]
    world = scene.world
    emitting = any(
        node.type == "EMISSION" or (
            node.type == "BSDF_PRINCIPLED"
            and (strength := node.inputs.get("Emission Strength")) is not None
            and not strength.is_linked and strength.default_value > 0
            and (glow := node.inputs.get("Emission Color") or node.inputs.get("Emission"))
            is not None and max(glow.default_value[:3]) > 0
        )
        for material in bpy.data.materials if material.node_tree is not None
        for node in material.node_tree.nodes
    )
    if not lights and not emitting and (world is None or _unlit(world)):
        sky = bpy.data.worlds.new("cogito.sky")
        sky.use_nodes = False
        sky.color = (0.75, 0.78, 0.82)
        scene.world = sky
        notes.append("no_light")
    _png(scene, (width, height))
    used = ""
    for candidate in ([engine] if engine == "cycles" else [engine, "cycles"]):
        if candidate == "cycles":
            _cycles_final(scene, samples or 96)
        else:
            _eevee(scene, samples or 64)
        if _draw(scene, path):
            used = candidate
            break
    if not used:
        return {"ok": False, "reason": "no engine could render here"}
    return {
        "ok": True, "engine": used, "notes": notes, "camera": chosen.name,
        "size": [width, height], "path": path,
    }


#: A world dimmer than this lights nothing one can see by. Blender's own new scene has a
#: grey of 0.05, which renders as black.
_DIM = 0.1


def _unlit(world) -> bool:
    """Whether a world gives no light worth the name: a black, dim or zero-strength
    background. One whose colour or strength comes from other nodes is taken as lit."""
    tree = world.node_tree
    if tree is None:
        return max(world.color) < _DIM
    for node in tree.nodes:
        if node.type == "BACKGROUND":
            color, strength = node.inputs[0], node.inputs[1]
            if color.is_linked or strength.is_linked:
                return False
            return strength.default_value * max(color.default_value[:3]) < _DIM
    return False


def _cycles_final(scene, samples: int) -> None:
    scene.render.engine = "CYCLES"
    scene.cycles.samples = samples
    scene.cycles.device = "CPU"
    if hasattr(scene.cycles, "use_denoising"):
        scene.cycles.use_denoising = True
