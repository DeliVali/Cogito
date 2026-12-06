"""One job inside Blender: read it, do it, write what happened.

The core writes a job file and waits for `result.json` in the job's folder. A script's
error is a result, with what to try next; only a fault of this code leaves through the
exit status. The result is written before any picture is drawn, so a renderer that takes
the process down does not take the answer with it.
"""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import time
import traceback

import bmesh
import bpy
import mathutils

from . import apidump, checks, hints, kit, transfer, views
from . import scene as scenes

SCRIPT_NAME = "script.py"


class _Captured:
    """Everything written to the terminal while it is open: a script's prints and
    Blender's own reports, in the order they came."""

    def __enter__(self):
        sys.stdout.flush()
        sys.stderr.flush()
        self._file = tempfile.TemporaryFile()
        self._saved = (os.dup(1), os.dup(2))
        os.dup2(self._file.fileno(), 1)
        os.dup2(self._file.fileno(), 2)
        self.text = ""
        return self

    def __exit__(self, *_exc):
        # A script may have closed the terminal's files: what can be put back is.
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except (OSError, ValueError):
                continue
        for saved, number in zip(self._saved, (1, 2), strict=True):
            try:
                os.dup2(saved, number)
                os.close(saved)
            except OSError:
                continue
        if sys.stdout is None or getattr(sys.stdout, "closed", False):
            sys.stdout = sys.__stdout__ = open(1, "w", closefd=False)  # noqa: SIM115
        if sys.stderr is None or getattr(sys.stderr, "closed", False):
            sys.stderr = sys.__stderr__ = open(2, "w", closefd=False)  # noqa: SIM115
        try:
            self._file.seek(0)
            self.text = self._file.read().decode("utf-8", "replace")
            self._file.close()
        except (OSError, ValueError):
            self.text = ""
        return False


