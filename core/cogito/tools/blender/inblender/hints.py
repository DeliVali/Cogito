"""What an error should say next: the names that exist in this Blender.

Most scripts a model writes for Blender fail on a name from another version: about 90% of
the failures 3DCodeBench saw were Blender 5.0 API mismatches, and up to two retries with
the traceback took the share of scripts that run from about 0.70 to 0.97 (arXiv
2606.01057, their numbers). So an error is answered
from the running Blender, not from a list: the closest real attributes of that object,
the real keys of that collection, the real keywords of that operator. A short table adds
what replaced a name that was removed without leaving a close relative; each row names
the release notes it came from (developer.blender.org/docs/release_notes/, read
2026-12-01) and the lab checks every row against the installed version.
"""

from __future__ import annotations

import ast
import difflib
import inspect
import re
import traceback

import bpy

#: Removed names, by the attribute or key that was asked for: what to do now, and where it
#: was read. Only names a close-match search cannot recover.
REMOVED: dict[str, tuple[str, str]] = {
    "use_auto_smooth": (
        "`use_auto_smooth` was removed in Blender 4.1: a mesh now always keeps its sharp "
        "edges. For smooth shading that keeps edges above an angle sharp, call "
        "`kit.smooth(obj, angle=30)`.",
        "4.1/python_api",
    ),
    "auto_smooth_angle": (
        "`auto_smooth_angle` was removed in Blender 4.1 with `use_auto_smooth`. Call "
        "`kit.smooth(obj, angle=30)`.",
        "4.1/python_api",
    ),
    "node_tree": (
        "A scene has no `node_tree` since Blender 5.0: the compositor's tree is "
        "`scene.compositing_node_group`, made with "
        "`bpy.data.node_groups.new(name, 'CompositorNodeTree')`. (A material and a world "
        "still have `node_tree`.)",
        "5.0/python_api",
    ),
    "use_bloom": (
        "EEVEE's `use_bloom` was removed in Blender 4.3. Glow is a Glare node in the "
        "compositor now; a render needs no bloom setting.",
        "4.3/python_api",
    ),
    "use_ssr": (
        "EEVEE's `use_ssr` was removed in Blender 4.3. Reflections are "
        "`scene.eevee.use_raytracing`.",
        "4.3/python_api",
    ),
    "use_gtao": (
        "EEVEE's `use_gtao` was removed in Blender 5.0; ambient occlusion needs no switch.",
        "5.0/python_api",
    ),
    "use_soft_shadows": (
        "EEVEE's `use_soft_shadows` was removed in Blender 4.3; shadows need no switch.",
        "4.3/python_api",
    ),
    "calc_normals": (
        "`calc_normals()` is gone: a mesh's normals are always up to date. Remove the call.",
        "checked against the installed Blender",
    ),
}

#: Rows of REMOVED that hold for one owner only, by the type the error names: a modifier
#: or an object with no `node_tree` has nothing to do with the compositor.
REMOVED_FROM: dict[str, str] = {"node_tree": "Scene"}

#: Operators that moved or went, by `module.name`.
MOVED_OPERATORS: dict[str, tuple[str, str]] = {
    "export_mesh.stl": ("Use `bpy.ops.wm.stl_export(filepath=...)`, or the blender tool's "
                        "action export.", "4.1/pipeline_assets_io"),
    "import_mesh.stl": ("Use `bpy.ops.wm.stl_import(filepath=...)`, or the blender tool's "
                        "action import.", "4.1/pipeline_assets_io"),
    "export_mesh.ply": ("Use `bpy.ops.wm.ply_export(filepath=...)`, or action export.",
                        "4.0/python_api"),
    "import_mesh.ply": ("Use `bpy.ops.wm.ply_import(filepath=...)`, or action import.",
                        "4.0/python_api"),
    "export_scene.obj": ("Use `bpy.ops.wm.obj_export(filepath=...)`, or action export.",
                         "checked against the installed Blender"),
    "import_scene.obj": ("Use `bpy.ops.wm.obj_import(filepath=...)`, or action import.",
                         "checked against the installed Blender"),
    "wm.collada_export": ("Collada was removed in Blender 5.0. Export glTF (.glb) or FBX "
                          "with the blender tool's action export.", "5.0/pipeline_io"),
    "wm.collada_import": ("Collada was removed in Blender 5.0; convert the file to glTF, "
                          "FBX or OBJ with another program first.", "5.0/pipeline_io"),
}

