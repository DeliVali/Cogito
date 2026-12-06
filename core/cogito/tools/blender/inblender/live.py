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
  person presses «Detener», by a watch on its lines that keeps raising until the script
  is out, so a bare `except:` cannot catch it for good. A call inside Blender that does not
  return cannot be stopped this way; once it returns past the deadline, the script counts
  as halted and nothing is saved.
- A job meant for one file must not run in another: a job that names its file is refused
  when the window holds a different one.
- A script that loads, reverts or resets the file throws away the person's unsaved work
  and undo history: such a script is refused, and one that does it anyway is not saved.
- An error must not end the bridge: every job is answered, whatever it raised.

The same timer loads the file again when another program changes it and the window has
nothing unsaved, and writes a heartbeat the core reads to know the window is there, which
file it holds and that it is answering. What counts as a change is measured from the file
as it was loaded, or as the core saw it when it started Blender, not from the first tick.
"""

from __future__ import annotations

import ast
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
#: Line events between two looks at the clock and at the stop file.
_EVERY = 200
#: How long the core waits past a job's deadline (`GRACE` in the core's live.py). Past it
#: nobody reads the answer, so none is written.
_GRACE = 6.0
#: File operators that load, revert or reset the window's file, or move it to another:
#: in the person's window they throw away what is unsaved and the undo history.
_FILE_OPERATORS = frozenset({
    "read_factory_settings", "read_homefile", "open_mainfile", "revert_mainfile",
    "save_as_mainfile", "recover_last_session", "recover_auto_save", "read_history",
})

_state: dict = {"inbox": "", "beat": 0.0, "path": "", "stamp": None, "loads": 0}


class Halted(BaseException):
    """Raised inside a script that ran out of time or was stopped. Not an `Exception`, so
    a script's own `except Exception` does not swallow it."""


def _error(kind: str, message: str, hints: list[str] | None = None) -> dict:
    return {"type": kind, "message": message, "hints": hints or [], "line": 0,
            "source": "", "trace": []}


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


def _deadline(job: dict) -> float:
    """When the job must be over, on the monotonic clock. A job that says when it was
    posted counts from then, since the core's wait does."""
    remaining = float(job.get("timeout") or 60.0)
    posted = job.get("posted")
    if isinstance(posted, (int, float)) and not isinstance(posted, bool):
        remaining -= max(0.0, time.time() - float(posted))
    return time.monotonic() + remaining


class _Stopper:
    """Halts the script past ``deadline`` or once ``stop_file`` is there, and goes on
    halting it on every line until it is out. A trace function that raises is dropped by
    Python, so a bare `except:` used to leave the script running for good; a
    `sys.monitoring` callback stays. Where that is missing, the old trace stands in, and
    what it misses is caught when the script returns (`reason` is set)."""

    def __init__(self, deadline: float, stop_file: str, script_file: str = ""):
        self.deadline = deadline
        self.stop_file = stop_file
        self.script_file = script_file
        self.reason = ""
        self._seen = 0
        self._tool: int | None = None

    def due(self) -> str:
        """Why the job must stop now, or ''. The core removes the script's file when it
        stops waiting, so a missing one means nobody will read the answer."""
        if self.reason:
            return self.reason
        if os.path.exists(self.stop_file):
            self.reason = "stopped"
        elif time.monotonic() > self.deadline or (
            self.script_file and not os.path.exists(self.script_file)
        ):
            self.reason = "timeout"
        return self.reason

    def gone(self) -> bool:
        """Whether the core has stopped waiting for the answer."""
        return time.monotonic() > self.deadline + _GRACE or bool(
            self.script_file and not os.path.exists(self.script_file)
        )

    def _event(self, code, *_args):
        if code.co_filename == __file__:
            # The bridge's own frames must run, to stop the watch and answer.
            return None
        if not self.reason:
            self._seen += 1
            if self._seen % _EVERY or not self.due():
                return None
        raise Halted(self.reason)

    def __enter__(self):
        monitoring = getattr(sys, "monitoring", None)
        free = [number for number in range(6)
                if monitoring is not None and monitoring.get_tool(number) is None]
        if free:
            self._tool = free[-1]
            events = monitoring.events
            monitoring.use_tool_id(self._tool, "cogito")
            monitoring.register_callback(self._tool, events.LINE, self._event)
            monitoring.register_callback(self._tool, events.JUMP, self._event)
            monitoring.set_events(self._tool, events.LINE | events.JUMP)
        else:
            def trace(frame, _event, _arg):
                self._event(frame.f_code)
                return trace

            sys.settrace(trace)
        return self

    def __exit__(self, *_exc):
        if self._tool is None:
            sys.settrace(None)
            return False
        # Events go off first, with nothing in between: any other Python code run here
        # (`contextlib` included) would be halted too.
        monitoring = sys.monitoring
        try:
            monitoring.set_events(self._tool, 0)
            monitoring.register_callback(self._tool, monitoring.events.LINE, None)
            monitoring.register_callback(self._tool, monitoring.events.JUMP, None)
            monitoring.free_tool_id(self._tool)
        except ValueError:
            pass
        self._tool = None
        return False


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


