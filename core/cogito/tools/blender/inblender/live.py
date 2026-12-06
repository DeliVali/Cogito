"""Live mode: the person's Blender window as the place the model works.

The tool starts Blender with this running in it. The core leaves jobs in a folder and this
picks them up from a timer, on Blender's own thread, which is where `bpy` may be used:
`mcp-for-blender` and Blender Lab's server run the model's code the same way (their
source, read 2026-12-01). Their open reports name what goes wrong there, and each has an
answer here:

- An operator finds no window in a timer: every job runs under a context with the window,
  its screen and its 3D viewport, so operators work as they do when the person clicks.
- A script that fails leaves the scene half changed: the scene is put back by Blender's
  own undo, and a script that ends is one undo step the person can take back.
- A script that never ends freezes the window: it is stopped at its deadline, or when the
  person presses «Detener», by a trace on its lines. A call inside Blender that does not
  return cannot be stopped this way.
- An error must not end the bridge: every job is answered, whatever it raised.

The same timer loads the file again when another program changes it and the window has
nothing unsaved, and writes a heartbeat the core reads to know the window is there, which
file it holds and that it is answering.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import sys
import time

import bmesh
import bpy
import mathutils

from . import actions, checks, kit, transfer
from . import scene as scenes

TICK = 0.15
BEAT = 0.5
#: Trace events between two looks at the clock and at the stop file.
_EVERY = 200

_state: dict = {"inbox": "", "beat": 0.0, "path": "", "stamp": None}


class Halted(BaseException):
    """Raised inside a script that ran out of time or was stopped. Not an `Exception`, so
    a script's own `except Exception` does not swallow it."""


def _stamp(path: str):
    try:
        status = os.stat(path)
    except OSError:
        return None
    return status.st_mtime_ns, status.st_size


def _window_context() -> dict:
    """The window, its screen and its 3D viewport: what an operator expects to find."""
    manager = bpy.context.window_manager
    window = bpy.context.window or (manager.windows[0] if manager.windows else None)
    if window is None:
        return {}
    found: dict = {"window": window, "screen": window.screen}
    for area in window.screen.areas:
        if area.type == "VIEW_3D":
            found["area"] = area
            region = next((r for r in area.regions if r.type == "WINDOW"), None)
            if region is not None:
                found["region"] = region
            break
    return found


def _info() -> dict:
    """What the person has in front of them."""
    active = bpy.context.view_layer.objects.active
    try:
        selected = [obj.name for obj in bpy.context.view_layer.objects if obj.select_get()]
    except RuntimeError:
        selected = []
    return {
        "file": bpy.data.filepath,
        "dirty": bool(bpy.data.is_dirty),
        "mode": bpy.context.mode,
        "active": active.name if active is not None else "",
        "selected": selected[:40],
    }


def _beat(busy: bool = False) -> None:
    data = {
        "pid": os.getpid(), "time": time.time(), "busy": busy,
        "blender": bpy.app.version_string, **_info(),
    }
    with contextlib.suppress(OSError):
        actions._write(os.path.join(_state["inbox"], "alive.json"), data)


# -- one job ------------------------------------------------------------------------------


def _traced(deadline: float, stop_file: str):
    """A trace function that halts the script past ``deadline`` or once ``stop_file`` is
    there."""
    seen = 0

    def trace(frame, event, arg):
        nonlocal seen
        seen += 1
        if seen % _EVERY == 0:
            if os.path.exists(stop_file):
                raise Halted("stopped")
            if time.monotonic() > deadline:
                raise Halted("timeout")
        return trace

    return trace


def _undo_push(message: str) -> bool:
    try:
        return "FINISHED" in bpy.ops.ed.undo_push(message=message)
    except RuntimeError:
        return False


def _object_mode() -> str:
    """Leave whatever mode the person is in, so the scene's data is whole; returns it."""
    mode = bpy.context.mode
    if mode != "OBJECT":
        with contextlib.suppress(RuntimeError):
            bpy.ops.object.mode_set(mode="OBJECT")
    return mode


def _changing(job: dict, result: dict, work) -> None:
    """Run ``work`` as one change the person can undo. When it fails, the scene is put
    back as it was; when it ends, the file is saved."""
    result["was_mode"] = _object_mode()
    before = scenes.snapshot()
    pushed = _undo_push("Before Cogito")
    failed = None
    started = time.monotonic()
    with actions._Captured() as captured:
        try:
            work()
        except BaseException as exc:  # noqa: BLE001
            failed = exc
    result["printed"] = captured.text
    result["seconds"]["script"] = round(time.monotonic() - started, 2)
    if failed is not None:
        # What the script had already changed is one more step, taken back at once.
        undone = False
        if pushed and _undo_push("Cogito (failed)"):
            try:
                undone = "FINISHED" in bpy.ops.ed.undo()
            except RuntimeError:
                undone = False
        result["undone"] = undone
        if isinstance(failed, Halted):
            result["halted"] = str(failed)
        result["failed"] = failed
        return
    after = scenes.snapshot()
    result["scene"] = after
    result["changes"] = scenes.changes(before, after)
    result["checks"] = checks.review(
        after, result["changes"]["created"] + result["changes"]["changed"]
    )
    _undo_push("Cogito")
    saved = False
    if bpy.data.filepath:
        try:
            saved = "FINISHED" in bpy.ops.wm.save_mainfile()
        except RuntimeError:
            saved = False
    result["saved"] = saved
    result["ok"] = True


