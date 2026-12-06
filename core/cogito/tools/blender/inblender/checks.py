"""What looks wrong in a scene, found by measuring: parts that touch nothing, parts
wholly inside another, parts with no faces, parts very small beside the rest.

The harness checks and the model is told. Floating and disconnected parts are the
structural failure reported most for models built by code (3DCodeBench, arXiv 2606.01057;
LL3M, 2508.08228; BlenderWorld, 2610.23986), and Procedura (2608.26238) checks each part's
connectivity before it commits it. That a touch check helps a general model build its own
object is our hypothesis, not a measured result.
"""

from __future__ import annotations

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from . import scene as scenes

#: Faces above which a part's exact surface is not built: its box stands for it.
MAX_FACES = 300_000
#: Vertices of a part tried against another part's surface.
SAMPLES = 400
#: Parts beyond this many are not checked pair by pair: the cost grows with the square.
MAX_PARTS = 400
#: How close two parts must be to count as touching, as a share of the smaller part's
#: diagonal. A choice, not a measurement: 1 mm between a 0.5 m seat and its legs.
TOLERANCE = 0.002
#: A part smaller than this share of the model's diagonal is named as very small. A floor
#: or a ground plane is left out of that diagonal.
TINY = 0.004
#: The most floating groups named one by one.
MAX_NAMED = 8
#: Pairs of edges measured between two parts, past which every other edge is taken.
MAX_EDGE_PAIRS = 4_000_000
#: Points of a part tried for whether it lies inside another.
INSIDE_POINTS = 16