def _changing(job: dict, result: dict, work, stopper: _Stopper) -> None:
    """Run ``work`` as one change the person can undo. When it fails, the scene is put
    back as it was; when it ends, the file is saved. A script past its deadline or
    stopped counts as halted even when it returned by itself: a long call inside Blender
    that ended late, or a halt a script caught."""
    result["was_mode"] = _object_mode()
    before = scenes.snapshot()
    held, loads = bpy.data.filepath, _state["loads"]
    pushed = _undo_push("Before Cogito")
    failed = None
    started = time.monotonic()
    with actions._Captured() as captured:
        try:
            with stopper:
                work()
        except BaseException as exc:  # noqa: BLE001
            failed = exc
    actions._keep_printed(result, captured)
    result["seconds"]["script"] = round(time.monotonic() - started, 2)
    if _state["loads"] != loads or bpy.data.filepath != held:
        # The script loaded or reset a file: the undo history went with it, and the
        # window may hold another file now. Nothing is saved over anything.
        result["undone"] = False
        result["file_changed"] = bpy.data.filepath
        result["failed"] = failed if isinstance(failed, Halted) else RuntimeError(
            "the script loaded, reset or moved the window's file, so the person's unsaved "
            "work and undo history in it are gone and nothing was saved. Do not load "
            "files in the person's window; pass reset to start from an empty scene"
        )
        if isinstance(failed, Halted):
            result["halted"] = str(failed)
        return
    if failed is None and stopper.due():
        failed = Halted(stopper.reason)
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
    refused = _loads_files(script)
    if refused:
        result["error"] = _error(
            "Refused",
            f"The script calls {refused}, which loads, reverts or resets the file in the "
            "person's window: their unsaved work and undo history would be lost. Nothing "
            "was run.",
            ["To start from an empty scene, pass reset (or call `kit.clear()`); the file "
             "is saved by the tool when the script ends."],
        )
        return
    stopper = _Stopper(_deadline(job), job["stop"], job.get("script") or "")

    def work() -> None:
        code = compile(script, actions.SCRIPT_NAME, "exec")
        if job.get("options", {}).get("reset"):
            kit.clear()
        exec(code, namespace)  # noqa: S102

    _changing(job, result, work, stopper)
    failed = result.pop("failed", None)
    if failed is not None:
        result["error"] = actions._explained(failed, script, live=True)


def _loads_files(script: str) -> str:
    """The first file operator the script names that would load, revert or reset the
    window's file, as `bpy.ops.wm.NAME`, or ''."""
    try:
        tree = ast.parse(script)
    except SyntaxError:
        return ""
    for node in ast.walk(tree):
        name = ""
        if isinstance(node, ast.Attribute):
            name = node.attr
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            name = node.value
        if name in _FILE_OPERATORS:
            return f"bpy.ops.wm.{name}"
    return ""


