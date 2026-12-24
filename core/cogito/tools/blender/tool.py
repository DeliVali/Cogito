"""`blender`: 3D models the model builds in a .blend the person opens in Blender.

The model writes Python for Blender; each call runs it in a Blender with no window and
saves the file. The model cannot see what it built, so every run comes back with
measurements (each part's size and place, which parts touch nothing) and a picture is
there to ask for:

    run     load the file (or start empty), run the script, save
    read    the scene as text, or one object in detail
    look    fixed views on one image
    docs    the installed Blender's own API, and the `kit` helpers
    render  the final image by the scene's camera
    import  a model file into the scene        export  the scene as a model file
    generate  a mesh from an image by TRELLIS on the GPU, imported like a model file
    open    the person's Blender with the file

There are two ways a call is carried out, and the harness picks from what it holds, not
the model:

- With no window: one Blender process per call (`program`), its work done by the driver
  inside it (`inblender/`). The file is the state: a script that fails leaves the .blend
  as it was (files it wrote elsewhere stay), the file before each change is kept as
  `NAME.blend1` (Blender's own name for it), and a file the person changed is read before
  it is changed again.
- Live: once `open` has started the person's Blender on the file, with a bridge in it
  (`live`, `inblender/live.py`), the calls that change or read the scene go to that
  window. The person watches each change, a script that fails is undone there, one that
  ends is one step they can undo, and the window saves the file.

It writes inside the project folder only, never under `.cogito`.

Design and sources: cogito-lab research/2026-12-01-blender/DESIGN.md.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cogito.config import paths
from cogito.config.paths import PROJECT_DIRNAME
from cogito.guard import sandbox
from cogito.provider.base import PayloadShape, Provenance, Reproducibility, Retention, ToolSpec
from cogito.tools.base import (
    INSTALL_OFFERED,
    INSTALL_RUNNING,
    ToolContext,
    ToolResult,
    parameters,
    result_image,
)
from cogito.tools.project_files import resolve_path, unwritable_message

from . import apidocs, files, generator, live, program, report, scan, sheet
from .job import Job

_ACTIONS = ("run", "read", "look", "docs", "render", "import", "export", "generate", "open")
_SUFFIX = ".blend"
#: The formats `import` and `export` name; what this Blender really reads and writes is
#: asked of it (`inblender/transfer.py`).
_MODELS = (".glb", ".gltf", ".fbx", ".obj", ".stl", ".ply", ".usd", ".usda", ".usdc",
           ".usdz", ".abc", ".dae", ".svg")
_VIEWS = tuple(sheet.VIEWS)
#: Not one of the fixed views: the person's own 3D viewport, in a window the tool opened.
_WINDOW_VIEW = "window"
_DEFAULT_VIEWS = ("persp", "front", "right", "top")
#: A script longer than this is not one a person or a model wrote by hand.
_MAX_SCRIPT = 400_000
#: The preview the window shows after a change: four views, small.
_PREVIEW_TILE = 320
#: `look`: four views on one image of this size, or one view.
_LOOK_TILE = 512
_LOOK_SINGLE = 768
#: A final render shown to the model is no wider than this; the file keeps its size.
_SHOWN_WIDTH = 1024
_MAX_SIDE = 4096
_RENDER_SECONDS = 600.0
#: The actions whose `timeout` the model sets.
_TIMED = ("run", "read", "look", "render", "import", "export", "generate")
#: What a result tells the loop about the workspace (`loop.engine._resets_progress`): a
#: read or a picture changes nothing, a run or an import rewrites the .blend, and a .blend
#: is never source the build gate compiles.
_CHANGED = {"workspace_changed": True, "source_changed": False}
_UNCHANGED = {"workspace_changed": False, "source_changed": False}
_TAIL = 1500

_DESCRIPTION = (
    "Build and edit 3D models in Blender: a .blend file the person opens in Blender. You "
    "write Python (Blender's `bpy`, and the `kit` helpers); each call runs it in Blender "
    "without a window and saves the file. You do not see the result: read the measurements "
    "every run returns, and call look for a picture.\n"
    "- run: load `path` (created if missing) and run `script` (or the Python file "
    "`script_file`). `bpy`, `bmesh`, `mathutils`, `math` and `kit` are already imported. "
    "It returns what changed, each part's size and position, and what looks wrong: a part "
    "that touches nothing is named with how far to move it. A script that fails leaves the "
    ".blend as it was (files it wrote stay); its error names what exists in this Blender, "
    "so fix it and run again. "
    "`reset` starts from an empty scene.\n"
    "- read: the scene as text; with `object`, one object's modifiers, materials and data.\n"
    "- look: a picture of fixed views (three-quarter, front, right, top) of everything, or "
    "of `objects`; `shading` rendered shows materials and lights.\n"
    "- docs: with `query`, this Blender's own API (types, properties, operators), which "
    "may differ from the version you remember; without it, the `kit` reference. No `path`.\n"
    "- render: the final image by the scene's camera, to `output` (.png).\n"
    "- import: bring `source` (.glb .gltf .fbx .obj .stl .ply .usd) into the scene. "
    "- export: write the model to `output` in one of those formats.\n"
    "- generate: a mesh made from `image` (one object on a plain background) by a local "
    "generator on the GPU, coloured, imported standing on the ground; about half a minute. "
    "For characters, animals and organic shapes, which code builds poorly.\n"
    "- open: opens the file in Blender for the person. While that window is open the work "
    "is live: run, read and import act in it, the person watches each change and can undo "
    "it, and look with `views` [\"window\"] shows their own viewport. With no window, calls "
    "change the file directly.\n"
    "Metres, z up; `kit` takes degrees. Build an object from named parts with real sizes:\n"
    '`seat = kit.box("Seat", size=(0.45, 0.45, 0.04), at=(0, 0, 0.45))`\n'
    '`leg = kit.cylinder("Leg1", radius=0.02, height=0.43, at=(-0.2, -0.2, 0.215))`\n'
    '`kit.material("Wood", color="#8B5A2B", roughness=0.6, to=[seat, leg])`\n'
    "Code builds furniture, buildings, mechanical parts and props well, and characters "
    "and organic shapes poorly: for those, generate from an image."
)


@dataclass(frozen=True, slots=True)
class _Done:
    """What one Blender process left: its result, or the error to return."""

    result: dict[str, Any] | None = None
    images: dict[str, Any] | None = None
    error: ToolResult | None = None
    #: Whether the script ran in the sandbox, unable to write the .blend itself.
    confined: bool = False
    #: The end of what Blender printed, for when a picture is missing.
    output: str = ""
    #: The job was done and saved, but the clock ran out while the views were drawn.
    late: bool = False
    #: Why the call ran without the sandbox, or "".
    unconfined: str = ""


class BlenderTool:
    def __init__(
        self,
        *,
        runner: program.Runner = program.run,
        find: Callable[[], program.Install | None] = program.find,
        cache: Path | None = None,
        usable: Callable[[], tuple[bool, str]] = sandbox.available,
        alive: Callable[[int], bool] = live.process_alive,
        starting: float = live.STARTING,
        setup: Callable[[], generator.Setup | None] = lambda: None,
        gpu: Callable[[], generator.Gpu | None] = generator.read_gpu,
        free_gpu: Callable[[float], str | None] | None = None,
        generate_runner: program.Runner = program.run,
        elsewhere: Callable[[], str] = lambda: "",
    ) -> None:
        #: Injected so a test never starts Blender or depends on what is installed.
        self._runner = runner
        #: `generate`: where the installed generator is (None while it is not), the GPU as
        #: nvidia-smi sees it, and, in the app, a way to have the Cogito Motoris this core
        #: started unload its model (the composition root's; it says what it did, or None
        #: when there is no such server). The run itself is the generator's own Python.
        self._setup = setup
        #: The model the person chose for 3D (`config.roles`), when it is not this one.
        self._elsewhere = elsewhere
        self._gpu = gpu
        self._free_gpu = free_gpu
        self._generate_runner = generate_runner
        self._find = find
        self._cache = cache
        self._usable = usable
        self._sandbox: tuple[bool, str] | None = None
        self._alive = alive
        #: How long `open` waits for the window's first heartbeat.
        self._starting = starting
        #: What each file looked like when this session last read or wrote it.
        self._seen: dict[Path, tuple[int, int, int]] = {}
        #: The installed Blender's API, read once (`docs`).
        self._index: apidocs.ApiIndex | None = None
        #: The engine that draws the views; Cycles once Workbench could not.
        self._engine = "workbench"
        #: Whether this session was already told a call ran without the sandbox.
        self._told_unconfined = False
        #: Renders this session wrote, which a later render may replace.
        self._rendered: set[Path] = set()
        self.spec = ToolSpec(
            name="blender",
            #: A file the person edits in another program between calls.
            provenance=Provenance(
                reproducibility=Reproducibility.MUTABLE,
                retention=Retention.EVIDENCE,
                shape=PayloadShape.COMPACT,
            ),
            description=_DESCRIPTION,
            parameters=parameters(
                {
                    "action": {"type": "string", "enum": list(_ACTIONS)},
                    "path": {
                        "type": "string",
                        "description": "The .blend file, inside the project folder "
                        "(e.g. `models/chair.blend`).",
                    },
                    "script": {
                        "type": "string",
                        "description": "run: Python to run in Blender.",
                    },
                    "script_file": {
                        "type": "string",
                        "description": "run: a .py file to run instead of `script`, so a "
                        "long script can be written once and fixed with edit.",
                    },
                    "reset": {
                        "type": "boolean",
                        "description": "run: start from an empty scene, not from the file.",
                    },
                    "object": {
                        "type": "string",
                        "description": "read: the object to describe in detail.",
                    },
                    "objects": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "look, export: only these objects, by name.",
                    },
                    "views": {
                        "type": "array",
                        "items": {"type": "string", "enum": [*_VIEWS, _WINDOW_VIEW]},
                        "description": "look: the views wanted; persp, front, right and "
                        "top by default. `window` alone is the person's own viewport.",
                    },
                    "shading": {
                        "type": "string",
                        "enum": ["solid", "rendered"],
                        "description": "look: solid (shapes in their colours, the default) "
                        "or rendered (materials and the scene's lights).",
                    },
                    "query": {
                        "type": "string",
                        "description": "docs: a type, an operator or words, e.g. "
                        "`BevelModifier`, `mesh.primitive_cube_add`, `boolean modifier`.",
                    },
                    "output": {
                        "type": "string",
                        "description": "render, export: the file to write, inside the "
                        "project folder.",
                    },
                    "source": {"type": "string", "description": "import: the model file."},
                    "image": {
                        "type": "string",
                        "description": "generate: the image (.png .jpg .webp), in the "
                        "project or one the person attached.",
                    },
                    "name": {
                        "type": "string",
                        "description": "import, generate: what to call what came in.",
                    },
                    "scale_to": {
                        "type": "number",
                        "description": "import, generate: make its largest side this many "
                        "metres.",
                    },
                    "seed": {"type": "integer", "description": "generate: 1 by default; "
                             "another seed gives another shape."},
                    "steps": {"type": "integer", "description": "generate: 25 (5-50)."},
                    "engine": {
                        "type": "string",
                        "enum": ["eevee", "cycles"],
                        "description": "render: eevee (fast, the default) or cycles.",
                    },
                    "samples": {"type": "integer", "description": "render: samples."},
                    "width": {"type": "integer", "description": "render: pixels, 1280."},
                    "height": {"type": "integer", "description": "render: pixels, 720."},
                    "camera": {"type": "string", "description": "render: a camera's name."},
                    "timeout": {
                        "type": "number",
                        "description": "Seconds the call may take: 180 by default, 600 "
                        "for render and generate. Not for docs or open.",
                    },
                    "open": {
                        "type": "boolean",
                        "description": "run, import: also open the file in Blender.",
                    },
                },
                required=("action",),
            ),
            aliases={
                "path": ("file", "file_path", "filename", "blend", "project"),
                "script": ("code", "python", "source_code"),
                "script_file": ("script_path", "python_file"),
                "output": ("out", "output_path", "target", "destination"),
                "source": ("input", "model", "source_path"),
                "image": ("image_path", "picture", "photo", "reference"),
                "objects": ("names", "selection", "object_names"),
                "query": ("q", "search", "topic"),
                "scale_to": ("size", "scale"),
            },
            budget_tokens=2500,
            mutates=True,
            summary="build 3D models in Blender with Python or from an image; look, render, "
            "import, export",
            verbatim=("script",),
        )

    # -- the call -------------------------------------------------------------------------

    def run(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        action = str(arguments.get("action") or "").strip().lower()
        if action not in _ACTIONS:
            return ToolResult.error(
                f"`action` must be one of: {', '.join(_ACTIONS)}.", "invalid_arguments"
            )
        if context.cancel.cancelled:
            return ToolResult.error("Stopped before anything was done.", "cancelled")
        if action == "docs":
            return _declared(self._docs(arguments, context))
        raw = _text(arguments.get("path"))
        if raw is None:
            return ToolResult.error(
                "`path` is the .blend file, e.g. `models/chair.blend`.", "invalid_arguments"
            )
        path = resolve_path(context.project_root, raw)
        if path.is_symlink():
            # The file itself, not a link to it: a swap would replace the link and leave
            # the file it leads to as it was.
            path = Path(os.path.realpath(path))
        if path.suffix.lower() != _SUFFIX:
            return ToolResult.error(
                f"`path` must end in .blend (a Blender file); got `{raw}`. A model file "
                "(.glb, .obj, .stl...) is `source` for import or `output` for export.",
                "invalid_arguments",
            )
        handler = getattr(self, f"_{action}")
        return _declared(handler(path, arguments, context))

    # -- running Blender ------------------------------------------------------------------

    def _cache_dir(self) -> Path:
        return self._cache if self._cache is not None else paths.cache_dir() / "blender"

    def _confine(self) -> tuple[bool, str]:
        if self._sandbox is None:
            self._sandbox = self._usable()
        return self._sandbox

    def _call(
        self,
        action: str,
        context: ToolContext,
        *,
        blend: Path | None = None,
        save_to: Path | None = None,
        options: Mapping[str, Any] | None = None,
        script: str | None = None,
        timeout: float = program.RUN_SECONDS,
        writes_project: bool = False,
        reads: tuple[Path, ...] = (),
        protect: tuple[Path, ...] = (),
        unchanged: str = "The file was not changed.",
    ) -> _Done:
        """One Blender process for one job, and what it left. ``reads`` are the files it
        opens besides the project's own; ``protect`` are files of the project it must not
        write even in a call that writes the project (the .blend as it is)."""
        install = self._find()
        if install is None:
            return _Done(error=ToolResult.error(program.MISSING, "no_blender"))
        project = Path(context.project_root).resolve()
        inputs = [path for path in (blend, *reads) if path is not None]
        # What Blender reads, and where it saves: a Flatpak's /tmp is its own.
        reached = [*inputs, *([save_to] if save_to is not None else []),
                   *([project] if writes_project else [])]
        if install.sandboxed_by_itself and (unseen := _under_tmp(reached)) is not None:
            return _Done(error=ToolResult.error(
                f"This Blender is a Flatpak, which has a /tmp of its own and cannot see "
                f"{unseen}. Move the project out of the temporary folder; running again "
                f"here fails the same way. {unchanged}",
                "unreachable",
            ))
        cache = self._cache_dir()
        try:
            job = Job(cache)
        except OSError as exc:
            return _Done(error=ToolResult.error(unwritable_message(cache, exc), "unwritable"))
        try:
            job_file = job.write(
                action, blend=blend, save_to=save_to, options=options, script=script
            )
            driver = program.driver_folder(cache) / "inblender" / "driver.py"
            argv = program.headless_command(install, driver, job_file)
            read_only: list[Path] = []
            if writes_project:
                # The session's record is made first, so it can be shown read-only: a
                # folder that is not there yet would be the script's to create.
                with contextlib.suppress(OSError):
                    read_only.append(paths.ensure_project_dir(project))
                read_only += [path for path in protect if path.exists()]
                read_only += _own_folders(cache, driver.parent.parent, project)
            # The project is always shown; written only by a call that changes it, and
            # then never its `.cogito`. A file from elsewhere is shown with its folder, and
            # so is the driver, wherever the cache is.
            visible = [driver.parent.parent, *(path.resolve().parent for path in inputs)]
            # Blender keeps the shaders it compiled under the cache folder of the person's
            # home, which a confined call cannot write: it gets one of its own, or every
            # call would compile them again.
            shaders = cache / "gpu"
            shaders.mkdir(parents=True, exist_ok=True)
            argv, confined = program.confined(
                argv, install,
                writable=[job.folder, shaders, *([project] if writes_project else [])],
                read_only=read_only,
                visible=[*visible, *([] if writes_project else [project])],
                usable=self._confine,
            )
            why = "" if confined else (program.unconfined(install, self._confine) or "")
            env = {**os.environ, "XDG_CACHE_HOME": str(shaders)} if confined else None
            ran = self._runner(argv, timeout=timeout, cancel=context.cancel, env=env)
            output = ran.output.strip()[-_TAIL:]
            if ran.status == -1:
                return _Done(error=ToolResult.error(f"Stopped. {unchanged}", "cancelled"),
                             confined=confined)
            if ran.status == -2:
                done = job.result()
                if action in ("run", "import") and done is not None and done.get("ok"):
                    # The script ended and the scene was saved before the views were
                    # drawn: only the picture ran out of time, and the work is kept.
                    return _Done(result=done, confined=confined, output=output, late=True,
                                 unconfined=why)
                timed = (
                    f"pass a larger `timeout` (up to {int(program.MAX_SECONDS)})"
                    if action in _TIMED else "call it again"
                )
                return _Done(error=ToolResult.error(
                    f"Blender did not finish in {int(timeout)} s and was stopped. {unchanged} "
                    "A script that takes this long is usually a loop that does not end or a "
                    "very heavy step (a boolean or a subdivision on a dense mesh). Make it "
                    f"lighter, or {timed}.",
                    "timeout",
                ), confined=confined)
            if ran.status == 127:
                return _Done(error=ToolResult.error(
                    f"Blender could not be started: {output}", "no_blender"
                ))
            result = job.result()
            if result is None:
                return _Done(error=ToolResult.error(
                    f"Blender ended before it finished (exit status {ran.status}). "
                    f"{unchanged} Its last output:\n{output or '(none)'}",
                    "blender_failed",
                ), confined=confined)
            images = job.images()
            if images is not None:
                # The views are read before the job's folder goes.
                images = dict(images)
                images["data"] = _tiles(images.get("tiles") or ())
            if action == "api":
                result["api"] = job.api()
            return _Done(result=result, images=images, confined=confined, output=output,
                         unconfined=why)
        finally:
            job.close()

    # -- docs -----------------------------------------------------------------------------

    def _docs(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        query = arguments.get("query")
        query = query.strip() if isinstance(query, str) else ""
        if not query or query.lower().strip("`. ") in {"kit", "helpers", "kit helpers"}:
            return ToolResult(content=(
                apidocs.kit_reference()
                + "\n\nFor Blender's own API, call docs with `query`: a type "
                "(`BevelModifier`), an operator (`mesh.primitive_cube_add`) or words."
            ))
        index = self._api(context)
        if isinstance(index, ToolResult):
            return index
        return ToolResult(content=index.search(query))

    def _api(self, context: ToolContext) -> apidocs.ApiIndex | ToolResult:
        """The installed Blender's API: from this session, from the cache, or asked of
        Blender now and kept."""
        if self._index is not None:
            return self._index
        install = self._find()
        if install is None:
            return ToolResult.error(program.MISSING, "no_blender")
        kept = apidocs.cache_file(self._cache_dir(), program.stamp(install))
        data = apidocs.load(kept)
        if data is None:
            done = self._call("api", context, timeout=program.RUN_SECONDS)
            if done.error is not None:
                return done.error
            data = (done.result or {}).get("api")
            if not isinstance(data, dict):
                return ToolResult.error(
                    "Blender did not describe its API. Call docs again.", "blender_failed"
                )
            with contextlib.suppress(OSError):
                apidocs.save(kept, data)
        self._index = apidocs.ApiIndex(data)
        return self._index

    # -- run ------------------------------------------------------------------------------

    def _run(self, path: Path, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        if (refused := _outside(path, context.project_root)) is not None:
            return refused
        script = self._script(arguments, context)
        if isinstance(script, ToolResult):
            return script
        if (why := scan.refusal(script)) is not None:
            return ToolResult.error(why, "refused")
        existed = path.is_file()
        fresh = arguments.get("reset") is True or not existed
        timeout = _seconds(arguments.get("timeout"), program.RUN_SECONDS)
        if isinstance(timeout, ToolResult):
            return timeout
        if existed and (window := self._window(path)) is not None:
            # The person has it open in a window the tool started: the script runs there.
            return self._run_live(
                window, path, script, context, timeout, reset=arguments.get("reset") is True
            )
        if existed and not fresh and (unread := self._unread(path)) is not None:
            return unread
        try:
            change = files.Change(path, self._cache_dir())
        except OSError as exc:
            return ToolResult.error(unwritable_message(path, exc), "unwritable")
        unchanged = "The file was not changed." if existed else "No file was written."
        with change:
            done = self._call(
                "run", context, blend=None if fresh else path, save_to=change.scratch,
                script=script,
                options={"preview": True, "size": _PREVIEW_TILE, "engine": self._engine},
                timeout=timeout, writes_project=True, protect=(path,), unchanged=unchanged,
            )
            change.confined = done.confined
            if done.error is not None:
                return _with_note(done.error, change.abandon())
            result = done.result or {}
            if not result.get("ok"):
                note = change.abandon()
                return ToolResult.error(
                    report.failure(
                        result.get("error") or {}, str(result.get("printed") or ""),
                        unchanged=f"The script failed. {unchanged}",
                    ) + "\nFiles the script wrote besides the .blend stay as they are."
                    + (f"\n{note}" if note else ""),
                    "script_failed",
                    blender=result.get("blender", ""),
                )
            committed = self._commit(change, path, unchanged, "Run again.")
            if isinstance(committed, ToolResult):
                return committed
            swapped = committed
        self._note_seen(path)
        changes = result.get("changes") or {}
        touched = [*changes.get("created", ()), *changes.get("changed", ())]
        scene = result.get("scene") or {"objects": {}}
        lines = [
            f"{'Saved' if existed else 'Created'} {path} (Blender {result.get('blender', '?')}): "
            f"{len(scene['objects'])} objects."
        ]
        lines += report.change_lines(changes)
        lines += report.check_lines(result.get("checks") or ())
        lines += report.scene_lines(scene, first=touched)
        said = report.printed(str(result.get("printed") or ""))
        if said:
            lines += ["Printed:", said]
        if swapped:
            lines.append(f"The file as it was is {path.name}1.")
        lines += self._after(done, change)
        metadata: dict[str, Any] = {
            "created": not existed, "objects": len(scene["objects"]),
            "blender": result.get("blender", ""),
            "seconds": {
                **(result.get("seconds") or {}),
                "views": (done.images or {}).get("seconds", 0),
            },
            **_CHANGED,
        }
        preview = "" if done.late else self._preview(done.images, context)
        if preview:
            metadata["preview"] = preview
        finished = ToolResult(
            content="\n".join(lines), metadata=metadata, files_touched=(str(path),)
        )
        if arguments.get("open") is True:
            return _joined(finished, self._open(path, arguments, context))
        return finished

    def _script(self, arguments: Mapping[str, Any], context: ToolContext) -> str | ToolResult:
        script = arguments.get("script")
        named = arguments.get("script_file")
        if isinstance(script, str) and script.strip():
            if len(script) > _MAX_SCRIPT:
                return ToolResult.error(
                    f"`script` is {len(script):,} characters; write it to a .py file and "
                    "pass `script_file`, or build the model in several runs.",
                    "invalid_arguments",
                )
            return script
        if (named := _text(named)) is not None:
            source = resolve_path(context.project_root, named)
            try:
                status = source.stat()
                if not stat.S_ISREG(status.st_mode):
                    return ToolResult.error(
                        f"`script_file` {source} is not a file. Write the script to a .py "
                        "file, or pass the Python as `script`.",
                        "invalid_arguments",
                    )
                if status.st_size > _MAX_SCRIPT * 4:
                    return ToolResult.error(
                        f"{source} is {status.st_size:,} bytes, too long to run as one "
                        "script.",
                        "invalid_arguments",
                    )
                text = source.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                return ToolResult.error(
                    f"`script_file` {source} could not be read ({exc}). Write it first, or "
                    "pass the Python as `script`.",
                    "not_found",
                )
            if len(text) > _MAX_SCRIPT:
                return ToolResult.error(
                    f"{source} is {len(text):,} characters, too long to run as one script.",
                    "invalid_arguments",
                )
            return text
        return ToolResult.error(
            "run needs `script` (Python for Blender) or `script_file` (a .py file). For "
            "example: `kit.box(\"Seat\", size=(0.45, 0.45, 0.04), at=(0, 0, 0.45))`. Call "
            "docs for the `kit` helpers.",
            "invalid_arguments",
        )

    def _unread(self, path: Path) -> ToolResult | None:
        if self._seen.get(path) == files.stamp(path):
            return None
        return ToolResult.error(
            f"{path} exists and was not read in this conversation, or it changed since (the "
            "person may have edited it in Blender). Call blender with action read first, "
            "then send the change again; or pass `reset` to start it over from an empty "
            "scene.",
            "unread_project",
        )

    def _commit(
        self, change: files.Change, path: Path, unchanged: str, again: str
    ) -> bool | ToolResult:
        """Swap the saved scene in; whether there was a file before, or the error."""
        try:
            return change.commit()
        except files.Conflict as exc:
            self._seen.pop(path, None)
            return ToolResult.error(
                f"{exc}. Read the file (action read) to see what it holds now, then send "
                "the change again.",
                "unread_project",
            )
        except OSError as exc:
            return ToolResult.error(
                f"Blender reported the scene saved, but {exc}. {unchanged} {again}",
                "blender_failed",
            )

    def _after(self, done: _Done, change: files.Change) -> list[str]:
        """What the result adds once the file was swapped in: what was kept aside, a
        picture that ran out of time, and, once a session, a call that had no sandbox."""
        lines = [change.note] if change.note else []
        if done.late:
            lines.append(
                "The views were not drawn: the time ran out after the scene was saved. "
                "Call look for a picture."
            )
        if done.unconfined and not self._told_unconfined:
            self._told_unconfined = True
            lines.append(program.UNCONFINED.format(why=done.unconfined))
        return lines

    def _preview(self, images: Mapping[str, Any] | None, context: ToolContext) -> str:
        """The views as one image kept with the session, for the window's row; its path,
        or "" when nothing was drawn."""
        if not images:
            # The picture took the process down after the file was saved.
            self._engine = "cycles"
            return ""
        if images.get("engine") and images["engine"] != self._engine:
            self._engine = str(images["engine"])
        data = _composed(images, _PREVIEW_TILE)
        if data is None:
            return ""
        try:
            return str(context.artifacts.stash_bytes(data, suffix=".png", kind="image").path)
        except OSError:
            return ""

    # -- read, look -----------------------------------------------------------------------

    def _read(self, path: Path, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        if (missing := _missing(path)) is not None:
            return missing
        wanted = arguments.get("object")
        wanted = wanted.strip() if isinstance(wanted, str) else ""
        timeout = _seconds(arguments.get("timeout"), program.RUN_SECONDS)
        if isinstance(timeout, ToolResult):
            return timeout
        window = self._window(path)
        if window is not None:
            result = self._ask(
                window, "read", path, context, options={"object": wanted}, timeout=timeout
            )
            if isinstance(result, ToolResult):
                return result
            if (wrong := self._wrong_file(path, result)) is not None:
                return wrong
        else:
            done = self._call(
                "read", context, blend=path, options={"object": wanted}, timeout=timeout
            )
            if done.error is not None:
                return done.error
            result = done.result or {}
        scene = result.get("scene") or {"objects": {}}
        error = result.get("error") or {}
        if result.get("scene") is not None and error.get("type") != "FileError":
            # The whole scene was read, even when the object asked for is not in it. What
            # a window shows with changes not saved is not the file: then the file counts
            # as not read, and a call that changes it without the window is refused.
            if window is not None and (result.get("window") or {}).get("dirty"):
                self._seen.pop(path, None)
            else:
                self._note_seen(path)
        if not result.get("ok"):
            return _unreadable(path, result, scene)
        lines = [f"{path} (Blender {result.get('blender', '?')}): "
                 f"{len(scene['objects'])} objects."]
        if window is not None:
            lines.append(_window_line(result.get("window") or {}))
        if wanted:
            if wanted not in scene["objects"]:
                return _unreadable(
                    path, {"error": {"message": f"no object is called {wanted!r}"}}, scene
                )
            lines.append(report.object_line(wanted, scene["objects"][wanted]))
            lines += report.detail_lines(result.get("detail") or {})
            return ToolResult(content="\n".join(lines))
        lines += report.scene_lines(scene, limit=60)
        lines += report.check_lines(result.get("checks") or ())
        if scene.get("camera"):
            lines.append(f"Camera in use: {scene['camera']}.")
        return ToolResult(content="\n".join(lines))

    def _look(self, path: Path, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        if (missing := _missing(path)) is not None:
            return missing
        try:
            views = _listed(arguments.get("views"), "views") or list(_DEFAULT_VIEWS)
            names = _listed(arguments.get("objects"), "objects")
        except ValueError as exc:
            return ToolResult.error(str(exc), "invalid_arguments")
        if _WINDOW_VIEW in views:
            if len(set(views)) > 1 or names or arguments.get("shading"):
                return ToolResult.error(
                    f"`views` {_WINDOW_VIEW} is the person's own viewport and is asked for "
                    "alone, with no `objects` or `shading`. Call look twice: once with "
                    f"[\"{_WINDOW_VIEW}\"], once with the fixed views.",
                    "invalid_arguments",
                )
            return self._look_at_window(path, context)
        unknown = [view for view in views if view not in _VIEWS]
        if unknown:
            return ToolResult.error(
                f"`views` are among: {', '.join(_VIEWS)}, or {_WINDOW_VIEW} alone for the "
                f"person's own viewport; got {', '.join(unknown)}.",
                "invalid_arguments",
            )
        views = list(dict.fromkeys(views))
        shading = str(arguments.get("shading") or "solid").strip().lower()
        if shading not in {"solid", "rendered"}:
            return ToolResult.error("`shading` is solid or rendered.", "invalid_arguments")
        timeout = _seconds(arguments.get("timeout"), program.RUN_SECONDS)
        if isinstance(timeout, ToolResult):
            return timeout
        size = _LOOK_SINGLE if len(views) == 1 else _LOOK_TILE
        current = self._current(path, context)
        if isinstance(current, ToolResult):
            return current
        source, copy = current

        def draw(engine: str) -> _Done:
            return self._call(
                "look", context, blend=source, timeout=timeout,
                options={
                    "preview": True, "views": views, "objects": names or None, "size": size,
                    "engine": engine,
                },
            )

        try:
            done = draw("eevee" if shading == "rendered" else self._engine)
            result = done.result or {}
            if (
                done.error is None and result.get("ok") and done.images is None
                and shading == "solid" and self._engine != "cycles"
            ):
                # Drawing took the process down: the views are drawn by Cycles from now on.
                self._engine = "cycles"
                done = draw(self._engine)
        finally:
            if copy is not None:
                with contextlib.suppress(OSError):
                    copy.unlink()
        if done.error is not None:
            return done.error
        result = done.result or {}
        scene = result.get("scene") or {"objects": {}}
        if not result.get("ok"):
            return _unreadable(path, result, scene)
        images = done.images or {}
        if images.get("engine") and shading == "solid" and images["engine"] != self._engine:
            self._engine = str(images["engine"])
        data = _composed(images, size)
        if data is None:
            said = f" Blender's last output:\n{done.output}" if done.output else ""
            return ToolResult.error(
                f"Blender drew nothing of {path}: "
                f"{images.get('reason') or 'the picture could not be made'}. The scene has "
                f"{len(scene['objects'])} objects; read it with action read.{said}",
                "no_picture",
            )
        drawn = [view for view, _bytes in images.get("data", ())]
        block, marker = result_image(context.artifacts, data, name="blender views")
        lines = [marker, sheet.layout(drawn)]
        if names:
            lines.append(f"Only: {', '.join(names)}.")
        total = report.whole({
            name: entry for name, entry in scene["objects"].items()
            if not names or name in names
        })
        if total:
            lines.append(total)
        if shading == "rendered" and images.get("engine") == "cycles":
            lines.append("Drawn by Cycles on the CPU: EEVEE could not draw here.")
        if copy is not None:
            lines.append("Drawn from the person's Blender as it is now, unsaved changes included.")
        metadata: dict[str, Any] = {"views": drawn, "engine": images.get("engine", "")}
        if block is not None:
            # The window's row shows what the model was shown.
            metadata["preview"] = block.path
        return ToolResult(
            content="\n".join(lines), images=(block,) if block is not None else (),
            metadata=metadata,
        )

    def _look_at_window(self, path: Path, context: ToolContext) -> ToolResult:
        """The 3D viewport of the person's Blender, as they see it."""
        window = self._window(path)
        if window is None:
            return ToolResult.error(
                f"`views` {_WINDOW_VIEW} is the person's own viewport, and no Blender "
                f"window the tool opened holds {path}. Call action open first, or leave "
                "`views` out for the fixed views.",
                "no_window",
            )
        shot = window.folder / f"shot-{os.urandom(4).hex()}.png"
        answer = self._ask(window, "shot", path, context, options={"to": str(shot)})
        if isinstance(answer, ToolResult) or (
            wrong := self._wrong_file(path, answer)
        ) is not None:
            # The window may still write it after the wait; it removes a shot nobody
            # waits for, and this one goes now if it is there.
            with contextlib.suppress(OSError):
                shot.unlink()
            return answer if isinstance(answer, ToolResult) else wrong
        try:
            data = shot.read_bytes()
        except OSError:
            return ToolResult.error(
                "The person's Blender did not give a picture of its viewport.", "no_picture"
            )
        finally:
            with contextlib.suppress(OSError):
                shot.unlink()
        block, marker = result_image(
            context.artifacts, sheet.shrink(data, _SHOWN_WIDTH), name="blender viewport"
        )
        lines = [marker, "The person's 3D viewport as they see it now, from their own angle.",
                 _window_line(answer.get("window") or {})]
        metadata: dict[str, Any] = {"views": [_WINDOW_VIEW]}
        if block is not None:
            metadata["preview"] = block.path
        return ToolResult(
            content="\n".join(lines), images=(block,) if block is not None else (),
            metadata=metadata,
        )

    # -- render, import, export -----------------------------------------------------------

    def _render(self, path: Path, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        if (missing := _missing(path)) is not None:
            return missing
        given = arguments.get("output")
        raw = _text(given)
        if raw is None and given not in (None, ""):
            return ToolResult.error(
                "`output` is the .png file to write, e.g. `renders/chair.png`.",
                "invalid_arguments",
            )
        output = (
            resolve_path(context.project_root, raw) if raw is not None
            else self._render_name(path)
        )
        if output.suffix.lower() != ".png":
            return ToolResult.error(
                f"`output` must end in .png; got `{output.name}`.", "invalid_arguments"
            )
        if (refused := _outside(output, context.project_root)) is not None:
            return refused
        engine = str(arguments.get("engine") or "eevee").strip().lower()
        if engine not in {"eevee", "cycles"}:
            return ToolResult.error("`engine` is eevee or cycles.", "invalid_arguments")
        try:
            width = _whole(arguments.get("width"), 1280, 16, _MAX_SIDE, "`width`")
            height = _whole(arguments.get("height"), 720, 16, _MAX_SIDE, "`height`")
            samples = _whole(arguments.get("samples"), 0, 1, 4096, "`samples`") or None
        except ValueError as exc:
            return ToolResult.error(str(exc), "invalid_arguments")
        timeout = _seconds(arguments.get("timeout"), _RENDER_SECONDS)
        if isinstance(timeout, ToolResult):
            return timeout
        camera = arguments.get("camera")
        try:
            created = files.make_parents(output.parent)
        except OSError as exc:
            return ToolResult.error(unwritable_message(output, exc), "unwritable")
        current = self._current(path, context)
        if isinstance(current, ToolResult):
            files.remove_empty(created)
            return current
        source, copy = current
        done = self._call(
            "render", context, blend=source, timeout=timeout, writes_project=True,
            protect=(path,),
            options={
                "output": str(output), "engine": engine, "samples": samples, "width": width,
                "height": height,
                "camera": camera.strip() if isinstance(camera, str) and camera.strip() else None,
            },
            unchanged="Nothing was rendered.",
        )
        if copy is not None:
            with contextlib.suppress(OSError):
                copy.unlink()
        if done.error is not None:
            files.remove_empty(created)
            if done.error.error_kind == "blender_failed" and engine == "eevee":
                # EEVEE needs a GPU that works here; Cycles draws on the CPU.
                return _with_line(done.error, "EEVEE may not run here: try `engine` cycles.")
            return done.error
        result = done.result or {}
        rendered = result.get("render") or {}
        if not result.get("ok"):
            files.remove_empty(created)
            if result.get("error"):
                return _unreadable(path, result, result.get("scene") or {"objects": {}})
            why = rendered.get("reason") or "the render failed"
            if rendered.get("cameras") is not None:
                why += f". Cameras there are: {', '.join(rendered['cameras']) or 'none'}"
            return ToolResult.error(f"Nothing was rendered: {why}.", "render_failed")
        try:
            data = output.read_bytes()
        except OSError as exc:
            return ToolResult.error(unwritable_message(output, exc), "render_failed")
        self._rendered.add(output)
        lines = [
            f"Rendered {output} ({width}x{height}, {rendered.get('engine', engine)}, "
            f"{len(data):,} bytes) by camera {rendered.get('camera', '?')}."
        ]
        notes = rendered.get("notes") or ()
        if "no_camera" in notes:
            lines.append(
                "The scene has no camera, so this is a three-quarter view. To choose the "
                "view, add one: `kit.camera(\"Camera\", at=(3, -3, 2), target=(0, 0, 0.5))`."
            )
        if "no_light" in notes:
            lines.append(
                "The scene has no light, so this is lit by a plain sky. Add lights with "
                "`kit.light(...)`, or a sky with `kit.world(...)`."
            )
        if rendered.get("engine") == "cycles" and engine == "eevee":
            lines.append("Drawn by Cycles on the CPU: EEVEE could not draw here.")
        block, marker = result_image(
            context.artifacts, sheet.shrink(data, _SHOWN_WIDTH), name="render"
        )
        lines.append(marker)
        rendered_metadata: dict[str, Any] = {
            "output": str(output), "bytes": len(data), **_UNCHANGED,
        }
        if block is not None:
            rendered_metadata["preview"] = block.path
        return ToolResult(
            content="\n".join(lines), images=(block,) if block is not None else (),
            metadata=rendered_metadata, files_touched=(str(output),),
        )

    def _render_name(self, path: Path) -> Path:
        """Where a render with no `output` goes: `NAME.png` beside the file, unless a file
        this session did not render is there (a photo, a texture); then the first free
        `NAME-render.png`, `NAME-render-2.png`..."""
        first = path.with_suffix(".png")
        if not first.exists() or first in self._rendered:
            return first
        number = 1
        while True:
            suffix = "-render" if number == 1 else f"-render-{number}"
            candidate = path.with_name(f"{path.stem}{suffix}.png")
            if not candidate.exists() or candidate in self._rendered:
                return candidate
            number += 1

    def _import(
        self, path: Path, arguments: Mapping[str, Any], context: ToolContext, *,
        ground: bool = False,
    ) -> ToolResult:
        """``ground``: set it on the ground at the origin even when it is not resized (a
        generated mesh, whose own origin is its centre)."""
        if (refused := _outside(path, context.project_root)) is not None:
            return refused
        raw = _text(arguments.get("source"))
        if raw is None:
            return ToolResult.error(
                "import needs `source`, the model file to bring in (.glb, .obj, .fbx, "
                ".stl, .ply, .usd).",
                "invalid_arguments",
            )
        source = resolve_path(context.project_root, raw)
        if not source.is_file():
            return ToolResult.error(
                f"`source` {source} does not exist. Ask the person where the model is.",
                "not_found",
            )
        if source.suffix.lower() not in _MODELS:
            return ToolResult.error(
                f"`source` is a {source.suffix or 'file with no extension'}; import reads "
                f"{', '.join(_MODELS[:10])}.",
                "invalid_arguments",
            )
        existed = path.is_file()
        name = arguments.get("name")
        try:
            scale_to = _positive(arguments.get("scale_to"), "`scale_to`")
        except ValueError as exc:
            return ToolResult.error(str(exc), "invalid_arguments")
        timeout = _seconds(arguments.get("timeout"), program.RUN_SECONDS)
        if isinstance(timeout, ToolResult):
            return timeout
        if existed and (window := self._window(path)) is not None:
            # The model comes into the window the person has open.
            result = self._ask(
                window, "import", path, context, timeout=timeout, changes=True,
                options={
                    "source": str(source), "scale_to": scale_to,
                    "name": name.strip() if isinstance(name, str) and name.strip() else None,
                    "at": [0.0, 0.0, 0.0] if scale_to or ground else None,
                },
            )
            if isinstance(result, ToolResult):
                return result
            if not result.get("ok"):
                if (wrong := self._wrong_file(path, result)) is not None:
                    return wrong
                unchanged = (
                    "What the import had brought in could NOT be undone: read the scene "
                    "before going on." if result.get("undone") is False
                    else "Nothing changed in the person's Blender."
                )
                if result.get("undone") is False:
                    self._seen.pop(path, None)
                return _transfer_failed(result, source, unchanged, "import")
            done = self._live_done(path, result, context, verb=f"Imported {source.name} into")
            return _with_line(done, _name_taken(result))
        if existed and (unread := self._unread(path)) is not None:
            return unread
        try:
            change = files.Change(path, self._cache_dir())
        except OSError as exc:
            return ToolResult.error(unwritable_message(path, exc), "unwritable")
        unchanged = "The file was not changed." if existed else "No file was written."
        with change:
            done = self._call(
                "import", context, blend=path if existed else None, save_to=change.scratch,
                timeout=timeout, writes_project=True, reads=(source,), protect=(path,),
                unchanged=unchanged,
                options={
                    "source": str(source), "scale_to": scale_to,
                    "name": name.strip() if isinstance(name, str) and name.strip() else None,
                    "at": [0.0, 0.0, 0.0] if scale_to or ground else None,
                    "preview": True, "size": _PREVIEW_TILE, "engine": self._engine,
                },
            )
            change.confined = done.confined
            if done.error is not None:
                return _with_note(done.error, change.abandon())
            result = done.result or {}
            if not result.get("ok"):
                return _with_note(
                    _transfer_failed(result, source, unchanged, "import"), change.abandon()
                )
            committed = self._commit(change, path, unchanged, "Import again.")
            if isinstance(committed, ToolResult):
                return committed
        self._note_seen(path)
        scene = result.get("scene") or {"objects": {}}
        came = (result.get("changes") or {}).get("created") or []
        lines = [
            f"Imported {source.name} into {path} (Blender {result.get('blender', '?')}): "
            f"{len(came)} new objects."
        ]
        lines += report.scene_lines(
            {"objects": {name: scene["objects"][name] for name in came
                         if name in scene["objects"]}},
        )
        lines += report.check_lines(result.get("checks") or ())
        if taken := _name_taken(result):
            lines.append(taken)
        if not scale_to and not ground:
            lines.append(
                "It came in at the size the file gave it. To resize it, import with "
                "`scale_to`, or use `kit.resize` in a run."
            )
        lines += self._after(done, change)
        metadata: dict[str, Any] = {
            "created": not existed, "objects": len(scene["objects"]), **_CHANGED,
        }
        preview = "" if done.late else self._preview(done.images, context)
        if preview:
            metadata["preview"] = preview
        finished = ToolResult(
            content="\n".join(lines), metadata=metadata, files_touched=(str(path),)
        )
        if arguments.get("open") is True:
            return _joined(finished, self._open(path, arguments, context))
        return finished

    def _generate(
        self, path: Path, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        """A mesh from an image by TRELLIS, run in the component's own Python on the GPU,
        then imported as `import` brings a model file in."""
        if (refused := _outside(path, context.project_root)) is not None:
            return refused
        if chosen := self._elsewhere():
            return ToolResult.error(
                f"The person chose {chosen} for 3D models. Call the `generate` tool with kind "
                "model3d (and `image`, when there is a picture), then import the file it saves "
                "here with `source`.",
                "made_elsewhere",
            )
        raw = _text(arguments.get("image"))
        if raw is None:
            return ToolResult.error(
                "generate needs `image`: a picture of one object (.png, .jpg, .webp), in "
                "the project or one the person attached.",
                "invalid_arguments",
            )
        image = resolve_path(context.project_root, raw)
        if not image.is_file():
            return ToolResult.error(
                f"`image` {image} does not exist. Ask the person for the picture, or "
                "where it is.",
                "not_found",
            )
        if image.suffix.lower() not in generator.IMAGES:
            return ToolResult.error(
                f"`image` is a {image.suffix or 'file with no extension'}; generate reads "
                f"{', '.join(generator.IMAGES)}.",
                "invalid_arguments",
            )
        try:
            scale_to = _positive(arguments.get("scale_to"), "`scale_to`")
            seed = _whole(arguments.get("seed"), 1, 0, 2**31 - 1, "`seed`")
            steps = _whole(arguments.get("steps"), 25, 5, 50, "`steps`")
        except ValueError as exc:
            return ToolResult.error(str(exc), "invalid_arguments")
        timeout = _seconds(arguments.get("timeout"), generator.SECONDS)
        if isinstance(timeout, ToolResult):
            return timeout
        if self._find() is None:
            return ToolResult.error(program.MISSING, "no_blender")
        gpu = self._gpu()
        if gpu is None:
            return ToolResult.error(
                "generate runs on an NVIDIA graphics card, and nvidia-smi sees none on this "
                "machine. Nothing was generated. Build the model with run instead, and tell "
                "the person generate is not available here.",
                "no_gpu",
            )
        if gpu.total_mib < generator.NEED_MIB:
            return ToolResult.error(
                f"generate needs a graphics card with at least "
                f"{generator.NEED_MIB / 1024:.1f} GB; this one ({gpu.name}) has "
                f"{gpu.total_mib / 1024:.1f} GB. Nothing was generated. Build the model with "
                "run instead.",
                "no_gpu",
            )
        setup = self._setup()
        if setup is None:
            return self._not_installed(context)
        existed = path.is_file()
        if existed and self._window(path) is None and (unread := self._unread(path)) is not None:
            return unread
        notes: list[str] = []
        if gpu.free_mib < generator.NEED_MIB and self._free_gpu is not None:
            # The model this core serves gives the card back; it loads again by itself
            # with the next request.
            said = self._free_gpu(generator.UNLOAD_WAIT)
            if said:
                notes.append(said)
                deadline = time.monotonic() + generator.FREED_WAIT
                while True:
                    gpu = self._gpu() or gpu
                    if gpu.free_mib >= generator.NEED_MIB or time.monotonic() >= deadline:
                        break
                    if context.cancel.cancelled:
                        return ToolResult.error("Stopped before anything was generated.",
                                                "cancelled")
                    time.sleep(0.5)
        if gpu.free_mib < generator.NEED_MIB:
            return ToolResult.error(
                f"The graphics card has {gpu.free_mib / 1024:.1f} GB free of "
                f"{gpu.total_mib / 1024:.1f} GB; generate needs "
                f"{generator.NEED_MIB / 1024:.1f} GB. Nothing was generated. "
                f"{generator.holders_line(gpu)} " + (" ".join(notes) + " " if notes else "")
                + "Ask the person to close what they can (a game, another model), then call "
                "generate again.",
                "gpu_busy",
            )
        folder = self._cache_dir() / "generate" / os.urandom(8).hex()
        try:
            folder.mkdir(parents=True)
            job_file, mesh, answer_file = generator.job(
                folder, setup, image, seed=seed, steps=steps
            )
        except OSError as exc:
            shutil.rmtree(folder, ignore_errors=True)
            return ToolResult.error(unwritable_message(folder, exc), "unwritable")
        keep = False
        try:
            started = time.monotonic()
            ran = self._generate_runner(
                generator.command(setup, job_file), timeout=timeout, cancel=context.cancel,
                env=generator.environment(gpu.free_mib),
            )
            took = time.monotonic() - started
            cap = max(1.0, (gpu.free_mib - generator.HEADROOM_MIB) / 1024)
            if ran.status == -1:
                return ToolResult.error("Stopped. Nothing was generated.", "cancelled")
            if ran.status == -2:
                return ToolResult.error(
                    f"The generator did not finish in {int(timeout)} s and was stopped. "
                    "Nothing was generated. The first run after a restart loads about 4 GB "
                    "of models; pass a larger `timeout` (up to "
                    f"{int(program.MAX_SECONDS)}).",
                    "timeout",
                )
            done = generator.answer(answer_file)
            if done is None:
                tail = ran.output.strip()[-_TAIL:]
                return ToolResult.error(
                    f"The generator ended without an answer (exit status {ran.status}). "
                    f"Nothing was generated. Its last output:\n{tail or '(none)'}",
                    "generator_failed",
                )
            if not done.get("ok") or not mesh.is_file():
                text, kind = generator.failure(done, cap)
                return ToolResult.error(" ".join([text, *notes]), kind)
            name = arguments.get("name")
            imported = self._import(
                path,
                {
                    "source": str(mesh),
                    "name": name if isinstance(name, str) and name.strip() else image.stem,
                    "scale_to": scale_to,
                    "open": arguments.get("open"),
                },
                context,
                ground=True,
            )
            if imported.is_error:
                keep = True
                return _with_note(imported, (
                    f"The generated mesh is kept at {mesh}: import it with `source` instead "
                    "of generating it again."
                ))
            lines = [generator.summary(done, image.name, took), *notes]
            if not scale_to:
                lines.append(
                    "It is about 1 m on its longest side, standing on the ground at the "
                    "origin: generate again with `scale_to`, or use `kit.resize` in a run, "
                    "to give it its real size."
                )
            seconds = done.get("seconds") or {}
            return ToolResult(
                content="\n".join([*lines, imported.content]),
                metadata={
                    **imported.metadata,
                    "generated": {
                        "seconds": round(took, 1),
                        "load_seconds": seconds.get("load"),
                        "peak_gb": done.get("peak"),
                        "faces": done.get("faces"),
                        "voxels": done.get("voxels"),
                        "seed": seed,
                        "steps": steps,
                    },
                },
                files_touched=imported.files_touched,
                images=imported.images,
            )
        finally:
            if not keep:
                shutil.rmtree(folder, ignore_errors=True)

    def _not_installed(self, context: ToolContext) -> ToolResult:
        """The generator is not installed: the person's card, where there is a window."""
        capabilities = context.capabilities
        if capabilities is None:
            return ToolResult.error(
                "The 3D generator (TRELLIS) is not installed, and only the person can "
                "install it, from Cogito's app. Nothing was generated. Tell them, and build "
                "the model with run meanwhile.",
                "generator_missing",
            )
        found = capabilities.need(generator.CAPABILITY)
        kind = getattr(found, "kind", "")
        reason = getattr(found, "reason", "")
        if kind == "proposed":
            return ToolResult.error(
                "The 3D generator (TRELLIS) is not installed. The person has just been shown "
                "a card to install it: about 9 GB to download and 13 GB on disk. Nothing was "
                "generated. Tell them so in a sentence and stop here; call generate again "
                "once they say it is installed.",
                INSTALL_OFFERED,
            )
        if reason == "installing":
            return ToolResult.error(
                "The 3D generator is being installed now. Nothing was generated. Tell the "
                "person, and call generate again once it has finished.",
                INSTALL_RUNNING,
            )
        if reason == "declined":
            return ToolResult.error(
                "The person chose not to install the 3D generator. Nothing was generated. "
                "Build the model with run instead; do not ask again unless they bring it up.",
                "generator_declined",
            )
        if reason == "no_build_for_platform":
            return ToolResult.error(
                "The 3D generator runs on Linux on a 64-bit PC only, and this is not one. "
                "Nothing was generated. Build the model with run instead.",
                "generator_missing",
            )
        if kind == "available":
            return ToolResult.error(
                "The 3D generator's files are incomplete. Nothing was generated. Tell the "
                "person to remove it and install it again from Cogito's tools.",
                "generator_missing",
            )
        return ToolResult.error(
            "The 3D generator is not installed, and it cannot be offered now"
            + (f" ({reason})" if reason else "") + ". Nothing was generated. Tell the "
            "person, and build the model with run instead.",
            "generator_missing",
        )

    def _export(self, path: Path, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        if (missing := _missing(path)) is not None:
            return missing
        raw = _text(arguments.get("output"))
        if raw is None:
            return ToolResult.error(
                "export needs `output`, the file to write, e.g. `models/chair.glb` "
                "(.glb, .gltf, .fbx, .obj, .stl, .ply, .usd).",
                "invalid_arguments",
            )
        output = resolve_path(context.project_root, raw)
        if output.suffix.lower() not in _MODELS or output.suffix.lower() == ".svg":
            return ToolResult.error(
                f"`output` is a {output.suffix or 'file with no extension'}; export writes "
                ".glb, .gltf, .fbx, .obj, .stl, .ply, .usd, .usdz and .abc.",
                "invalid_arguments",
            )
        if (refused := _outside(output, context.project_root)) is not None:
            return refused
        try:
            names = _listed(arguments.get("objects"), "objects")
        except ValueError as exc:
            return ToolResult.error(str(exc), "invalid_arguments")
        timeout = _seconds(arguments.get("timeout"), program.RUN_SECONDS)
        if isinstance(timeout, ToolResult):
            return timeout
        try:
            created = files.make_parents(output.parent)
        except OSError as exc:
            return ToolResult.error(unwritable_message(output, exc), "unwritable")
        current = self._current(path, context)
        if isinstance(current, ToolResult):
            files.remove_empty(created)
            return current
        source, copy = current
        done = self._call(
            "export", context, blend=source, timeout=timeout, writes_project=True,
            protect=(path,), options={"output": str(output), "objects": names or None},
            unchanged="Nothing was exported.",
        )
        if copy is not None:
            with contextlib.suppress(OSError):
                copy.unlink()
        if done.error is not None:
            files.remove_empty(created)
            return done.error
        result = done.result or {}
        if not result.get("ok"):
            files.remove_empty(created)
            if result.get("error"):
                return _unreadable(path, result, result.get("scene") or {"objects": {}})
            return _transfer_failed(result, output, "Nothing was exported.", "export")
        sent = result.get("transfer") or {}
        written = sent.get("files") or []
        lines = [
            f"Exported {len(sent.get('objects') or ())} objects from {path} to "
            + ", ".join(f"{Path(item['path']).name} ({item['bytes']:,} bytes)" for item in written)
            + f": {sent.get('triangles', 0):,} triangles."
        ]
        if output.suffix.lower() == ".stl" and sent.get("open_edges"):
            lines.append(
                f"{sent['open_edges']:,} edges are open, so the mesh is not watertight and "
                "a 3D print of it may fail. Close the holes, or join parts with "
                "`kit.boolean(a, b, \"union\")`, and export again."
            )
        return ToolResult(
            content="\n".join(lines),
            metadata={
                "output": str(output), "triangles": sent.get("triangles", 0), **_UNCHANGED,
            },
            files_touched=tuple(str(item["path"]) for item in written),
        )

    # -- open -----------------------------------------------------------------------------

    def _open(self, path: Path, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        if (missing := _missing(path)) is not None:
            return missing
        install = self._find()
        if install is None:
            return ToolResult.error(program.MISSING, "no_blender")
        if self._window(path) is not None:
            return ToolResult(content=(
                f"Blender already has {path} open for the person, live: run, read and "
                "import work in that window."
            ))
        if live.opening(self._live_root(), path, self._alive):
            # A second Blender on the same file would take jobs in place of the first.
            return ToolResult(content=(
                f"Blender is still opening {path} for the person; it was started a moment "
                "ago and has not answered yet. Until it does, calls change the file without "
                "a window, and the window loads the file again when it changes."
            ))
        if install.sandboxed_by_itself and (unseen := _under_tmp([path])) is not None:
            return ToolResult.error(
                f"This Blender is a Flatpak, which has a /tmp of its own and cannot see "
                f"{unseen}. Move the project out of the temporary folder to open it.",
                "unreachable",
            )
        if os.name == "posix" and not (
            os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")
        ) and os.uname().sysname != "Darwin":
            return ToolResult.error(
                f"There is no desktop session to open Blender in. The file is at {path}; "
                "the person can open it themselves.",
                "no_desktop",
            )
        try:
            bridge = program.driver_folder(self._cache_dir()) / "inblender" / "bridge.py"
            folder = live.new_folder(self._live_root())
        except OSError as exc:
            return ToolResult.error(unwritable_message(self._cache_dir(), exc), "unwritable")
        ran = self._runner(
            program.open_command(install, path, bridge, folder), timeout=program.OPEN_WAIT,
            detach=True,
        )
        if ran.status not in (None, 0):
            shutil.rmtree(folder, ignore_errors=True)
            return ToolResult.error(
                f"Blender closed at once (exit status {ran.status}). Its output:\n"
                f"{ran.output.strip()[-_TAIL:] or '(none)'}",
                "open_failed",
            )
        if ran.pid:
            # The process as this side sees it: a Flatpak's bridge sees other pids.
            with contextlib.suppress(OSError):
                live.mark_started(folder, ran.pid, path)
        # Its first heartbeat says the window is taking jobs: the next call goes to it.
        ready = live.wait_for(
            self._live_root(), folder, self._alive, context.cancel, self._starting
        )
        if ready is None:
            return ToolResult(content=(
                f"Blender is opening {path} for the person, but it has not answered yet. "
                "Until it does, calls change the file without a window, and the window "
                "loads the file again when it changes."
            ))
        return ToolResult(content=(
            f"Blender has {path} open for the person, live: from now on run, read and "
            "import work in that window. The person watches each change and can undo it "
            "with Ctrl+Z; what they change there, you see with read. When they close "
            "Blender, calls go back to changing the file without a window."
        ))

    # -- live: the person's Blender window ------------------------------------------------

    def _live_root(self) -> Path:
        return self._cache_dir() / "live"

    def _window(self, path: Path) -> live.Window | None:
        """The Blender window the tool opened that holds ``path`` now, if there is one."""
        return live.holding(self._live_root(), path, self._alive)

    def _ask(
        self,
        window: live.Window,
        action: str,
        path: Path,
        context: ToolContext,
        *,
        options: Mapping[str, Any] | None = None,
        script: str | None = None,
        timeout: float = 60.0,
        changes: bool = False,
    ) -> dict[str, Any] | ToolResult:
        """One job for the window, and its answer; or why there is none. ``changes`` says
        the job changes the scene (a run, an import): one the window took and did not
        answer may still land."""
        closed = (
            f"The person's Blender that held {path} closed or crashed while the call "
            "waited: nothing was saved by it. Calls now change the file without a window; "
            "read it first."
        )
        if not window.answering:
            if window.busy:
                return ToolResult.error(
                    f"The person's Blender has {path} open and is still working on an "
                    "earlier call of this tool, or is frozen. Try again in a moment, and "
                    "read the scene before changing it.",
                    "window_busy",
                )
            return ToolResult.error(
                f"The person's Blender has {path} open but is not answering now: it is busy "
                "with something of theirs, or frozen. Try again in a moment. Once they close "
                "it, calls change the file without a window.",
                "window_busy",
            )
        try:
            answer = live.ask(
                window, action, options=options, script=script, timeout=timeout,
                cancel=context.cancel, file=path, alive=self._alive,
            )
        except live.WindowGone:
            self._seen.pop(path, None)
            return ToolResult.error(closed, "window_closed")
        except live.NoAnswer as missed:
            if context.cancel.cancelled:
                return ToolResult.error(
                    "Stopped. The person's Blender did not confirm it: the script may "
                    "still be running there.",
                    "cancelled",
                )
            if missed.taken:
                if changes:
                    # Its change may still be made and saved: it is not sent blind again.
                    self._seen.pop(path, None)
                    return ToolResult.error(
                        f"The person's Blender took the call but did not answer within "
                        f"{int(timeout + live.GRACE)} s. It may still be running there, and "
                        "may still save its change. Read the scene (action read) before "
                        "sending it again.",
                        "no_answer",
                    )
                return ToolResult.error(
                    f"The person's Blender took the call but did not answer within "
                    f"{int(timeout + live.GRACE)} s: it is working on something long, or "
                    "is frozen. Try again in a moment.",
                    "no_answer",
                )
            return ToolResult.error(
                f"The person's Blender has {path} open but did not take the call: it is "
                "busy with something of theirs, or frozen. Nothing was done. Try again in a "
                "moment.",
                "window_busy",
            )
        except OSError as exc:
            return ToolResult.error(unwritable_message(window.folder, exc), "unwritable")
        if answer.get("busy"):
            return ToolResult.error(
                f"The person's Blender is {answer['busy']} and takes no call until it is "
                "done. Try again in a moment.",
                "window_busy",
            )
        return answer

    def _wrong_file(self, path: Path, result: Mapping[str, Any]) -> ToolResult | None:
        """The error for a job the window refused because it holds another file now."""
        error = result.get("error") or {}
        if error.get("type") != "WrongFile" and "wrong_file" not in result:
            return None
        held = result.get("wrong_file") or (result.get("window") or {}).get("file") or ""
        return ToolResult.error(
            f"The person's Blender holds {held or 'an unsaved scene'} now, not {path}: the "
            "person opened another file there. Nothing was done. Call again: with no window "
            "on it, the call changes the file directly (read it first).",
            "window_moved",
        )

    def _run_live(
        self,
        window: live.Window,
        path: Path,
        script: str,
        context: ToolContext,
        timeout: float,
        *,
        reset: bool,
    ) -> ToolResult:
        """Run the script in the person's window: one step they can undo, taken back by
        itself when the script fails, saved when it ends."""
        result = self._ask(
            window, "run", path, context, script=script, timeout=timeout, changes=True,
            options={"reset": reset},
        )
        if isinstance(result, ToolResult):
            return result
        if not result.get("ok"):
            if (wrong := self._wrong_file(path, result)) is not None:
                return wrong
            if result.get("undone") is False or "file_changed" in result:
                self._seen.pop(path, None)
            return _live_failure(result, timeout)
        return self._live_done(path, result, context, verb="Changed")

    def _live_done(
        self, path: Path, result: Mapping[str, Any], context: ToolContext, *, verb: str
    ) -> ToolResult:
        changes = result.get("changes") or {}
        touched = [*changes.get("created", ()), *changes.get("changed", ())]
        scene = result.get("scene") or {"objects": {}}
        held = (result.get("window") or {}).get("file")
        # Saved means saved to this file: not one the script moved the window to.
        moved = "file_changed" in result or (
            bool(held) and os.path.realpath(str(held)) != os.path.realpath(path)
        )
        saved = result.get("saved") is True and not moved
        lines = [
            f"{verb} {path} live, in the person's Blender ({result.get('blender', '?')}): "
            f"{len(scene['objects'])} objects. "
            + ("Saved." if saved else "" if moved
               else "Blender could not save it: it is only in the window.")
        ]
        if result.get("was_mode") not in (None, "OBJECT"):
            lines.append(
                f"The person was in {str(result['was_mode']).replace('_', ' ').title()}; "
                "the window is in Object Mode now."
            )
        lines += report.change_lines(changes)
        lines += report.check_lines(result.get("checks") or ())
        lines += report.scene_lines(scene, first=touched)
        said = report.printed(str(result.get("printed") or ""))
        if said:
            lines += ["Printed:", said]
        if moved:
            self._seen.pop(path, None)
            lines.append(
                f"The window holds {held or 'an unsaved scene'} now, not {path}: {path} "
                "was not changed. Read it before changing it again."
            )
        else:
            lines.append("The person saw it happen and can undo it with Ctrl+Z.")
        metadata: dict[str, Any] = {
            "live": True, "objects": len(scene["objects"]),
            "blender": result.get("blender", ""), **_CHANGED,
        }
        if saved:
            self._note_seen(path)
            # The picture for the thread, drawn from the file the window just saved.
            done = self._call(
                "look", context, blend=path,
                options={"preview": True, "size": _PREVIEW_TILE, "engine": self._engine},
            )
            preview = self._preview(done.images, context) if done.error is None else ""
            if preview:
                metadata["preview"] = preview
        return ToolResult(
            content="\n".join(lines), metadata=metadata,
            files_touched=() if moved else (str(path),),
        )

    def _current(
        self, path: Path, context: ToolContext
    ) -> tuple[Path, Path | None] | ToolResult:
        """The file to read for what the person sees now: the file itself, or, when a
        window holds it with changes that are not saved, a copy the window writes of its
        scene as it is. The second path is that copy, to remove after."""
        window = self._window(path)
        if window is None or not window.dirty:
            return path, None
        copy = window.folder / f"now-{os.urandom(4).hex()}.blend"
        answer = self._ask(window, "copy", path, context, options={"to": str(copy)})
        if isinstance(answer, ToolResult) or not answer.get("ok") or not copy.is_file():
            # A copy the window wrote after the wait, or half of one, goes too.
            with contextlib.suppress(OSError):
                copy.unlink()
            if isinstance(answer, ToolResult):
                return answer
            if (wrong := self._wrong_file(path, answer)) is not None:
                return wrong
            return path, None
        return copy, copy

    def _note_seen(self, path: Path) -> None:
        seen = files.stamp(path)
        if seen is not None:
            self._seen[path] = seen


# -- arguments ----------------------------------------------------------------------------


def _listed(raw: Any, what: str) -> list[str]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], str):
        # The loop wraps a string sent for a list in a list of one (`provider.repair`):
        # "Seat, Leg1" arrives as ["Seat, Leg1"], and is read as the model meant it.
        raw = raw[0]
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("["):
            import json

            try:
                raw = json.loads(text)
            except ValueError:
                raise ValueError(f"`{what}` is a list of names.") from None
        else:
            raw = [part.strip() for part in text.split(",")]
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ValueError(f"`{what}` is a list of names.")
    return [item.strip() for item in raw if item.strip()]


def _whole(raw: Any, default: int, low: int, high: int, what: str) -> int:
    if raw is None or raw == "":
        return default
    try:
        value = int(float(raw))
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{what} is a whole number from {low} to {high}.") from None
    if isinstance(raw, bool) or not low <= value <= high:
        raise ValueError(f"{what} is a whole number from {low} to {high}.")
    return value


def _positive(raw: Any, what: str) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{what} is a number of metres above 0.") from None
    if isinstance(raw, bool) or not 0 < value < 1e6:
        raise ValueError(f"{what} is a number of metres above 0.")
    return value


def _seconds(raw: Any, default: float) -> float | ToolResult:
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        value = -1.0
    if isinstance(raw, bool) or not 5 <= value <= program.MAX_SECONDS:
        return ToolResult.error(
            f"`timeout` is a number of seconds from 5 to {int(program.MAX_SECONDS)}.",
            "invalid_arguments",
        )
    return value


# -- files --------------------------------------------------------------------------------


def _text(value: Any) -> str | None:
    """A path or a name as the model gave it: text with something in it and no NUL, which
    no file system takes; None for anything else."""
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return None
    return value.strip()


def _under_tmp(paths: list[Path]) -> Path | None:
    """The first of ``paths`` that lives under the temporary directory, or None."""
    try:
        temporary = Path(tempfile.gettempdir()).resolve()
    except OSError:
        return None
    for path in paths:
        try:
            if temporary in path.resolve().parents:
                return path
        except OSError:
            continue
    return None


def _tiles(tiles: Any) -> list[tuple[str, bytes]]:
    """Each drawn view's bytes; a view that cannot be read is left out."""
    found = []
    for tile in tiles:
        with contextlib.suppress(OSError, KeyError, TypeError):
            found.append((tile["view"], Path(tile["path"]).read_bytes()))
    return found


def _own_folders(cache: Path, driver: Path, project: Path) -> list[Path]:
    """The tool's own folders a call that writes ``project`` must not write, where the
    cache is inside it (the home folder opened as the project): the driver the next call
    and the person's window run, the windows' job folders, the kept files, and the API
    written down. Each is made first, since a bind needs it to exist."""
    try:
        if project not in cache.resolve().parents and cache.resolve() != project:
            return []
    except OSError:
        return []
    folders = [driver]
    for name in ("live", "held"):
        folder = cache / name
        with contextlib.suppress(OSError):
            folder.mkdir(parents=True, exist_ok=True)
            folders.append(folder)
    with contextlib.suppress(OSError):
        folders += sorted(cache.glob("api-*.json.gz"))
    return folders


def _missing(path: Path) -> ToolResult | None:
    if path.is_file():
        return None
    return ToolResult.error(
        f"{path} does not exist. Create it with action run.", "not_found"
    )


def _outside(path: Path, project_root: Path) -> ToolResult | None:
    """A refusal when ``path`` is not a file this tool may write, else None."""
    try:
        resolved = path.resolve()
        project = Path(project_root).resolve()
    except (OSError, ValueError) as exc:
        return ToolResult.error(
            f"{path!s} cannot be used as a path ({exc}).", "invalid_arguments"
        )
    if project not in resolved.parents:
        return ToolResult.error(
            f"{path} is outside the project folder ({project}). The blender tool writes "
            "inside it only, e.g. `models/chair.blend`.",
            "outside_project",
        )
    if PROJECT_DIRNAME in resolved.relative_to(project).parts:
        return ToolResult.error(
            f"{path} is inside {PROJECT_DIRNAME}, which holds the session's own record. "
            "Choose another folder, e.g. `models/`.",
            "outside_project",
        )
    return None


# -- results ------------------------------------------------------------------------------


def _composed(images: Mapping[str, Any], size: int) -> bytes | None:
    """The views a job drew, on one sheet; None when it drew none."""
    data = list(images.get("data") or ())
    if not data:
        return None
    folder = Path(tempfile.mkdtemp(prefix="cogito-blender-"))
    try:
        tiles = []
        for view, content in data:
            tile = folder / f"{view}.png"
            tile.write_bytes(content)
            tiles.append((view, tile))
        return sheet.compose(tiles, int(images.get("size") or size))
    except (OSError, ValueError):
        return None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _unreadable(path: Path, result: Mapping[str, Any], scene: Mapping[str, Any]) -> ToolResult:
    """A job that could not open the file, or was asked for an object that is not there."""
    error = result.get("error") or {}
    if error.get("type") == "FileError":
        return ToolResult.error(
            f"Blender could not open {path}: {error.get('message', '')}. It may not be a "
            ".blend file, or it was saved by a newer Blender than this one "
            f"({result.get('blender', '?')}).",
            "bad_file",
        )
    names = list((scene.get("objects") or {}).keys())
    return ToolResult.error(
        f"{error.get('message') or 'Blender could not do it'}. Objects in {path.name}: "
        f"{', '.join(names[:40]) or 'none'}" + (" ..." if len(names) > 40 else "") + ".",
        "not_found",
    )


def _transfer_failed(
    result: Mapping[str, Any], file: Path, unchanged: str, action: str
) -> ToolResult:
    error = result.get("error")
    if error:
        return ToolResult.error(
            f"{error.get('message', 'Blender could not open the file')}. {unchanged}",
            "bad_file",
        )
    moved = result.get("transfer") or {}
    reason = moved.get("reason")
    if reason == "format":
        return ToolResult.error(
            f"This Blender ({result.get('blender', '?')}) cannot {action} {file.suffix}. "
            f"It can {action}: {', '.join(moved.get('formats') or ()) or 'nothing'}. "
            f"{unchanged}",
            "invalid_arguments",
        )
    if reason == "missing":
        return ToolResult.error(
            f"No object is called {', '.join(moved.get('missing') or ())}. Objects there "
            f"are: {', '.join(moved.get('objects') or ()) or 'none'}. {unchanged}",
            "not_found",
        )
    if reason == "excluded":
        return ToolResult.error(
            f"{', '.join(moved.get('excluded') or ())} sit in a collection excluded from "
            "the view layer (unticked in the outliner), so they cannot be exported. Tick "
            "the collection, or move them out of it in a run, and export again. "
            f"{unchanged}",
            "invalid_arguments",
        )
    if reason == "nothing":
        return ToolResult.error(f"The scene has nothing to export. {unchanged}", "not_found")
    if reason == "empty":
        return ToolResult.error(
            f"{file.name} brought no object in: it may be empty. {unchanged}", "bad_file"
        )
    said = report.printed(str(result.get("printed") or ""))
    return ToolResult.error(
        f"Blender could not {action} {file.name}: {moved.get('message') or 'it failed'}. "
        f"{unchanged}" + (f"\n{said}" if said else ""),
        f"{action}_failed",
    )


def _name_taken(result: Mapping[str, Any]) -> str:
    """A sentence when the name asked for an import was already another object's."""
    taken = (result.get("transfer") or {}).get("name_taken")
    if not taken:
        return ""
    root = (result.get("transfer") or {}).get("root") or "another name"
    return (
        f"An object was already called {taken}, and was left as it was; what came in is "
        f"called {root}."
    )


def _declared(result: ToolResult) -> ToolResult:
    """``result`` saying what it did to the workspace: a call that did not say it changed
    the .blend changed nothing the loop tracks."""
    if "workspace_changed" in result.metadata:
        return result
    return ToolResult(
        content=result.content, is_error=result.is_error, error_kind=result.error_kind,
        artifact=result.artifact, metadata={**result.metadata, **_UNCHANGED},
        files_touched=result.files_touched, provenance=result.provenance,
        images=result.images,
    )


def _with_line(result: ToolResult, line: str) -> ToolResult:
    if not line:
        return result
    return ToolResult(
        content=f"{result.content}\n{line}", is_error=result.is_error,
        error_kind=result.error_kind, metadata=result.metadata,
        files_touched=result.files_touched, images=result.images,
    )


def _window_line(window: Mapping[str, Any]) -> str:
    """What the person has in front of them in the window, in a line."""
    selected = [str(name) for name in window.get("selected") or ()]
    parts = [
        "Live in the person's Blender",
        str(window.get("mode") or "OBJECT").replace("_", " ").title(),
        f"active object {window['active']}" if window.get("active") else "no active object",
        ("selected " + ", ".join(selected[:12])) if selected else "nothing selected",
        "with changes not saved" if window.get("dirty") else "saved",
    ]
    return ", ".join(parts) + "."


def _live_failure(result: Mapping[str, Any], timeout: float) -> ToolResult:
    """A script that failed, ran out of time or was stopped in the person's window."""
    halted = result.get("halted")
    if "file_changed" in result:
        # The script loaded or reset a file: the undo history went with it.
        undone = (
            "The script loaded, reset or moved the window's file: the person's unsaved work "
            f"there and its undo history are gone, and the window now holds "
            f"{result.get('file_changed') or 'an unsaved scene'}. Nothing was saved. Read "
            "the scene before going on."
        )
    elif result.get("undone"):
        undone = "What it had changed there was undone."
    else:
        undone = "What it had changed there could NOT be undone: read the scene before going on."
    if halted == "stopped":
        return ToolResult.error(
            f"Stopped: the script was halted in the person's Blender. {undone}", "cancelled"
        )
    if halted == "timeout":
        return ToolResult.error(
            f"The script did not finish in {int(timeout)} s and was halted in the person's "
            f"Blender. {undone} A script that takes this long is usually a loop that does "
            "not end. Make it lighter, or pass a larger `timeout`.",
            "timeout",
        )
    return ToolResult.error(
        report.failure(
            result.get("error") or {}, str(result.get("printed") or ""),
            unchanged=f"The script failed in the person's Blender. {undone}",
        ),
        "script_failed",
        blender=result.get("blender", ""),
    )


def _with_note(error: ToolResult, note: str) -> ToolResult:
    """An error with what could not be put back after it, when there is something."""
    if not note:
        return error
    return ToolResult(
        content=f"{error.content}\n{note}", is_error=True, error_kind=error.error_kind,
        metadata=error.metadata,
    )


def _joined(first: ToolResult, second: ToolResult) -> ToolResult:
    """``first`` with what opening the file said after it."""
    return ToolResult(
        content=f"{first.content}\n{second.content}",
        metadata=first.metadata,
        files_touched=first.files_touched,
        images=first.images,
    )