_POLL = (
    "This operator needs something this call does not have. There is no window here, and "
    "most operators act on the active, selected object in a given mode. Make the object "
    "active first with `kit.activate(obj)`, or change the data directly "
    "(`obj.modifiers.new(...)`, `obj.data`, a `kit` helper) instead of calling an operator."
)
_NONE = (
    "`{expr}` is None here. In this run nothing is active or selected unless the script "
    "made it so: keep the object a creating call returns (`obj = kit.box(...)`), look one "
    "up with `bpy.data.objects[name]`, or call `kit.activate(obj)`."
)
#: The same two in the person's window, where their selection and mode are in effect.
_POLL_LIVE = (
    "This operator needs something it does not have now. It runs in the person's window "
    "and acts on their active, selected object, in the mode they were in (the tool puts "
    "the window in Object Mode first). Make the object active first with "
    "`kit.activate(obj)`, or change the data directly (`obj.modifiers.new(...)`, "
    "`obj.data`, a `kit` helper) instead of calling an operator."
)
_NONE_LIVE = (
    "`{expr}` is None here: in the person's window nothing of that kind is active or "
    "selected now. Keep the object a creating call returns (`obj = kit.box(...)`), look "
    "one up with `bpy.data.objects[name]`, or call `kit.activate(obj)`."
)


def _close(wanted: str, names, limit: int = 6) -> list[str]:
    names = [name for name in names if isinstance(name, str) and not name.startswith("_")]
    found = difflib.get_close_matches(wanted, names, n=limit, cutoff=0.55)
    lowered = wanted.lower()
    for name in names:
        if len(found) >= limit:
            break
        if name not in found and (lowered in name.lower() or name.lower() in lowered):
            found.append(name)
    return found


def _names_of(value) -> list[str]:
    """The attributes an object really has: its RNA properties and functions first."""
    names: list[str] = []
    rna = getattr(value, "bl_rna", None)
    if rna is not None:
        names += [prop.identifier for prop in rna.properties if prop.identifier != "rna_type"]
        names += [function.identifier for function in rna.functions]
    names += [name for name in dir(value) if not name.startswith("_")]
    return list(dict.fromkeys(names))


def _statement(script: str, line: int) -> ast.AST | None:
    """The innermost statement of ``script`` that covers ``line``."""
    try:
        tree = ast.parse(script)
    except SyntaxError:
        return None
    best = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.stmt):
            continue
        last = node.end_lineno or node.lineno
        if node.lineno <= line <= last and (
            best is None or last - node.lineno <= (best.end_lineno or best.lineno) - best.lineno
        ):
            best = node
    return best


def _plain_chain(node: ast.AST) -> bool:
    """Whether evaluating ``node`` only reads names, attributes and constant keys."""
    if isinstance(node, (ast.Name, ast.Constant)):
        return True
    if isinstance(node, ast.Attribute):
        return _plain_chain(node.value)
    if isinstance(node, ast.Subscript):
        return _plain_chain(node.value) and isinstance(node.slice, ast.Constant)
    return False


def _value(node: ast.AST, frame):
    """What ``node`` is in ``frame``, or a marker when it cannot be read safely."""
    if not _plain_chain(node):
        return _UNREAD
    try:
        code = compile(ast.Expression(body=node), "<hint>", "eval")
        return eval(code, frame.f_globals, frame.f_locals)  # noqa: S307
    except Exception:  # noqa: BLE001
        return _UNREAD


_UNREAD = object()