def _import(job: dict, result: dict) -> None:
    options = job.get("options", {})

    def work() -> None:
        moved = transfer.bring(
            options["source"], options.get("name"), options.get("scale_to"), options.get("at")
        )
        result["transfer"] = moved
        if not moved.get("ok"):
            raise RuntimeError(moved.get("message") or moved.get("reason") or "import failed")

    _changing(job, result, work, _Stopper(_deadline(job), job["stop"]))
    failed = result.pop("failed", None)
    if isinstance(failed, Halted):
        result.pop("transfer", None)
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


def _wanted_file(job: dict) -> str:
    """The file the job was meant for, when it names one."""
    named = job.get("file") or (job.get("options") or {}).get("file")
    return named if isinstance(named, str) else ""


def _same_file(one: str, other: str) -> bool:
    if not one or not other:
        return False
    try:
        return os.path.realpath(one) == os.path.realpath(other)
    except (OSError, ValueError):
        return False


def _answer(job_file: str) -> None:
    try:
        with open(job_file, encoding="utf-8") as handle:
            job = json.load(handle)
    except (OSError, ValueError):
        return
    finally:
        with contextlib.suppress(OSError):
            os.unlink(job_file)
    if not isinstance(job, dict):
        return
    result: dict = {
        "ok": False, "action": job.get("action"), "blender": bpy.app.version_string,
        "seconds": {}, "live": True,
    }
    watch = _Stopper(_deadline(job), str(job.get("stop") or ""), job.get("script") or "")
    _beat(busy=True)
    wanted = _wanted_file(job)
    if watch.gone():
        # Posted so long ago that the core no longer waits: nothing is done.
        return
    try:
        if wanted and not _same_file(wanted, bpy.data.filepath):
            # The person opened another file since the core looked: the job is not run
            # there. The core is told which file the window holds.
            result["wrong_file"] = bpy.data.filepath
            result["window"] = _info()
            result["error"] = _error(
                "WrongFile",
                f"the window holds {bpy.data.filepath or 'an unsaved scene'}, not "
                f"{wanted}; nothing was done",
            )
        elif bpy.app.is_job_running("RENDER"):
            result["busy"] = "rendering"
        else:
            with bpy.context.temp_override(**_window_context()):
                _JOBS[job["action"]](job, result)
                result["window"] = _info()
    except BaseException as exc:  # noqa: BLE001
        # Whatever went wrong, the core gets an answer and the bridge goes on.
        result["ok"] = False
        result.setdefault("error", _error(type(exc).__name__, str(exc)[:500]))
    if job.get("stop"):
        with contextlib.suppress(OSError):
            os.unlink(job["stop"])
    if watch.gone():
        # Nobody waits for this answer any more: what it made is left nowhere.
        target = (job.get("options") or {}).get("to")
        if job.get("action") in ("copy", "shot") and isinstance(target, str):
            with contextlib.suppress(OSError):
                os.unlink(target)
        return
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


@bpy.app.handlers.persistent
def _loaded(*_args) -> None:
    """A file was loaded: what it was then is what a later change is measured from."""
    _state["loads"] += 1
    _saved()


def _seen(text: str | None):
    """The stamp the core saw when it started Blender, written `MTIME_NS:SIZE`."""
    try:
        mtime, size = str(text or "").split(":")
        return int(mtime), int(size)
    except ValueError:
        return None


def start(inbox: str, seen: str | None = None) -> None:
    """Take jobs from ``inbox``. ``seen`` is the file's stamp as the core saw it when it
    started Blender: a change made since, even while Blender was still loading, is
    loaded at the first tick. Without it the file as Blender loaded it is the baseline."""
    _state["inbox"] = inbox
    os.makedirs(inbox, exist_ok=True)
    path = bpy.data.filepath
    _state.update(path=path, stamp=_seen(seen) or _stamp(path))
    bpy.app.handlers.save_post.append(_saved)
    bpy.app.handlers.load_post.append(_loaded)
    bpy.app.timers.register(_tick, first_interval=0.5, persistent=True)
