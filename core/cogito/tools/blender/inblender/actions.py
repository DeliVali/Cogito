"""One job inside Blender: read it, do it, write what happened.

The core writes a job file and waits for `result.json` in the job's folder. A script's
error is a result, with what to try next; only a fault of this code leaves through the
exit status. The result is written before any picture is drawn, so a renderer that takes
the process down does not take the answer with it.
"""

from __future__ import annotations

import contextlib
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
#: How much of what was printed is kept, from its start and from its end. The core shows
#: far less; this keeps a script that prints gigabytes from filling the result file and
#: the core's memory.
KEEP_PRINTED = 100_000


def _flush(stream) -> None:
    """Flush a stream a script may have replaced with None or with anything at all."""
    flush = getattr(stream, "flush", None)
    if callable(flush):
        with contextlib.suppress(Exception):
            flush()


class _Captured:
    """Everything written to the terminal while it is open: a script's prints and
    Blender's own reports, in the order they came. Only the start and the end of a long
    output are kept; ``dropped`` says how many bytes were left out between them."""

    def __enter__(self):
        _flush(sys.stdout)
        _flush(sys.stderr)
        self._file = tempfile.TemporaryFile()
        self._saved = (os.dup(1), os.dup(2))
        os.dup2(self._file.fileno(), 1)
        os.dup2(self._file.fileno(), 2)
        self.text = ""
        self.dropped = 0
        return self

    def __exit__(self, *_exc):
        try:
            # A script may have closed or replaced the terminal's files.
            _flush(sys.stdout)
            _flush(sys.stderr)
        finally:
            for saved, number in zip(self._saved, (1, 2), strict=True):
                try:
                    os.dup2(saved, number)
                    os.close(saved)
                except OSError:
                    continue
        for name in ("stdout", "stderr"):
            stream = getattr(sys, name)
            if stream is None or getattr(stream, "closed", False) or not callable(
                getattr(stream, "write", None)
            ):
                number = 1 if name == "stdout" else 2
                fresh = open(number, "w", closefd=False)  # noqa: SIM115
                setattr(sys, name, fresh)
                setattr(sys, f"__{name}__", fresh)
        try:
            self.text, self.dropped = _head_and_tail(self._file, KEEP_PRINTED)
            self._file.close()
        except (OSError, ValueError):
            self.text = ""
        return False


def _head_and_tail(handle, keep: int) -> tuple[str, int]:
    """A file's start and end, ``keep`` bytes each, and how many bytes were left out."""
    size = handle.seek(0, os.SEEK_END)
    handle.seek(0)
    if size <= 2 * keep:
        return handle.read().decode("utf-8", "replace"), 0
    head = handle.read(keep)
    handle.seek(size - keep)
    tail = handle.read()
    dropped = size - 2 * keep
    return (
        f"{head.decode('utf-8', 'replace')}\n... ({dropped:,} bytes left out) ...\n"
        f"{tail.decode('utf-8', 'replace')}",
        dropped,
    )


def _keep_printed(result: dict, captured: _Captured) -> None:
    result["printed"] = captured.text
    if captured.dropped:
        result["printed_dropped"] = captured.dropped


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


def _explained(failed: BaseException, script: str, live: bool = False) -> dict:
    """What the script's error says, even one whose own message raises. ``live`` when the
    script ran in the person's window, where their selection and mode are in effect."""
    try:
        return hints.explain(failed, script, SCRIPT_NAME, kit, live=live)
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
    _keep_printed(result, captured)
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
        try:
            result["transfer"] = transfer.bring(
                options["source"], options.get("name"), options.get("scale_to"),
                options.get("at"),
            )
        except Exception as exc:  # noqa: BLE001
            result["transfer"] = {"ok": False, "reason": "failed",
                                  "message": f"{type(exc).__name__}: {exc}"[:500]}
    _keep_printed(result, captured)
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
        try:
            result["transfer"] = transfer.send(options["output"], options.get("objects"))
        except Exception as exc:  # noqa: BLE001
            result["transfer"] = {"ok": False, "reason": "failed",
                                  "message": f"{type(exc).__name__}: {exc}"[:500]}
    _keep_printed(result, captured)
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