def _run(job: dict, result: dict) -> None:
    with open(job["script"], encoding="utf-8") as handle:
        script = handle.read()
    namespace = {
        "__name__": "__main__", "__file__": actions.SCRIPT_NAME,
        "bpy": bpy, "bmesh": bmesh, "mathutils": mathutils, "math": math, "kit": kit,
        "Vector": mathutils.Vector, "Matrix": mathutils.Matrix, "Euler": mathutils.Euler,
    }
    deadline = time.monotonic() + float(job.get("timeout") or 60.0)

    def work() -> None:
        code = compile(script, actions.SCRIPT_NAME, "exec")
        if job.get("options", {}).get("reset"):
            kit.clear()
        sys.settrace(_traced(deadline, job["stop"]))
        try:
            exec(code, namespace)  # noqa: S102
        finally:
            sys.settrace(None)

    _changing(job, result, work)
    failed = result.pop("failed", None)
    if failed is not None:
        result["error"] = actions._explained(failed, script)


def _import(job: dict, result: dict) -> None:
    options = job.get("options", {})

    def work() -> None:
        moved = transfer.bring(
            options["source"], options.get("name"), options.get("scale_to"), options.get("at")
        )
        result["transfer"] = moved
        if not moved.get("ok"):
            raise RuntimeError(moved.get("message") or moved.get("reason") or "import failed")

    _changing(job, result, work)
    failed = result.pop("failed", None)
    if failed is not None and "transfer" not in result:
        result["error"] = {
            "type": type(failed).__name__, "message": str(failed)[:500], "hints": [],
            "line": 0, "source": "", "trace": [],
        }


def _read(job: dict, result: dict) -> None:
    result["scene"] = scenes.snapshot()
    result["checks"] = checks.review(result["scene"], [])
    wanted = job.get("options", {}).get("object")
    if wanted:
        found = scenes.detail(wanted)
        if found is None:
            result["error"] = {
                "type": "KeyError", "message": f"no object is called {wanted!r}",
                "hints": [], "line": 0, "source": "", "trace": [],
            }
            return
        result["detail"] = found
    result["ok"] = True


def _copy(job: dict, result: dict) -> None:
    """The window's scene as it is now, unsaved changes included, as a file of its own.
    The person's file and what they have unsaved are not touched."""
    bpy.ops.wm.save_as_mainfile(
        filepath=job["options"]["to"], copy=True, check_existing=False, relative_remap=True
    )
    result["ok"] = True


def _shot(job: dict, result: dict) -> None:
    """The 3D viewport as the person sees it."""
    bpy.ops.screen.screenshot_area(filepath=job["options"]["to"])
    result["ok"] = os.path.isfile(job["options"]["to"])


_JOBS = {"run": _run, "import": _import, "read": _read, "copy": _copy, "shot": _shot}


def _answer(job_file: str) -> None:
    try:
        with open(job_file, encoding="utf-8") as handle:
            job = json.load(handle)
    except (OSError, ValueError):
        return
    finally:
        with contextlib.suppress(OSError):
            os.unlink(job_file)
    result: dict = {
        "ok": False, "action": job.get("action"), "blender": bpy.app.version_string,
        "seconds": {}, "live": True,
    }
    _beat(busy=True)
    try:
        if bpy.app.is_job_running("RENDER"):
            result["busy"] = "rendering"
        else:
            with bpy.context.temp_override(**_window_context()):
                _JOBS[job["action"]](job, result)
                result["window"] = _info()
    except BaseException as exc:  # noqa: BLE001
        # Whatever went wrong, the core gets an answer and the bridge goes on.
        result["ok"] = False
        result.setdefault("error", {
            "type": type(exc).__name__, "message": str(exc)[:500], "hints": [], "line": 0,
            "source": "", "trace": [],
        })
    with contextlib.suppress(OSError, TypeError, ValueError):
        actions._write(os.path.join(_state["inbox"], f"result-{job.get('id')}.json"), result)


# -- the timer ----------------------------------------------------------------------------


def _reload_if_changed() -> None:
    """Load the file again when another program changed it and nothing here is unsaved."""
    path = bpy.data.filepath
    if not path:
        return
    current = _stamp(path)
    if _state["path"] != path:
        _state.update(path=path, stamp=current)
        return
    if current is None or current == _state["stamp"] or bpy.data.is_dirty:
        return
    _state["stamp"] = current
    try:
        with bpy.context.temp_override(**_window_context()):
            bpy.ops.wm.open_mainfile(filepath=path, load_ui=False, use_scripts=False)
    except Exception:  # noqa: BLE001
        # A file that does not load is left for the person to open again.
        return


def _tick() -> float:
    try:
        jobs = sorted(
            name for name in os.listdir(_state["inbox"])
            if name.startswith("job-") and name.endswith(".json")
        )
    except OSError:
        jobs = []
    if jobs:
        _answer(os.path.join(_state["inbox"], jobs[0]))
    else:
        _reload_if_changed()
    now = time.monotonic()
    if now - _state["beat"] >= BEAT or jobs:
        _state["beat"] = now
        _beat()
    return TICK


@bpy.app.handlers.persistent
def _saved(*_args) -> None:
    path = bpy.data.filepath
    _state.update(path=path, stamp=_stamp(path))


def start(inbox: str) -> None:
    _state["inbox"] = inbox
    os.makedirs(inbox, exist_ok=True)
    bpy.app.handlers.save_post.append(_saved)
    bpy.app.timers.register(_tick, first_interval=0.5, persistent=True)