class _Part:
    __slots__ = ("dense", "edges", "high", "low", "name", "sample", "see_through", "size",
                 "spread", "tree", "vertices")

    def __init__(self, name, geometry, dense: bool = False, see_through: bool = False) -> None:
        vertices = geometry.vertices
        self.name = name
        self.vertices = vertices
        self.edges = geometry.edges
        self.low = vertices.min(axis=0)
        self.high = vertices.max(axis=0)
        self.size = float(np.linalg.norm(self.high - self.low))
        step = max(1, len(vertices) // SAMPLES)
        self.sample = [Vector(point) for point in vertices[::step][:SAMPLES]]
        # Points spread over the whole part, its highest and lowest on each axis among them.
        every = max(1, len(vertices) // INSIDE_POINTS)
        picked = {*range(0, len(vertices), every)}
        for axis in range(3):
            picked.add(int(np.argmin(vertices[:, axis])))
            picked.add(int(np.argmax(vertices[:, axis])))
        self.spread = [Vector(vertices[index]) for index in sorted(picked)]
        self.tree = BVHTree.FromPolygons(
            vertices.tolist(), geometry.triangles.tolist(), all_triangles=True
        )
        self.dense = dense
        self.see_through = see_through


def _clear(material) -> bool:
    """Whether a material lets what is behind it show: glass, or less than opaque."""
    if material.diffuse_color[3] < 1.0:
        return True
    tree = material.node_tree
    if tree is None:
        return False
    for node in tree.nodes:
        if node.type in {"BSDF_GLASS", "BSDF_REFRACTION", "BSDF_TRANSPARENT"}:
            return True
        if node.type != "BSDF_PRINCIPLED":
            continue
        for names, shows in ((("Transmission Weight", "Transmission"), lambda v: v > 0.0),
                             (("Alpha",), lambda v: v < 1.0)):
            for name in names:
                socket = node.inputs.get(name)
                if socket is not None and (socket.is_linked or shows(socket.default_value)):
                    return True
    return False


def _see_through(obj) -> bool:
    return any(slot.material is not None and _clear(slot.material) for slot in obj.material_slots)


def _box_geometry(low, high):
    """A box standing for a part too dense to build."""
    (x0, y0, z0), (x1, y1, z1) = low, high
    corners = [(x0, y0, z0), (x0, y0, z1), (x0, y1, z1), (x0, y1, z0),
               (x1, y0, z0), (x1, y0, z1), (x1, y1, z1), (x1, y1, z0)]
    found = scenes.Geometry()
    found.add_box(corners, topology=True)
    return found.done()


def _parts(snapshot: dict) -> tuple[list[_Part], list[str]]:
    """The parts to check, and the names of those too dense to check but by their box."""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    found, dense = [], []
    for name, entry in snapshot["objects"].items():
        if entry["hidden"] or not entry["tris"]:
            continue
        obj = bpy.data.objects.get(name)
        if obj is None:
            continue
        if entry["faces"] > MAX_FACES:
            dense.append(name)
            found.append(_Part(name, _box_geometry(entry["min"], entry["max"]), dense=True))
            continue
        geometry = scenes.world_geometry(obj, depsgraph, topology=True)
        if geometry is None or not len(geometry.vertices) or not len(geometry.triangles):
            continue
        found.append(_Part(name, geometry, see_through=_see_through(obj)))
    return found, dense


def _boxes_apart(a: _Part, b: _Part) -> float:
    """How far apart two bounding boxes are; 0 when they overlap."""
    gaps = np.maximum(0.0, np.maximum(a.low - b.high, b.low - a.high))
    return float(np.linalg.norm(gaps))


def _tolerance(a: _Part, b: _Part) -> float:
    """How close two parts must be to touch, from the smaller of them: a floor does not
    widen it for the parts standing on it."""
    return max(1e-6, TOLERANCE * min(a.size, b.size))


def _closest(a: _Part, b: _Part, within: float | None = None):
    """The nearest pair of points found from one part's vertices to the other's surface,
    as (distance, on a, on b)."""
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


def _segments(p1, q1, p2, q2):
    """The nearest points between segments p1-q1 and p2-q2, row by row, and how far apart
    they are (Ericson, Real-Time Collision Detection, 5.1.9)."""
    d1, d2, r = q1 - p1, q2 - p2, p1 - p2
    a = np.einsum("ij,ij->i", d1, d1)
    e = np.einsum("ij,ij->i", d2, d2)
    b = np.einsum("ij,ij->i", d1, d2)
    c = np.einsum("ij,ij->i", d1, r)
    f = np.einsum("ij,ij->i", d2, r)
    tiny = 1e-18
    long_a, long_e = a > tiny, e > tiny
    safe_a, safe_e = np.where(long_a, a, 1.0), np.where(long_e, e, 1.0)
    denom = a * e - b * b
    s = np.where(denom > tiny, np.clip((b * f - c * e) / np.where(denom > tiny, denom, 1.0),
                                       0.0, 1.0), 0.0)
    t = np.where(long_e, (b * s + f) / safe_e, 0.0)
    s = np.where(t < 0.0, np.clip(-c / safe_a, 0.0, 1.0),
                 np.where(t > 1.0, np.clip((b - c) / safe_a, 0.0, 1.0), s))
    s = np.where(long_a, s, 0.0)
    t = np.clip(t, 0.0, 1.0)
    on_1 = p1 + d1 * s[:, None]
    on_2 = p2 + d2 * t[:, None]
    return np.linalg.norm(on_1 - on_2, axis=1), on_1, on_2


def _edges_near(part: _Part, low, high):
    """The ends of a part's edges whose box meets the box from ``low`` to ``high``."""
    starts = part.vertices[part.edges[:, 0]]
    ends = part.vertices[part.edges[:, 1]]
    keep = np.all(np.minimum(starts, ends) <= high, axis=1) & np.all(
        np.maximum(starts, ends) >= low, axis=1
    )
    return starts[keep], ends[keep]


def _edge_closest(a: _Part, b: _Part, within: float):
    """The nearest pair of points on two parts' edges no more than ``within`` apart, as
    (distance, on a, on b), or None. Parts that cross with no vertex near the other, as
    a slat across a support, meet here."""
    pa, qa = _edges_near(a, b.low - within, b.high + within)
    pb, qb = _edges_near(b, a.low - within, a.high + within)
    if not len(pa) or not len(pb):
        return None
    while len(pa) * len(pb) > MAX_EDGE_PAIRS:
        if len(pa) >= len(pb):
            pa, qa = pa[::2], qa[::2]
        else:
            pb, qb = pb[::2], qb[::2]
    low_b, high_b = np.minimum(pb, qb), np.maximum(pb, qb)
    best = None
    chunk = max(1, 1_000_000 // len(pb))
    for start in range(0, len(pa), chunk):
        p1, q1 = pa[start:start + chunk], qa[start:start + chunk]
        low_a = np.minimum(p1, q1)[:, None, :] - within
        high_a = np.maximum(p1, q1)[:, None, :] + within
        near = np.all(low_a <= high_b[None], axis=2) & np.all(high_a >= low_b[None], axis=2)
        i, j = np.nonzero(near)
        if not len(i):
            continue
        apart, on_a, on_b = _segments(p1[i], q1[i], pb[j], qb[j])
        k = int(np.argmin(apart))
        if apart[k] <= within and (best is None or apart[k] < best[0]):
            best = (float(apart[k]), Vector(on_a[k]), Vector(on_b[k]))
    return best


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


def _within(part: _Part, other: _Part, tolerance: float) -> bool:
    """Whether ``part`` lies wholly inside ``other``: its box in the other's, and points
    spread over all of it inside the other's surface."""
    return bool(
        np.all(part.low >= other.low - tolerance) and np.all(part.high <= other.high + tolerance)
        and all(_inside(point, other.tree) for point in part.spread)
    )


def _touch(a: _Part, b: _Part) -> bool:
    tolerance = _tolerance(a, b)
    if _boxes_apart(a, b) > tolerance:
        return False
    if a.tree.overlap(b.tree):
        return True
    if _closest(a, b, tolerance) is not None:
        return True
    if _edge_closest(a, b, tolerance) is not None:
        return True
    # A part held inside another, as a dowel in a leg, is held by it.
    return any(not outer.dense and _within(inner, outer, tolerance)
               for inner, outer in ((a, b), (b, a)))


def _nearest(part: _Part, anchor: _Part):
    """The nearest pair of points between two parts, by vertices and by edges."""
    best = _closest(part, anchor)
    if best is None:
        return None
    by_edges = _edge_closest(part, anchor, best[0])
    if by_edges is not None and by_edges[0] < best[0] - 1e-9:
        return by_edges
    return best


def _model_diagonal(parts: list[_Part]) -> float:
    """The model's diagonal, a floor or a ground plane left out: flat parts at the bottom
    of everything."""
    lowest = min(float(part.low[2]) for part in parts)
    kept = []
    for part in parts:
        size = part.high - part.low
        flat = size[2] <= 0.02 * max(size[0], size[1])
        if not (flat and part.low[2] <= lowest + TOLERANCE * part.size):
            kept.append(part)
    kept = kept or parts
    low = np.min([part.low for part in kept], axis=0)
    high = np.max([part.high for part in kept], axis=0)
    return float(np.linalg.norm(high - low))


def review(snapshot: dict, touched: list[str]) -> list[dict]:
    """What to tell the model about the scene. ``touched`` are the objects this call
    created or changed: only they are named as very small or as inside another."""
    found: list[dict] = []
    for name, entry in snapshot["objects"].items():
        if entry["type"] == "MESH" and not entry["hidden"] and not entry["faces"]:
            found.append({"kind": "empty", "object": name})
    parts, dense = _parts(snapshot)
    if not parts:
        return found
    if dense:
        found.append({"kind": "too_dense", "objects": dense, "faces": MAX_FACES})
    diagonal = _model_diagonal(parts)
    if diagonal <= 0.0:
        return found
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
            if root(first) != root(second) and _touch(parts[first], parts[second]):
                group[root(second)] = root(first)
    groups: dict[int, list[int]] = {}
    for index in range(len(parts)):
        groups.setdefault(root(index), []).append(index)
    if len(groups) == 1:
        found.append({"kind": "connected", "parts": len(parts)})
    else:
        def span(members: list[int]) -> float:
            lows = np.min([parts[i].low for i in members], axis=0)
            highs = np.max([parts[i].high for i in members], axis=0)
            return float(np.linalg.norm(highs - lows))

        def reaches_ground(members: list[int]) -> bool:
            # It meets z = 0: not all of it above, and not all of it below.
            tolerance = max(1e-6, TOLERANCE * span(members))
            return (min(float(parts[i].low[2]) for i in members) <= tolerance
                    and max(float(parts[i].high[2]) for i in members) >= -tolerance)

        def underground(members: list[int]) -> bool:
            tolerance = max(1e-6, TOLERANCE * span(members))
            return max(float(parts[i].high[2]) for i in members) < -tolerance

        # A group stands when it reaches the ground or is the largest of those that are
        # not under it.
        above = [members for members in groups.values() if not underground(members)]
        largest = max(above or list(groups.values()), key=span)
        standing = [
            members for members in groups.values()
            if members is largest or reaches_ground(members)
        ]
        anchors = [parts[i] for members in standing for i in members]
        floating = [members for members in groups.values() if members not in standing]
        for members in floating[:MAX_NAMED]:
            best = None
            for index in members:
                # The three nearest by bounding box are enough to find the nearest surface.
                for anchor in sorted(anchors, key=lambda a: _boxes_apart(parts[index], a))[:3]:
                    pair = _nearest(parts[index], anchor)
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
        if part is None or part.dense:
            continue
        size = float(np.max(part.high - part.low))
        if size < TINY * diagonal:
            found.append({"kind": "tiny", "object": name, "size": round(size, 5)})
        for other in parts:
            # A glass or a clear container shows what it holds.
            if other is part or other.dense or other.see_through:
                continue
            if _within(part, other, _tolerance(part, other)):
                found.append({"kind": "inside", "object": name, "container": other.name})
                break
    return found
