"""`kit`: the helpers a script calls, in metres and degrees.

A script may use all of `bpy`; these are the common steps written once against the
installed Blender, so a script does not depend on which version's names the model
remembers. A helper layer with bounding-box queries and placement helpers took a model
4.25 rounds per object against 6.08 with raw Blender scripting (aDSL, arXiv 2608.17975,
their numbers).

Rules every helper follows:
- sizes and positions are in metres, angles in degrees;
- `at` is where the centre of the new object goes; for `mesh`, `lathe`, `extrude` and
  `tube`, which take coordinates of their own, it is where their (0, 0, 0) goes;
- a helper that creates `name` replaces an object already called that, so a script can
  be sent again with corrected numbers;
- the new object is returned.

The first line of each docstring is what `blender` action docs shows the model.
"""

from __future__ import annotations

import math
import sys

import bmesh
import bpy
from mathutils import Matrix, Vector

from . import scene as _scenes

_AXES = {"x": 0, "y": 1, "z": 2}


# -- objects ------------------------------------------------------------------------------


def _collection():
    return bpy.context.collection or bpy.context.scene.collection


def _replace(name: str, copies: bool = False) -> None:
    old = bpy.data.objects.get(name)
    if old is None:
        return
    if copies:
        # Parts a copy of a group brought along go with it.
        for child in _family(old)[1:]:
            if child.get("_kit_copy"):
                _remove(child)
    _remove(old)


def _remove(obj) -> None:
    """Remove an object and its data when nothing else uses it. Its children stay where
    they are: without this they would jump back to where they were when parented."""
    bpy.context.view_layer.update()
    children = [(child, child.matrix_world.copy()) for child in obj.children]
    data = obj.data
    bpy.data.objects.remove(obj, do_unlink=True)
    for child, where in children:
        child.parent = None
        child.matrix_world = where
    if data is not None and data.users == 0:
        bpy.data.batch_remove([data])


def _family(obj) -> list:
    """`obj` and everything parented under it, each after its parent."""
    found, index = [obj], 0
    while index < len(found):
        found.extend(found[index].children)
        index += 1
    return found


#: The script running now, and the default names its copies took.
_RUN: dict = {"script": None, "named": set()}


def _fresh(base: str) -> str:
    """A name for a copy the script did not name: `base`, then `base.001` and on, so that
    copies made in one script do not replace each other, and the same script sent again
    replaces what it made the time before."""
    frame = sys._getframe(1)
    while frame is not None and frame.f_globals is globals():
        frame = frame.f_back
    script = frame.f_globals if frame is not None else None
    if script is not _RUN["script"]:
        _RUN["script"], _RUN["named"] = script, set()
    named = _RUN["named"]
    name, count = base, 0
    while name in named:
        count += 1
        name = f"{base}.{count:03d}"
    named.add(name)
    return name


def _place(obj, at, rot):
    obj.location = Vector(at)
    obj.rotation_mode = "XYZ"
    obj.rotation_euler = [math.radians(angle) for angle in rot]
    return obj


def _mesh_object(name: str, built, at=(0, 0, 0), rot=(0, 0, 0)):
    """A new mesh object from a bmesh, which is freed."""
    _replace(name)
    mesh = bpy.data.meshes.new(name)
    bmesh.ops.recalc_face_normals(built, faces=built.faces)
    built.to_mesh(mesh)
    built.free()
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    _collection().objects.link(obj)
    return _place(obj, at, rot)


def _turn(built, axis: str) -> None:
    """Turn geometry made along Z to lie along ``axis``."""
    turns = {"x": (90, "Y"), "y": (-90, "X")}
    if axis in turns:
        angle, about = turns[axis]
        bmesh.ops.rotate(
            built, verts=built.verts, matrix=Matrix.Rotation(math.radians(angle), 3, about)
        )
    elif axis != "z":
        raise ValueError(f'axis is "x", "y" or "z", not {axis!r}')


def get(name: str):
    """The object called `name`; an error names the closest objects there are."""
    obj = bpy.data.objects.get(name)
    if obj is None:
        import difflib

        close = difflib.get_close_matches(name, list(bpy.data.objects.keys()), n=6, cutoff=0.4)
        listed = ", ".join(close or list(bpy.data.objects.keys())[:20]) or "none"
        raise KeyError(f"no object is called {name!r}. Objects there are: {listed}")
    return obj


def _as_object(value):
    return get(value) if isinstance(value, str) else value


def _as_objects(values) -> list:
    if isinstance(values, (str, bpy.types.Object)):
        values = [values]
    return [_as_object(value) for value in values]


# -- primitives ---------------------------------------------------------------------------


