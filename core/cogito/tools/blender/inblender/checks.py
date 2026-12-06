"""What looks wrong in a scene, found by measuring: parts that touch nothing, parts
wholly inside another, parts with no faces, parts very small beside the rest.

The harness checks and the model is told. Floating and disconnected parts are the
structural failure reported most for models built by code (3DCodeBench, arXiv 2606.01057;
LL3M, 2508.08228; BlenderWorld, 2610.23986), and Procedura (2608.26238) checks each part's
connectivity before it commits it. That a touch check helps a general model build its own
object is our hypothesis, not a measured result.
"""

from __future__ import annotations

import bmesh
import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from . import scene as scenes

#: Faces above which a part's exact surface is not built; it is left out of the checks.
MAX_FACES = 300_000
#: Vertices of a part tried against another part's surface.
SAMPLES = 400
#: Parts beyond this many are not checked pair by pair: the cost grows with the square.
MAX_PARTS = 400
#: How close two parts must be to count as touching, as a share of the model's diagonal.
#: A choice, not a measurement: 2 mm on a 1 m chair.
TOLERANCE = 0.002
#: A part smaller than this share of the model's diagonal is named as very small.
TINY = 0.004
#: The most floating groups named one by one.
MAX_NAMED = 8


class _Part:
    __slots__ = ("high", "low", "name", "sample", "tree")

    def __init__(self, name, vertices, tree) -> None:
        self.name = name
        self.low = vertices.min(axis=0)
        self.high = vertices.max(axis=0)
        step = max(1, len(vertices) // SAMPLES)
        self.sample = [Vector(point) for point in vertices[::step][:SAMPLES]]
        self.tree = tree


def _tree(obj, depsgraph):
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        built = bmesh.new()
        try:
            built.from_mesh(mesh)
            built.transform(evaluated.matrix_world)
            return BVHTree.FromBMesh(built) if built.faces else None
        finally:
            built.free()
    finally:
        evaluated.to_mesh_clear()


def _parts(snapshot: dict) -> list[_Part]:
    depsgraph = bpy.context.evaluated_depsgraph_get()
    found = []
    for name, entry in snapshot["objects"].items():
        if entry["hidden"] or not entry["tris"] or entry["faces"] > MAX_FACES:
            continue
        obj = bpy.data.objects.get(name)
        if obj is None:
            continue
        vertices, _faces, _tris = scenes.world_vertices(obj, depsgraph)
        tree = _tree(obj, depsgraph)
        if vertices is None or not len(vertices) or tree is None:
            continue
        found.append(_Part(name, vertices, tree))
    return found


def _boxes_apart(a: _Part, b: _Part) -> float:
    """How far apart two bounding boxes are; 0 when they overlap."""
    gaps = np.maximum(0.0, np.maximum(a.low - b.high, b.low - a.high))
    return float(np.linalg.norm(gaps))


def _closest(a: _Part, b: _Part, within: float | None = None):
    """The nearest pair of points found between two parts, as (distance, on a, on b)."""
    best = None
    for near, far, flipped in ((a, b, False), (b, a, True)):
        for point in near.sample:
            hit = (
                far.tree.find_nearest(point) if within is None
                else far.tree.find_nearest(point, within)
            )
            if hit[0] is None:
                continue
            if best is None or hit[3] < best[0]:
                best = (hit[3], hit[0], point) if flipped else (hit[3], point, hit[0])
                if within is not None:
                    return best
    return best


def _touch(a: _Part, b: _Part, tolerance: float) -> bool:
    if _boxes_apart(a, b) > tolerance:
        return False
    if a.tree.overlap(b.tree):
        return True
    return _closest(a, b, tolerance) is not None


def _inside(point: Vector, tree) -> bool:
    """Whether ``point`` is inside a closed surface: a ray from it crosses an odd number
    of faces."""
    direction = Vector((1.0, 0.0031, 0.0017)).normalized()
    origin, crossings = point.copy(), 0
    for _ in range(128):
        location = tree.ray_cast(origin, direction)[0]
        if location is None:
            break
        crossings += 1
        origin = location + direction * 1e-6
    return crossings % 2 == 1


def review(snapshot: dict, touched: list[str]) -> list[dict]:
    """What to tell the model about the scene. ``touched`` are the objects this call
    created or changed: only they are named as very small or as inside another."""
    found: list[dict] = []
    for name, entry in snapshot["objects"].items():
        if entry["type"] == "MESH" and not entry["hidden"] and not entry["faces"]:
            found.append({"kind": "empty", "object": name})
    parts = _parts(snapshot)
    if not parts:
        return found
    low = np.min([part.low for part in parts], axis=0)
    high = np.max([part.high for part in parts], axis=0)
    diagonal = float(np.linalg.norm(high - low))
    if diagonal <= 0.0:
        return found
    tolerance = max(1e-6, TOLERANCE * diagonal)
    if len(parts) > MAX_PARTS:
        found.append({"kind": "unchecked", "parts": len(parts)})
        return found
    # Groups of parts that touch one another.
    group = list(range(len(parts)))

    def root(index: int) -> int:
        while group[index] != index:
            group[index] = group[group[index]]
            index = group[index]
        return index

    for first in range(len(parts)):
        for second in range(first + 1, len(parts)):
            if root(first) != root(second) and _touch(parts[first], parts[second], tolerance):
                group[root(second)] = root(first)
    groups: dict[int, list[int]] = {}
    for index in range(len(parts)):
        groups.setdefault(root(index), []).append(index)
    if len(groups) == 1:
        found.append({"kind": "connected", "parts": len(parts)})
    else:
        # A group stands when it reaches the ground (z = 0) or is the largest of all.
        def span(members: list[int]) -> float:
            lows = np.min([parts[i].low for i in members], axis=0)
            highs = np.max([parts[i].high for i in members], axis=0)
            return float(np.linalg.norm(highs - lows))

        largest = max(groups.values(), key=span)
        standing = [
            members for members in groups.values()
            if members is largest
            or min(parts[i].low[2] for i in members) <= tolerance
        ]
        anchors = [parts[i] for members in standing for i in members]
        floating = [members for members in groups.values() if members not in standing]
        for members in floating[:MAX_NAMED]:
            best = None
            for index in members:
                # The three nearest by bounding box are enough to find the nearest surface.
                for anchor in sorted(anchors, key=lambda a: _boxes_apart(parts[index], a))[:3]:
                    pair = _closest(parts[index], anchor)
                    if pair is not None and (best is None or pair[0] < best[0]):
                        best = (*pair, anchor.name)
            entry = {"kind": "floating", "objects": [parts[i].name for i in members]}
            if best is not None:
                entry.update(
                    nearest=best[3], gap=round(best[0], 4),
                    move=[round(float(value), 4) + 0.0 for value in (best[2] - best[1])],
                )
            found.append(entry)
        if len(floating) > MAX_NAMED:
            found.append({"kind": "more_floating", "groups": len(floating) - MAX_NAMED})
    by_name = {part.name: part for part in parts}
    for name in touched:
        part = by_name.get(name)
        if part is None:
            continue
        size = float(np.max(part.high - part.low))
        if size < TINY * diagonal:
            found.append({"kind": "tiny", "object": name, "size": round(size, 5)})
        for other in parts:
            if other is part:
                continue
            if np.all(part.low >= other.low - tolerance) and np.all(
                part.high <= other.high + tolerance
            ) and all(_inside(point, other.tree) for point in part.sample[:12]):
                found.append({"kind": "inside", "object": name, "container": other.name})
                break
    return found