def _operator(node: ast.AST) -> str:
    """`mesh.primitive_cube_add` for a call of `bpy.ops.mesh.primitive_cube_add`."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name) and node.id == "bpy" and parts and parts[-1] == "ops":
        return ".".join(reversed(parts[:-1]))
    return ""


def _operator_keywords(idname: str) -> list[str]:
    module, _, name = idname.partition(".")
    try:
        rna = getattr(getattr(bpy.ops, module), name).get_rna_type()
    except Exception:  # noqa: BLE001
        return []
    return [prop.identifier for prop in rna.properties if prop.identifier != "rna_type"]


def _all_operators() -> list[str]:
    found = []
    for module in dir(bpy.ops):
        if module.startswith("_"):
            continue
        found += [f"{module}.{name}" for name in dir(getattr(bpy.ops, module))]
    return found


def _for_attribute(exc, statement, frame, none: str = _NONE) -> list[str]:
    message = str(exc)
    hints: list[str] = []
    missing = re.search(r"has no attribute '(\w+)'", message)
    calling = re.search(r'Calling operator "bpy\.ops\.([\w.]+)" error, could not be found', message)
    if calling:
        idname = calling.group(1)
        if idname in MOVED_OPERATORS:
            hints.append(f"`bpy.ops.{idname}` does not exist in this Blender. "
                         f"{MOVED_OPERATORS[idname][0]}")
        close = _close(idname, _all_operators())
        tail = idname.rpartition(".")[2]
        close += [name for name in _all_operators()
                  if name.rpartition(".")[2] == tail and name not in close]
        if close:
            hints.append("Operators with a close name: "
                         + ", ".join(f"bpy.ops.{name}" for name in close[:8]) + ".")
        return hints
    if not missing:
        return hints
    name = missing.group(1)
    if "'NoneType' object" in message:
        if statement is not None and frame is not None:
            for node in ast.walk(statement):
                if (
                    isinstance(node, ast.Attribute) and node.attr == name
                    and _value(node.value, frame) is None
                ):
                    hints.append(none.format(expr=ast.unparse(node.value)))
                    break
        return hints or [none.format(expr="The object before `." + name + "`")]
    kind = re.search(r"'(\w+)' object has no attribute", message)
    if name in REMOVED and (
        name not in REMOVED_FROM or (kind is not None and kind.group(1) == REMOVED_FROM[name])
    ):
        hints.append(REMOVED[name][0])
    owners = []
    if statement is not None and frame is not None:
        for node in ast.walk(statement):
            if isinstance(node, ast.Attribute) and node.attr == name:
                value = _value(node.value, frame)
                if value is not _UNREAD:
                    owners.append((ast.unparse(node.value), value))
    if not owners:
        cls = getattr(bpy.types, kind.group(1), None) if kind else None
        if cls is not None:
            owners.append((kind.group(1), cls))
    for label, value in owners[:1]:
        names = _names_of(value)
        close = _close(name, names)
        if close:
            hints.append(f"`{label}` has no `{name}` in Blender {bpy.app.version_string}. "
                         f"Closest names it does have: {', '.join(close)}.")
        elif names:
            hints.append(f"`{label}` has no `{name}` in Blender {bpy.app.version_string}. "
                         f"It has: {', '.join(names[:40])}.")
    return hints


def _for_key(exc, statement, frame) -> list[str]:
    if statement is None or frame is None:
        return []
    hints = []
    for node in ast.walk(statement):
        if not isinstance(node, ast.Subscript) or not isinstance(node.slice, ast.Constant):
            continue
        wanted = node.slice.value
        owner = _value(node.value, frame)
        if owner is _UNREAD:
            continue
        label = ast.unparse(node.value)
        try:
            size = len(owner)
        except Exception:  # noqa: BLE001
            size = None
        if isinstance(wanted, int) and not isinstance(wanted, bool):
            # A number is a position, whatever names the items have or lack.
            if size is not None and not -size <= wanted < size:
                hints.append(f"`{label}` has {size} items, so index {wanted} is out of range"
                             + (f" (0 to {size - 1})." if size else "."))
            continue
        try:
            keys = list(owner.keys())
        except Exception:  # noqa: BLE001
            continue
        if wanted in keys:
            continue
        if isinstance(owner, bpy.types.bpy_struct):
            # `obj["width"]` reads a custom property, not one of Blender's own.
            close = _close(str(wanted), _names_of(owner))
            have = (f"Its custom properties: {', '.join(repr(key) for key in keys[:20])}."
                    if keys else "It has no custom properties.")
            hints.append(
                f"`{label}` has no custom property {wanted!r}. {have}"
                + (f" Blender's own properties are attributes: {', '.join(close)}."
                   if close else "")
            )
            continue
        if size == 0:
            hints.append(f"`{label}` is empty: there is nothing named {wanted!r} in it.")
        elif not keys and size:
            hints.append(f"`{label}` has {size} items, and they have no names: take one by "
                         f"its position, 0 to {size - 1}.")
        elif isinstance(wanted, str):
            close = _close(wanted, keys)
            rest = [key for key in keys if key not in close]
            listed = ", ".join(repr(key) for key in (close + rest)[:40])
            more = f" (and {len(keys) - 40} more)" if len(keys) > 40 else ""
            hints.append(f"`{label}` has no {wanted!r} in Blender {bpy.app.version_string}. "
                         f"It has: {listed}{more}.")
    return hints[:2]


def _for_type(exc, statement, frame, kit) -> list[str]:
    message = str(exc)
    hints: list[str] = []
    keyword = re.search(r'keyword "(\w+)" unrecognized', message)
    if keyword and statement is not None:
        for node in ast.walk(statement):
            if isinstance(node, ast.Call) and (idname := _operator(node.func)):
                keywords = _operator_keywords(idname)
                if keywords and keyword.group(1) not in keywords:
                    close = _close(keyword.group(1), keywords, 4)
                    hints.append(
                        f"`bpy.ops.{idname}` has no `{keyword.group(1)}` in Blender "
                        f"{bpy.app.version_string}."
                        + (f" Closest: {', '.join(close)}." if close else "")
                        + f" It takes: {', '.join(keywords[:40])}."
                    )
    unexpected = re.search(r"(\w+)\(\) got an unexpected keyword argument '(\w+)'", message)
    if unexpected and kit is not None and callable(getattr(kit, unexpected.group(1), None)):
        function = getattr(kit, unexpected.group(1))
        hints.append(f"`kit.{unexpected.group(1)}{inspect.signature(function)}`")
    hints += _for_value(exc)
    if "Element-wise multiplication" in message or (
        "unsupported operand" in message and "Matrix" in message
    ):
        hints.append("Multiply matrices and vectors with `@`, not `*`.")
    return hints


def _for_value(exc) -> list[str]:
    message = str(exc)
    if "should contain 4 items, not 3" in message or "must be 4, not 3" in message:
        return ["A colour here has four values: (red, green, blue, 1.0)."]
    return []


def explain(exc: BaseException, script: str, name: str, kit=None, live: bool = False) -> dict:
    """An error raised by the script, as the result file carries it: its type and message,
    the script line it surfaced on, a short trace, and what to try. ``live`` when it ran in
    the person's window, whose selection and mode are in effect."""
    frames = [
        (frame, line) for frame, line in traceback.walk_tb(exc.__traceback__)
        if frame.f_code.co_filename == name
    ]
    lines = script.splitlines()
    frame, line = frames[-1] if frames else (None, 0)
    if isinstance(exc, SyntaxError) and exc.filename == name:
        line = exc.lineno or 0
    statement = _statement(script, line) if line else None
    hints: list[str] = []
    try:
        if isinstance(exc, AttributeError):
            hints = _for_attribute(exc, statement, frame, _NONE_LIVE if live else _NONE)
        elif isinstance(exc, (KeyError, IndexError)):
            hints = _for_key(exc, statement, frame)
        elif isinstance(exc, TypeError):
            hints = _for_type(exc, statement, frame, kit)
        elif isinstance(exc, ValueError):
            hints = _for_value(exc)
        elif isinstance(exc, RuntimeError) and ".poll()" in str(exc):
            # "poll() failed, context is incorrect", or what the operator itself says is
            # missing ("Context missing active object").
            hints = [_POLL_LIVE if live else _POLL]
        elif isinstance(exc, NameError):
            missing = re.search(r"name '(\w+)' is not defined", str(exc))
            if missing and kit is not None and hasattr(kit, missing.group(1)):
                hints = [f"`{missing.group(1)}` is a helper of `kit`: call it as "
                         f"`kit.{missing.group(1)}(...)`."]
            elif missing and missing.group(1) in {"C", "D"}:
                hints = ["`C` and `D` exist only in Blender's console: write `bpy.context` "
                         "and `bpy.data`."]
        elif isinstance(exc, ModuleNotFoundError):
            hints = ["Blender's Python has only its own modules (bpy, bmesh, mathutils, "
                     "numpy and the standard library); nothing can be installed here."]
    except Exception:  # noqa: BLE001
        # A hint is a help, never a second failure.
        hints = []
    trace = [
        f"line {number}: {lines[number - 1].strip()}"
        for _frame, number in frames if 0 < number <= len(lines)
    ]
    message = str(exc)
    if isinstance(exc, SyntaxError):
        message = exc.msg or message
    return {
        "type": type(exc).__name__,
        "message": message.strip(),
        "line": line,
        "source": lines[line - 1].strip() if 0 < line <= len(lines) else "",
        "trace": trace[-6:],
        "hints": hints,
    }