def _write(path: str, data: dict) -> None:
    scratch = f"{path}.tmp"
    with open(scratch, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    os.replace(scratch, path)


def _open(job: dict) -> str | None:
    """Open the job's file, or start an empty scene. Returns what went wrong, if anything."""
    blend = job.get("blend")
    if not blend:
        kit.clear()
        return None
    try:
        bpy.ops.wm.open_mainfile(filepath=blend, load_ui=False, use_scripts=False)
    except RuntimeError as exc:
        return str(exc).strip() or "Blender could not open the file"
    if os.path.normpath(bpy.data.filepath) != os.path.normpath(blend):
        return "Blender could not open the file"
    return None


def _save(job: dict) -> None:
    bpy.ops.wm.save_as_mainfile(filepath=job["save_to"], copy=True, check_existing=False)


def _preview(job: dict, result: dict, out: str) -> None:
    options = job.get("options", {})
    if not options.get("preview"):
        return
    started = time.monotonic()
    try:
        drawn = views.tiles(
            out, options.get("views") or ["persp", "front", "right", "top"],
            options.get("objects"), int(options.get("size") or 384),
            options.get("engine") or "workbench",
        )
    except Exception:  # noqa: BLE001
        drawn = {"tiles": [], "engine": "", "reason": traceback.format_exc(limit=3)}
    drawn["seconds"] = round(time.monotonic() - started, 2)
    _write(os.path.join(out, "images.json"), drawn)


def _explained(failed: BaseException, script: str) -> dict:
    """What the script's error says, even one whose own message raises."""
    try:
        return hints.explain(failed, script, SCRIPT_NAME, kit)
    except BaseException:  # noqa: BLE001
        return {
            "type": type(failed).__name__, "message": "(its message could not be read)",
            "line": 0, "source": "", "trace": [], "hints": [],
        }


def _run(job: dict, result: dict, out: str) -> None:
    before = scenes.snapshot()
    with open(job["script"], encoding="utf-8") as handle:
        script = handle.read()
    namespace = {
        "__name__": "__main__", "__file__": SCRIPT_NAME,
        "bpy": bpy, "bmesh": bmesh, "mathutils": mathutils, "math": math, "kit": kit,
        "Vector": mathutils.Vector, "Matrix": mathutils.Matrix, "Euler": mathutils.Euler,
    }
    failed: BaseException | None = None
    started = time.monotonic()
    with _Captured() as captured:
        try:
            exec(compile(script, SCRIPT_NAME, "exec"), namespace)  # noqa: S102
        except BaseException as exc:  # noqa: BLE001
            failed = exc
    result["printed"] = captured.text
    timed = result["seconds"]
    timed["script"] = round(time.monotonic() - started, 2)
    if failed is not None:
        result["error"] = _explained(failed, script)
        return
    started = time.monotonic()
    after = scenes.snapshot()
    result["scene"] = after
    result["changes"] = scenes.changes(before, after)
    result["checks"] = checks.review(
        after, result["changes"]["created"] + result["changes"]["changed"]
    )
    timed["measure"] = round(time.monotonic() - started, 2)
    started = time.monotonic()
    _save(job)
    timed["save"] = round(time.monotonic() - started, 2)
    result["ok"] = True


def _read(job: dict, result: dict, out: str) -> None:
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


def _look(job: dict, result: dict, out: str) -> None:
    result["scene"] = scenes.snapshot()
    names = job.get("options", {}).get("objects")
    if names:
        missing = [name for name in names if name not in result["scene"]["objects"]]
        if missing:
            result["error"] = {
                "type": "KeyError", "message": f"no object is called {missing[0]!r}",
                "hints": [], "line": 0, "source": "", "trace": [],
            }
            return
    result["ok"] = True


def _render(job: dict, result: dict, out: str) -> None:
    options = job.get("options", {})
    result["scene"] = scenes.snapshot()
    result["render"] = views.final(
        options["output"], options.get("engine") or "eevee", options.get("samples"),
        int(options.get("width") or 1280), int(options.get("height") or 720),
        options.get("camera"),
    )
    result["ok"] = bool(result["render"].get("ok"))


def _import(job: dict, result: dict, out: str) -> None:
    options = job.get("options", {})
    before = scenes.snapshot()
    with _Captured() as captured:
        result["transfer"] = transfer.bring(
            options["source"], options.get("name"), options.get("scale_to"), options.get("at")
        )
    result["printed"] = captured.text
    if not result["transfer"].get("ok"):
        return
    after = scenes.snapshot()
    result["scene"] = after
    result["changes"] = scenes.changes(before, after)
    result["checks"] = checks.review(after, [])
    _save(job)
    result["ok"] = True


def _export(job: dict, result: dict, out: str) -> None:
    options = job.get("options", {})
    result["scene"] = scenes.snapshot()
    with _Captured() as captured:
        result["transfer"] = transfer.send(options["output"], options.get("objects"))
    result["printed"] = captured.text
    result["ok"] = bool(result["transfer"].get("ok"))


def _api(job: dict, result: dict, out: str) -> None:
    _write(os.path.join(out, "api.json"), apidump.dump())
    result["formats"] = transfer.supported()
    result["ok"] = True


_ACTIONS = {
    "run": _run, "read": _read, "look": _look, "render": _render,
    "import": _import, "export": _export, "api": _api,
}
#: Actions that work on the job's file, opened first.
_ON_FILE = {"run", "read", "look", "render", "import", "export"}


def main(argv: list[str]) -> None:
    with open(argv[0], encoding="utf-8") as handle:
        job = json.load(handle)
    out = job["out_dir"]
    result: dict = {
        "ok": False, "action": job["action"], "blender": bpy.app.version_string,
        # How long each part took, for the record of the call.
        "seconds": {},
    }
    path = os.path.join(out, "result.json")
    if job["action"] in _ON_FILE:
        started = time.monotonic()
        problem = _open(job)
        result["seconds"]["open"] = round(time.monotonic() - started, 2)
        if problem is not None:
            result["error"] = {
                "type": "FileError", "message": problem, "hints": [], "line": 0,
                "source": "", "trace": [],
            }
            _write(path, result)
            return
    _ACTIONS[job["action"]](job, result, out)
    _write(path, result)
    if result["ok"]:
        _preview(job, result, out)