def box(name, size=(1, 1, 1), at=(0, 0, 0), rot=(0, 0, 0)):
    """A box `size` = (x, y, z) metres with its centre at `at`."""
    built = bmesh.new()
    bmesh.ops.create_cube(built, size=1.0)
    bmesh.ops.scale(built, vec=Vector(size), verts=built.verts)
    return _mesh_object(name, built, at, rot)


def cylinder(name, radius=0.5, height=1.0, at=(0, 0, 0), rot=(0, 0, 0), axis="z", segments=32):
    """A cylinder along `axis` ("x", "y" or "z"), its centre at `at`."""
    return cone(name, radius, height, at, rot, top_radius=radius, axis=axis, segments=segments)


def cone(name, radius=0.5, height=1.0, at=(0, 0, 0), rot=(0, 0, 0), top_radius=0.0, axis="z",
         segments=32):
    """A cone or a tapered cylinder (`top_radius`) along `axis`, its centre at `at`."""
    built = bmesh.new()
    bmesh.ops.create_cone(
        built, cap_ends=True, cap_tris=False, segments=int(segments),
        radius1=float(radius), radius2=float(top_radius), depth=float(height),
    )
    _turn(built, axis)
    return _mesh_object(name, built, at, rot)


def sphere(name, radius=0.5, at=(0, 0, 0), segments=32):
    """A sphere, its centre at `at`."""
    built = bmesh.new()
    bmesh.ops.create_uvsphere(
        built, u_segments=int(segments), v_segments=max(3, int(segments) // 2),
        radius=float(radius),
    )
    obj = _mesh_object(name, built, at)
    smooth(obj, angle=180)
    return obj


def torus(name, radius=0.5, tube=0.1, at=(0, 0, 0), rot=(0, 0, 0), segments=48, tube_segments=16):
    """A ring lying flat (around Z): `radius` to the tube's centre, `tube` its thickness."""
    built = bmesh.new()
    rings = []
    for i in range(int(segments)):
        around = 2 * math.pi * i / int(segments)
        ring = []
        for j in range(int(tube_segments)):
            about = 2 * math.pi * j / int(tube_segments)
            reach = radius + tube * math.cos(about)
            ring.append(built.verts.new(
                (reach * math.cos(around), reach * math.sin(around), tube * math.sin(about))
            ))
        rings.append(ring)
    for i, ring in enumerate(rings):
        following = rings[(i + 1) % len(rings)]
        for j in range(len(ring)):
            k = (j + 1) % len(ring)
            built.faces.new((ring[j], following[j], following[k], ring[k]))
    obj = _mesh_object(name, built, at, rot)
    smooth(obj, angle=180)
    return obj


def plane(name, size=(1, 1), at=(0, 0, 0), rot=(0, 0, 0)):
    """A flat rectangle `size` = (x, y), facing up."""
    half_x, half_y = size[0] / 2, size[1] / 2
    return mesh(
        name,
        [(-half_x, -half_y, 0), (half_x, -half_y, 0), (half_x, half_y, 0), (-half_x, half_y, 0)],
        [(0, 1, 2, 3)], at, rot,
    )


def mesh(name, vertices, faces, at=(0, 0, 0), rot=(0, 0, 0)):
    """A mesh from `vertices` [(x, y, z)] and `faces` [(i, j, k, ...)]; `at` is where the
    vertices' own (0, 0, 0) goes. An index written twice in a row, as in (0, 1, 2, 2), is
    read once; the same face twice is made once."""
    built = bmesh.new()
    made = [built.verts.new(tuple(vertex)) for vertex in vertices]
    for position, face in enumerate(faces):
        indices = [int(index) for index in face]
        # A repeated corner next to itself, the end meeting the start included.
        corners = [i for k, i in enumerate(indices) if k == 0 or i != indices[k - 1]]
        while len(corners) > 1 and corners[0] == corners[-1]:
            corners.pop()
        written = tuple(face)
        if len(corners) < 3 or len(set(corners)) != len(corners):
            built.free()
            raise ValueError(
                f"face {position} {written} needs at least three different vertices, "
                "each once"
            )
        if any(not 0 <= i < len(made) for i in corners):
            built.free()
            raise ValueError(
                f"face {position} {written} names a vertex that is not there: there are "
                f"{len(made)} (0 to {len(made) - 1})"
            )
        verts = [made[i] for i in corners]
        if built.faces.get(verts) is not None:
            # The same face twice.
            continue
        try:
            built.faces.new(verts)
        except ValueError as error:
            built.free()
            raise ValueError(f"face {position} {written} cannot be made: {error}") from None
    return _mesh_object(name, built, at, rot)


def lathe(name, profile, at=(0, 0, 0), rot=(0, 0, 0), segments=32):
    """A shape turned around Z from `profile` [(radius, z)], bottom to top: vases, bottles,
    wheels, columns, bowls. A radius of 0 closes that end to a point. `at` is where the
    profile's axis at z = 0 goes, not the shape's centre."""
    points = [(max(0.0, float(radius)), float(height)) for radius, height in profile]
    if len(points) < 2:
        raise ValueError("profile needs at least two (radius, z) points")
    count = int(segments)
    built = bmesh.new()
    rings: list[list] = []
    for radius, height in points:
        if radius <= 1e-9:
            rings.append([built.verts.new((0.0, 0.0, height))])
        else:
            rings.append([
                built.verts.new((radius * math.cos(2 * math.pi * i / count),
                                 radius * math.sin(2 * math.pi * i / count), height))
                for i in range(count)
            ])
    for lower, upper in zip(rings, rings[1:], strict=False):
        for i in range(count):
            j = (i + 1) % count
            if len(lower) == 1 and len(upper) == 1:
                break
            if len(lower) == 1:
                built.faces.new((lower[0], upper[j], upper[i]))
            elif len(upper) == 1:
                built.faces.new((lower[i], lower[j], upper[0]))
            else:
                built.faces.new((lower[i], lower[j], upper[j], upper[i]))
    # An end that is not a point is closed flat, so the shape is solid.
    for ring in (rings[0], rings[-1]):
        if len(ring) > 1:
            built.faces.new(ring)
    obj = _mesh_object(name, built, at, rot)
    smooth(obj, angle=40)
    return obj


def extrude(name, outline, height=1.0, at=(0, 0, 0), rot=(0, 0, 0)):
    """A flat `outline` [(x, y)] raised to `height` along Z: plates, brackets, floor
    plans, letters. `at` is where the outline's own (0, 0), at half height, goes."""
    points = [(float(x), float(y)) for x, y in outline]
    if len(points) < 3:
        raise ValueError("outline needs at least three (x, y) points")
    half = float(height) / 2
    built = bmesh.new()
    bottom = [built.verts.new((x, y, -half)) for x, y in points]
    top = [built.verts.new((x, y, half)) for x, y in points]
    built.faces.new(bottom)
    built.faces.new(top)
    for i in range(len(points)):
        j = (i + 1) % len(points)
        built.faces.new((bottom[i], bottom[j], top[j], top[i]))
    return _mesh_object(name, built, at, rot)


def tube(name, path, radius=0.02, at=(0, 0, 0), smooth_path=True, segments=12):
    """A round tube along `path` [(x, y, z)]: handles, pipes, cables, frames. `at` is
    added to the path's points; it is not the tube's centre."""
    points = [Vector(point) for point in path]
    if len(points) < 2:
        raise ValueError("path needs at least two (x, y, z) points")
    _replace(name)
    curve = bpy.data.curves.new(f"{name}.path", "CURVE")
    curve.dimensions = "3D"
    curve.bevel_depth = float(radius)
    curve.bevel_resolution = max(1, int(segments) // 4)
    curve.use_fill_caps = True
    if smooth_path and len(points) > 2:
        spline = curve.splines.new("BEZIER")
        spline.bezier_points.add(len(points) - 1)
        for bezier, point in zip(spline.bezier_points, points, strict=True):
            bezier.co = point
            bezier.handle_left_type = bezier.handle_right_type = "AUTO"
    else:
        spline = curve.splines.new("POLY")
        spline.points.add(len(points) - 1)
        for poly, point in zip(spline.points, points, strict=True):
            poly.co = (*point, 1.0)
    return _meshed(name, curve, at)


def text(name, text, size=0.2, depth=0.02, at=(0, 0, 0), rot=(90, 0, 0)):
    """Letters `size` high and `depth` thick, standing up and facing -Y by default."""
    _replace(name)
    curve = bpy.data.curves.new(f"{name}.text", "FONT")
    curve.body = str(text)
    curve.size = float(size)
    curve.extrude = float(depth) / 2
    curve.align_x = "CENTER"
    curve.align_y = "CENTER"
    return _meshed(name, curve, at, rot)


def _meshed(name, curve, at, rot=(0, 0, 0)):
    """A curve or text made into a mesh object, so every other helper works on it."""
    holder = bpy.data.objects.new(f"{name}.curve", curve)
    _collection().objects.link(holder)
    bpy.context.view_layer.update()
    evaluated = holder.evaluated_get(bpy.context.evaluated_depsgraph_get())
    made = bpy.data.meshes.new_from_object(evaluated)
    made.name = name
    bpy.data.objects.remove(holder, do_unlink=True)
    bpy.data.curves.remove(curve)
    obj = bpy.data.objects.new(name, made)
    _collection().objects.link(obj)
    _place(obj, at, rot)
    smooth(obj, angle=40)
    return obj


def empty(name, at=(0, 0, 0)):
    """An empty: a point with no shape, to parent parts to."""
    _replace(name)
    obj = bpy.data.objects.new(name, None)
    _collection().objects.link(obj)
    return _place(obj, at, (0, 0, 0))


# -- measuring and placing ----------------------------------------------------------------


class Bounds:
    """A box around one or more objects, in world metres: `min`, `max`, `size`, `center`
    as (x, y, z), and `top`/`bottom` as z."""

    def __init__(self, low, high) -> None:
        self.min = tuple(round(float(value), 6) for value in low)
        self.max = tuple(round(float(value), 6) for value in high)
        self.size = tuple(round(high[i] - low[i], 6) for i in range(3))
        self.center = tuple(round((high[i] + low[i]) / 2, 6) for i in range(3))
        self.top = self.max[2]
        self.bottom = self.min[2]

    def __repr__(self) -> str:
        return f"Bounds(min={self.min}, max={self.max}, size={self.size})"


def _box(obj, depsgraph):
    """The world box of an object, as (low, high). One with no shape of its own, as a
    group's empty, has its parts' box; the object's origin when none has a shape."""
    low, high = None, None
    own = _scenes.world_vertices(obj, depsgraph)[0]
    has_shape = own is not None and len(own)
    for part in (obj,) if has_shape else _family(obj):
        vertices = own if part is obj else _scenes.world_vertices(part, depsgraph)[0]
        if vertices is None or not len(vertices):
            continue
        first, last = vertices.min(axis=0), vertices.max(axis=0)
        low = first if low is None else [min(a, b) for a, b in zip(low, first, strict=True)]
        high = last if high is None else [max(a, b) for a, b in zip(high, last, strict=True)]
    if low is None:
        point = obj.matrix_world.translation
        return Vector(point), Vector(point)
    return Vector(low), Vector(high)


def bounds(objects) -> Bounds:
    """The box around an object, or around several: `.min .max .size .center .top .bottom`.
    A group's box (an empty with parts under it) is its parts' box."""
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    low, high = None, None
    for obj in _as_objects(objects):
        first, last = _box(obj, depsgraph)
        low = first if low is None else Vector(min(a, b) for a, b in zip(low, first, strict=True))
        high = last if high is None else Vector(max(a, b) for a, b in zip(high, last, strict=True))
    if low is None:
        raise ValueError("bounds needs at least one object")
    return Bounds(low, high)


def _shift(obj, axis: int, amount: float) -> None:
    """Move an object in world space, whatever it is parented to."""
    bpy.context.view_layer.update()
    world = obj.matrix_world.copy()
    world.translation[axis] += amount
    obj.matrix_world = world


def place(obj, on="ground", side="+z", gap=0.0):
    """Move `obj` along one axis until it rests against a side of `on` (an object, or
    "ground" for z = 0): side "+z" is on top of it, "-z" under it, "+x" at its +x face, and
    so on. The other two axes do not change. A group moves with all its parts."""
    obj = _as_object(obj)
    if side not in {"+x", "-x", "+y", "-y", "+z", "-z"}:
        raise ValueError('side is one of "+x", "-x", "+y", "-y", "+z", "-z"')
    axis = _AXES[side[1]]
    mine = bounds(obj)
    if isinstance(on, str) and on == "ground":
        if side == "+z":
            _shift(obj, 2, gap - mine.min[2])
        elif side == "-z":
            _shift(obj, 2, -gap - mine.max[2])
        else:
            raise ValueError('"ground" is z = 0: use side "+z" (on it) or "-z" (under it)')
        return obj
    theirs = bounds(_as_object(on))
    if side[0] == "+":
        _shift(obj, axis, theirs.max[axis] + gap - mine.min[axis])
    else:
        _shift(obj, axis, theirs.min[axis] - gap - mine.max[axis])
    return obj


def align(obj, to, x=None, y=None, z=None):
    """Line `obj` up with `to` on the axes given: "min", "center" or "max" puts that part
    of `obj`'s box at the same part of `to`'s. `align(leg, seat, x="min", y="min")`."""
    obj = _as_object(obj)
    theirs = bounds(_as_object(to))
    for axis, mode in ((0, x), (1, y), (2, z)):
        if mode is None:
            continue
        if mode not in {"min", "center", "max"}:
            raise ValueError('x, y and z are "min", "center", "max" or None')
        mine = bounds(obj)
        _shift(obj, axis, getattr(theirs, mode)[axis] - getattr(mine, mode)[axis])
    return obj


def move(obj, by=(0, 0, 0)):
    """Move `obj` by (x, y, z) metres."""
    obj = _as_object(obj)
    for axis in range(3):
        if by[axis]:
            _shift(obj, axis, float(by[axis]))
    return obj


def rotate(obj, rot=(0, 0, 0)):
    """Set `obj`'s rotation to (x, y, z) degrees."""
    obj = _as_object(obj)
    # A quaternion or another order would leave these angles unread.
    obj.rotation_mode = "XYZ"
    obj.rotation_euler = [math.radians(angle) for angle in rot]
    return obj


def _factors(box: Bounds, size) -> list[float]:
    return [
        (float(size[i]) / box.size[i]) if size[i] and box.size[i] > 1e-9 else 1.0
        for i in range(3)
    ]


def _turned_or_scaled(obj) -> bool:
    matrix = obj.matrix_world.to_3x3()
    return any(abs(matrix[i][j] - (1.0 if i == j else 0.0)) > 1e-6
               for i in range(3) for j in range(3))


def _modifiers_change_box(obj) -> bool:
    """Whether the modifiers make the object's box differ from its mesh's own."""
    if not isinstance(obj.data, bpy.types.Mesh) or not len(obj.data.vertices):
        return bool(obj.modifiers)
    bpy.context.view_layer.update()
    world = obj.matrix_world
    points = [world @ vertex.co for vertex in obj.data.vertices]
    low = [min(point[i] for point in points) for i in range(3)]
    high = [max(point[i] for point in points) for i in range(3)]
    box = bounds(obj)
    return any(abs(low[i] - box.min[i]) > 1e-5 or abs(high[i] - box.max[i]) > 1e-5
               for i in range(3))


def resize(obj, size):
    """Give `obj` this (x, y, z) size in metres along the world's axes; a 0 keeps that
    axis as it is. Its rotation and scale are baked into its mesh, and its modifiers too
    when they change its size (an array, a solidify) or it is turned or scaled. A group
    (an empty with parts under it) is scaled as a whole: its scale changes, about its
    box's centre."""
    obj = _as_object(obj)
    if obj.children and _scenes.world_geometry(
        obj, bpy.context.evaluated_depsgraph_get()
    ) is None:
        box = bounds(obj)
        about = Vector(box.center)
        scale = Matrix.Diagonal((*_factors(box, size), 1.0))
        obj.matrix_world = (
            Matrix.Translation(about) @ scale @ Matrix.Translation(-about) @ obj.matrix_world
        )
        return obj
    if obj.modifiers and (_turned_or_scaled(obj) or _modifiers_change_box(obj)):
        # Measured and scaled on the same geometry, which the modifiers make.
        _bake_modifiers(obj)
    # Baked first, so the mesh lies along the world's axes and is scaled along them.
    apply(obj, modifiers=False)
    box = bounds(obj)
    factors = _factors(box, size)
    if isinstance(obj.data, bpy.types.Mesh):
        about = Vector(box.center) - obj.matrix_world.translation
        scale = Matrix.Diagonal((*factors, 1.0))
        obj.data.transform(Matrix.Translation(about) @ scale @ Matrix.Translation(-about))
        obj.data.update()
    else:
        obj.scale = [obj.scale[i] * factors[i] for i in range(3)]
    return obj


# -- changing shapes ----------------------------------------------------------------------


def activate(obj):
    """Make `obj` the active, only selected object, for an operator that needs one."""
    obj = _as_object(obj)
    for other in bpy.context.view_layer.objects:
        other.select_set(False)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    return obj


def smooth(obj, angle=30):
    """Smooth shading; edges sharper than `angle` degrees stay sharp."""
    obj = _as_object(obj)
    data = obj.data
    if not isinstance(data, bpy.types.Mesh) or not len(data.polygons):
        return obj
    data.polygons.foreach_set("use_smooth", [True] * len(data.polygons))
    if hasattr(data, "set_sharp_from_angle"):
        data.set_sharp_from_angle(angle=math.radians(float(angle)))
    elif hasattr(data, "use_auto_smooth"):
        data.use_auto_smooth = True
        data.auto_smooth_angle = math.radians(float(angle))
    data.update()
    return obj


def _metres(obj) -> float:
    """How many of the object's own units make a metre: a modifier counts in them. An
    object scaled unevenly takes the mean of its scale."""
    bpy.context.view_layer.update()
    scale = [abs(value) for value in obj.matrix_world.to_scale()]
    mean = sum(scale) / 3
    return 1.0 / mean if mean > 1e-12 else 1.0


def bevel(obj, width=0.01, segments=2, angle=30):
    """Round the edges sharper than `angle` degrees by `width` metres (a modifier)."""
    obj = _as_object(obj)
    modifier = obj.modifiers.new("Bevel", "BEVEL")
    modifier.width = float(width) * _metres(obj)
    modifier.segments = int(segments)
    modifier.limit_method = "ANGLE"
    modifier.angle_limit = math.radians(float(angle))
    return obj


def subdivide(obj, levels=2):
    """Smooth the whole shape by subdividing it `levels` times (a modifier)."""
    obj = _as_object(obj)
    modifier = obj.modifiers.new("Subdivision", "SUBSURF")
    modifier.levels = modifier.render_levels = int(levels)
    return smooth(obj, angle=180)


def solidify(obj, thickness=0.01):
    """Give a surface `thickness` metres (a modifier)."""
    obj = _as_object(obj)
    modifier = obj.modifiers.new("Solidify", "SOLIDIFY")
    modifier.thickness = float(thickness) * _metres(obj)
    return obj


def array(obj, count=2, offset=(1, 0, 0)):
    """`count` copies in a row, each `offset` (x, y, z) metres from the last along the
    world's axes (a modifier)."""
    obj = _as_object(obj)
    bpy.context.view_layer.update()
    turn = obj.matrix_world.to_3x3()
    # An array counts in the object's own axes and units.
    local = turn.inverted() @ Vector(offset) if abs(turn.determinant()) > 1e-12 else Vector(offset)
    modifier = obj.modifiers.new("Array", "ARRAY")
    modifier.count = int(count)
    modifier.use_relative_offset = False
    modifier.use_constant_offset = True
    modifier.constant_offset_displace = local
    return obj


def boolean(obj, cutter, operation="difference", keep_cutter=False):
    """Cut `cutter` out of `obj` ("difference"), join them ("union") or keep what they
    share ("intersect"). The result is `obj`; `cutter` is removed unless `keep_cutter`."""
    obj, cutter = _as_object(obj), _as_object(cutter)
    kinds = {"difference": "DIFFERENCE", "union": "UNION", "intersect": "INTERSECT"}
    if operation not in kinds:
        raise ValueError('operation is "difference", "union" or "intersect"')
    bpy.context.view_layer.update()
    # Blender applies a modifier that is not first as if it were: the ones before it are
    # baked first, so the cut is made in what they make.
    _bake_modifiers(obj)
    modifier = obj.modifiers.new("Boolean", "BOOLEAN")
    modifier.operation = kinds[operation]
    modifier.object = cutter
    modifier.solver = "EXACT"
    _apply_modifier(obj, modifier.name)
    if keep_cutter:
        cutter.hide_render = True
        cutter.hide_set(True)
    else:
        _remove(cutter)
    return obj


def _apply_modifier(obj, name: str) -> None:
    """Bake one modifier into the mesh, the others staying as they are."""
    activate(obj)
    with bpy.context.temp_override(object=obj, active_object=obj, selected_objects=[obj]):
        bpy.ops.object.modifier_apply(modifier=name)


def _bake_modifiers(obj) -> None:
    """Bake all of `obj`'s modifiers, in their order, into a mesh of its own."""
    if not obj.modifiers or not isinstance(obj.data, bpy.types.Mesh):
        return
    bpy.context.view_layer.update()
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    baked = bpy.data.meshes.new_from_object(evaluated)
    old = obj.data
    obj.modifiers.clear()
    baked.name = old.name
    obj.data = baked
    if old.users == 0:
        bpy.data.meshes.remove(old)


def apply(obj, modifiers=True):
    """Bake `obj`'s rotation and scale (and its modifiers) into its mesh; it and its
    children stay where they are. A mesh other objects share is copied first, so they do
    not change."""
    obj = _as_object(obj)
    bpy.context.view_layer.update()
    children = [(child, child.matrix_world.copy()) for child in obj.children]
    if modifiers:
        _bake_modifiers(obj)
    if isinstance(obj.data, bpy.types.Mesh) and obj.data.users > 1:
        obj.data = obj.data.copy()
    world = obj.matrix_world.copy()
    origin = world.translation.copy()
    if isinstance(obj.data, bpy.types.Mesh):
        obj.data.transform(Matrix.Translation(-origin) @ world)
        obj.data.update()
        obj.matrix_world = Matrix.Translation(origin)
        if children:
            # The parent's rotation and scale are gone: each child is put back.
            bpy.context.view_layer.update()
            for child, where in children:
                child.matrix_world = where
    return obj


def mirror(obj, axis="x", about=(0, 0, 0), name=None):
    """A mirrored copy of `obj` across the plane through `about` that faces `axis`:
    `mirror(leg, "x")` makes the leg on the other side. Returns the copy, with the
    object's modifiers baked into it. A group is mirrored with all its parts. Without
    `name`, each copy gets a name of its own (`Leg.mirror`, `Leg.mirror.001`)."""
    obj = _as_object(obj)
    if axis not in _AXES:
        raise ValueError('axis is "x", "y" or "z"')
    bpy.context.view_layer.update()
    copy = duplicate(obj, name or _fresh(f"{obj.name}.mirror"))
    flip = Matrix.Identity(4)
    flip[_AXES[axis]][_AXES[axis]] = -1.0
    centre = Matrix.Translation(Vector(about))
    copy.matrix_world = centre @ flip @ centre.inverted() @ obj.matrix_world
    # A mirrored matrix turns the faces inside out: bake it, with what the modifiers
    # make (an array's copies are mirrored too), and turn the faces back. Parents first,
    # since baking one puts its parts back where they were.
    for part in _family(copy):
        bpy.context.view_layer.update()
        if not isinstance(part.data, bpy.types.Mesh):
            continue
        inverted = part.matrix_world.determinant() < 0
        apply(part, modifiers=True)
        if inverted:
            part.data.flip_normals()
    return copy


def duplicate(obj, name=None, at=None):
    """A copy of `obj` with its own mesh, called `name`, at `at` if given. A group is
    copied with all its parts. Without `name`, each copy gets a name of its own
    (`Leg.copy`, `Leg.copy.001`)."""
    obj = _as_object(obj)
    if name is None:
        name = _fresh(f"{obj.name}.copy")
    _replace(name, copies=True)
    copies = {}
    for part in _family(obj):
        made = part.copy()
        if part.data is not None:
            made.data = part.data.copy()
        if part is not obj:
            made["_kit_copy"] = True
            made.parent = copies[part.parent]
            # Setting the parent clears the inverse the original was parented with.
            made.matrix_parent_inverse = part.matrix_parent_inverse.copy()
        _collection().objects.link(made)
        copies[part] = made
    copy = copies[obj]
    copy.name = name
    if at is not None:
        copy.location = Vector(at)
    return copy


def join(objects, name=None):
    """Make several objects one, called `name` (or the first one's name)."""
    parts = _as_objects(objects)
    if not parts:
        raise ValueError("join needs at least one object")
    for part in parts:
        if part.modifiers:
            apply(part)
    first = parts[0]
    if len(parts) > 1:
        activate(first)
        for part in parts:
            part.select_set(True)
        with bpy.context.temp_override(
            object=first, active_object=first, selected_objects=parts,
            selected_editable_objects=parts,
        ):
            bpy.ops.object.join()
    if name and first.name != name:
        _replace(name)
        first.name = name
    return first


def delete(objects):
    """Remove one object or several. What is parented under one stays where it is."""
    for obj in _as_objects(objects):
        _replace(obj.name)


def group(name, objects, at=None):
    """Parent `objects` to a new empty called `name`, so they move as one. `bounds`,
    `place`, `align`, `resize`, `duplicate` and `mirror` on the group act on all of it."""
    parts = _as_objects(objects)
    bpy.context.view_layer.update()
    parent = empty(name, at if at is not None else bounds(parts).center)
    bpy.context.view_layer.update()
    for part in parts:
        world = part.matrix_world.copy()
        part.parent = parent
        part.matrix_parent_inverse = parent.matrix_world.inverted()
        part.matrix_world = world
    return parent


def clear():
    """Remove every object of the scene, for a fresh start."""
    for obj in list(bpy.context.scene.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for collection in (bpy.data.meshes, bpy.data.curves, bpy.data.lights, bpy.data.cameras):
        for block in list(collection):
            if block.users == 0:
                collection.remove(block)


# -- materials, lights, camera ------------------------------------------------------------


def _linear(channel: float) -> float:
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def _rgba(value) -> tuple[float, float, float, float]:
    """A colour as Blender wants it: "#RRGGBB" (as seen on screen, made linear) or
    (r, g, b) from 0 to 1 (taken as it is)."""
    if isinstance(value, str):
        digits = value.strip().lstrip("#")
        if len(digits) == 3:
            digits = "".join(ch * 2 for ch in digits)
        if len(digits) not in (6, 8):
            raise ValueError(f'a colour is "#RRGGBB" or (r, g, b), not {value!r}')
        channels = [int(digits[i:i + 2], 16) / 255 for i in range(0, len(digits), 2)]
        alpha = channels[3] if len(channels) == 4 else 1.0
        return (*(_linear(channel) for channel in channels[:3]), alpha)
    values = [float(channel) for channel in value]
    if len(values) == 3:
        values.append(1.0)
    if len(values) != 4:
        raise ValueError(f'a colour is "#RRGGBB" or (r, g, b), not {value!r}')
    return tuple(values)


def _socket(node, names, value) -> None:
    for name in names:
        socket = node.inputs.get(name)
        if socket is not None:
            socket.default_value = value
            return


def material(name, color="#808080", metallic=0.0, roughness=0.5, emission=None,
             emission_strength=1.0, alpha=1.0, transmission=0.0, to=None):
    """A material called `name` (made, or changed if it exists): `color` "#RRGGBB" or
    (r, g, b); `emission` a colour that glows; `transmission` 1 for glass. `to`: the
    objects to put it on."""
    made = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    if made.node_tree is None:
        made.use_nodes = True
    rgba = _rgba(color)
    rgba = (rgba[0], rgba[1], rgba[2], 1.0)
    made.diffuse_color = (rgba[0], rgba[1], rgba[2], float(alpha))
    made.metallic = float(metallic)
    made.roughness = float(roughness)
    shader = next((node for node in made.node_tree.nodes if node.type == "BSDF_PRINCIPLED"), None)
    if shader is None:
        shader = made.node_tree.nodes.new("ShaderNodeBsdfPrincipled")
        output = next(
            (node for node in made.node_tree.nodes if node.type == "OUTPUT_MATERIAL"), None
        ) or made.node_tree.nodes.new("ShaderNodeOutputMaterial")
        made.node_tree.links.new(shader.outputs[0], output.inputs[0])
    _socket(shader, ("Base Color",), rgba)
    _socket(shader, ("Metallic",), float(metallic))
    _socket(shader, ("Roughness",), float(roughness))
    _socket(shader, ("Alpha",), float(alpha))
    _socket(shader, ("Transmission Weight", "Transmission"), float(transmission))
    if emission is not None:
        glow = _rgba(emission)
        _socket(shader, ("Emission Color", "Emission"), (glow[0], glow[1], glow[2], 1.0))
        _socket(shader, ("Emission Strength",), float(emission_strength))
    if alpha < 1.0:
        if hasattr(made, "surface_render_method"):
            made.surface_render_method = "BLENDED"
        elif hasattr(made, "blend_method"):
            made.blend_method = "BLEND"
    if to is not None:
        paint(to, made)
    return made


def paint(objects, material):
    """Put `material` (a material or its name) on one object or several."""
    if isinstance(material, str):
        found = bpy.data.materials.get(material)
        if found is None:
            raise KeyError(f"no material is called {material!r}: make it with kit.material")
        material = found
    for obj in _as_objects(objects):
        slots = getattr(obj.data, "materials", None)
        if slots is None:
            continue
        slots.clear()
        slots.append(material)
    return material


def look_at(obj, target):
    """Turn a camera or a light to face `target` (an object or a point)."""
    obj = _as_object(obj)
    bpy.context.view_layer.update()
    if isinstance(target, (str, bpy.types.Object)):
        target = bounds(target).center
    direction = Vector(target) - obj.matrix_world.translation
    if direction.length > 1e-9:
        obj.rotation_mode = "XYZ"
        obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return obj


def light(name, kind="point", at=(2, -2, 3), energy=None, color="#FFFFFF", target=None, size=1.0):
    """A light: `kind` "point", "sun", "area" or "spot". `energy` is watts (a sun's is
    its strength, about 3); `target` is what it faces."""
    kinds = {"point": "POINT", "sun": "SUN", "area": "AREA", "spot": "SPOT"}
    if kind not in kinds:
        raise ValueError('kind is "point", "sun", "area" or "spot"')
    _replace(name)
    data = bpy.data.lights.new(name, kinds[kind])
    usual = {"sun": 3.0, "area": 400.0}.get(kind, 800.0)
    data.energy = float(energy) if energy is not None else usual
    data.color = _rgba(color)[:3]
    if kind == "area":
        data.size = float(size)
    obj = bpy.data.objects.new(name, data)
    _collection().objects.link(obj)
    obj.location = Vector(at)
    if target is not None:
        look_at(obj, target)
    return obj


def camera(name="Camera", at=(3, -3, 2), target=(0, 0, 0), lens=50):
    """A camera at `at` facing `target` (an object or a point); it becomes the scene's."""
    _replace(name)
    data = bpy.data.cameras.new(name)
    data.lens = float(lens)
    obj = bpy.data.objects.new(name, data)
    _collection().objects.link(obj)
    obj.location = Vector(at)
    look_at(obj, target)
    bpy.context.scene.camera = obj
    return obj


def world(color="#404040", strength=1.0):
    """The background and the light it gives: `color` and `strength`."""
    scene = bpy.context.scene
    if scene.world is None:
        scene.world = bpy.data.worlds.new("World")
    made = scene.world
    if made.node_tree is None:
        made.use_nodes = True
    background = next((node for node in made.node_tree.nodes if node.type == "BACKGROUND"), None)
    rgba = _rgba(color)
    if background is not None:
        background.inputs[0].default_value = (rgba[0], rgba[1], rgba[2], 1.0)
        background.inputs[1].default_value = float(strength)
    made.color = rgba[:3]
    return made
