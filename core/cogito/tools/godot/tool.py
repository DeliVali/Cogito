"""`godot`: games the model builds, plays and exports with the person's Godot.

A Godot project is text the model writes with `write` and `edit` like any other code; what
it cannot do with those is know whether it works. This tool is that half:

    new        a project that opens, with a window size and a renderer
    configure  settings and input actions, written by Godot itself
    check      every script, scene and resource loaded, each problem with its line
    run        the game played with no window for some seconds, with the input asked for:
               what went wrong, what it printed, and the scene as it ended
    look       the same, with pictures
    docs       the installed Godot's class reference
    export     the game as a program for Linux, Windows, macOS or the web
    play       the game in a window, for the person
    open       the project in the person's editor

`run` is why a model can finish a game: three seconds of play take a fifth of a second
(4.7.1, a small 2D game), and the answer says in text that the player moved from one place
to another and the score went from 0 to 1.

A game is a program, so where bubblewrap works it runs with nothing to write but its own
project and no network, with folders of its own for its saves (`program.confined`).
Elsewhere the person is asked once a session (`cli`). `play` is the person's own run, in
their session, and is always asked about.

Design and sources: CONTRIBUTING.md, «The Godot tool».
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cogito.config import paths
from cogito.config.paths import PROJECT_DIRNAME
from cogito.guard import sandbox
from cogito.provider.base import PayloadShape, Provenance, Reproducibility, Retention, ToolSpec
from cogito.tools import programs
from cogito.tools.base import ToolContext, ToolResult, parameters, result_image
from cogito.tools.project_files import resolve_path, unwritable_message

from . import apidocs, program, project, report

ACTIONS = ("new", "configure", "check", "run", "look", "docs", "export", "play", "open")
#: The actions that run the project's own code with no window of the person's.
RUNNING = ("new", "configure", "check", "run", "look", "export")
_DRIVER = Path(__file__).parent / "ingodot" / "driver.gd"
_SECONDS = 3.0
_MAX_SECONDS = 120.0
_MAX_INPUTS = 200
_MAX_PICTURES = 4
#: How long a window is watched after it is started: one that fails does so at once.
_OPEN_WAIT = 4.0
#: What of a run's log is read: its start, where the first mistake is, and its end.
_LOG_HEAD, _LOG_TAIL = 400_000, 100_000
_CHANGED = {"workspace_changed": True, "source_changed": False}
_UNCHANGED = {"workspace_changed": False, "source_changed": False}

_DESCRIPTION = (
    "Build, test and export games with Godot 4. You write the project's files (.gd scripts, "
    ".tscn scenes) with write and edit; this tool runs Godot on them. `path` is the "
    "project's folder.\n"
    "- new: a project in `path`, with `name`. Then write its main scene, `main.tscn`.\n"
    "- configure: `settings` (e.g. {\"display/window/size/viewport_width\": 640, "
    "\"autoload/Score\": \"*res://score.gd\"}; null removes one) and `controls`, the input "
    "actions: {\"jump\": [\"Space\", \"pad:a\"], \"shoot\": [\"mouse:left\"]}.\n"
    "- check: load every script and scene; each problem with its file and line. Call it "
    "after writing files.\n"
    "- run: play `scene` (the main one by default) with no window for `seconds` of game "
    "time, sending `inputs`: [{\"at\": 0.5, \"action\": \"ui_right\", \"for\": 1}, {\"at\": 2, "
    "\"key\": \"Space\"}, {\"at\": 2.5, \"click\": [320, 200]}]. Returns errors, what was "
    "printed, and each node's place, text and script variables at the end, with what "
    "changed. This is how you know the game works: play it, do not assume.\n"
    "- look: like run, with pictures at the seconds in `at`. A window shows for a moment.\n"
    "- docs: `query` is a class, `Class.member` or words, from this Godot's own reference, "
    "which may differ from the version you remember.\n"
    "- export: a program for `platform`, to `output`.\n"
    "- play: opens the game for the person. - open: opens the project in their editor."
)


@dataclass(frozen=True, slots=True)
class _Done:
    ran: programs.Ran
    #: What Godot printed, read.
    output: report.Output
    #: What the driver wrote, or None.
    result: dict[str, Any] | None = None


class _Stop(Exception):
    """The answer to give instead of going on."""

    def __init__(self, result: ToolResult) -> None:
        super().__init__(result.content)
        self.result = result


def _refuse(content: str, kind: str = "invalid_arguments") -> _Stop:
    return _Stop(ToolResult.error(content, kind, **_UNCHANGED))


class GodotTool:
    def __init__(
        self,
        *,
        runner: programs.Runner = programs.run,
        find: Callable[[], program.Install | None] = program.find,
        cache: Path | None = None,
        usable: Callable[[], tuple[bool, str]] = sandbox.available,
        display: Callable[[], bool] = program.has_display,
    ) -> None:
        #: Injected so a test never starts Godot or depends on what is installed.
        self._runner = runner
        self._find = find
        self._cache = cache
        self._usable = usable
        self._display = display
        self._version: tuple[program.Install, program.Version] | None = None
        self._unconfined: tuple[program.Install, str | None] | None = None
        self._reference: apidocs.Reference | None = None
        self.spec = ToolSpec(
            name="godot",
            provenance=Provenance(
                reproducibility=Reproducibility.MUTABLE,
                retention=Retention.EVIDENCE,
                shape=PayloadShape.COMPACT,
            ),
            description=_DESCRIPTION,
            parameters=parameters(
                {
                    "action": {"type": "string", "enum": list(ACTIONS)},
                    "path": {
                        "type": "string",
                        "description": "The project's folder (the one with project.godot). "
                        "Needed for new; otherwise the only project there is.",
                    },
                    "name": {"type": "string", "description": "new: the game's name."},
                    "settings": {
                        "type": "object",
                        "description": "new, configure: project settings by their full path.",
                    },
                    "controls": {
                        "type": "object",
                        "description": "new, configure: each input action and its keys. Keys "
                        "by name (`W`, `Space`, `Left`), `mouse:left`, `pad:a`, "
                        "`pad:stick_left`.",
                    },
                    "scene": {
                        "type": "string",
                        "description": "run, look, play: the scene, e.g. `levels/one.tscn`.",
                    },
                    "seconds": {
                        "type": "number",
                        "description": "run, look: seconds of game time, 3 by default.",
                    },
                    "inputs": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "run, look: what the player does. Each has `at` "
                        "(second), one of `action`, `key` or `click` [x, y], and `for`, how "
                        "long it is held (0.1).",
                    },
                    "at": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": "look: the seconds to take a picture at, up to 4; "
                        "the end by default.",
                    },
                    "query": {"type": "string", "description": "docs: what to look for."},
                    "platform": {
                        "type": "string",
                        "description": "export: linux, windows, web or macos, or the name "
                        "of one of the project's export presets.",
                    },
                    "output": {
                        "type": "string",
                        "description": "export: the file to write; `builds/PLATFORM/` in "
                        "the project by default.",
                    },
                    "debug": {
                        "type": "boolean",
                        "description": "export: a debug build, not a release one.",
                    },
                },
                required=("action",),
            ),
            aliases={
                "path": ("project", "project_path", "folder", "directory"),
                "scene": ("scene_path", "file"),
                "seconds": ("duration", "time"),
                "inputs": ("input", "events"),
                "query": ("q", "search", "topic", "class"),
                "platform": ("preset", "target"),
                "output": ("out", "output_path", "destination"),
            },
            budget_tokens=3000,
            mutates=True,
            summary="make games in Godot: check scripts and scenes, play them with input, "
            "look, read the class reference, export",
        )

    # -- the call -------------------------------------------------------------------------

    def run(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        action = str(arguments.get("action") or "").strip().lower()
        if action not in ACTIONS:
            return ToolResult.error(
                f"`action` must be one of: {', '.join(ACTIONS)}.", "invalid_arguments"
            )
        if context.cancel.cancelled:
            return ToolResult.error("Stopped before anything was done.", "cancelled")
        try:
            if action == "docs":
                return self._docs(arguments, context)
            if action == "new":
                return self._new(arguments, context)
            folder = self._project(arguments, context)
            return getattr(self, f"_{action}")(folder, arguments, context)
        except _Stop as stop:
            return stop.result
        except OSError as exc:
            place = Path(exc.filename) if exc.filename else self._cache_dir()
            return ToolResult.error(unwritable_message(place, exc), "unwritable", **_UNCHANGED)

    # -- where ----------------------------------------------------------------------------

    def _cache_dir(self) -> Path:
        return self._cache if self._cache is not None else paths.cache_dir() / "godot"

    def _inside(self, raw: str, context: ToolContext) -> Path:
        """``raw`` as a place this tool may write: inside the folder the person opened."""
        root = Path(context.project_root).resolve()
        try:
            path = resolve_path(context.project_root, raw).resolve()
        except (OSError, ValueError) as exc:
            raise _refuse(f"{raw!r} cannot be used as a path ({exc}).") from exc
        if path != root and root not in path.parents:
            raise _refuse(f"{path} is outside the project folder ({root}). The godot tool "
                          "works inside it only.", "outside_project")
        if PROJECT_DIRNAME in path.relative_to(root).parts:
            raise _refuse(f"{path} is inside {PROJECT_DIRNAME}, which holds the session's own "
                          "record. Choose another folder.", "outside_project")
        return path

    def _project(self, arguments: Mapping[str, Any], context: ToolContext) -> Path:
        start = self._inside(_text(arguments.get("path")) or ".", context)
        try:
            return project.locate(start, Path(context.project_root).resolve())
        except project.Unusable as exc:
            raise _refuse(str(exc), "no_project") from exc

    # -- running Godot --------------------------------------------------------------------

    def _install(self) -> tuple[program.Install, program.Version]:
        if self._version is not None:
            return self._version
        install = self._find()
        if install is None:
            raise _refuse(program.MISSING, "no_godot")
        version = program.version_of(install, self._runner)
        if version is None:
            raise _refuse(f"Godot ({install.command[0]}) did not say its version, so nothing "
                          "was done. Tell the person: it may not start on this machine.",
                          "no_godot")
        if version.major != 4:
            raise _refuse(f"The Godot installed here is {version.major}.{version.minor} "
                          f"({install.command[0]}), and this tool works with Godot 4. Tell the "
                          "person to install it (godotengine.org).", "no_godot")
        self._version = (install, version)
        return self._version

    def _no_sandbox(self, install: program.Install) -> str | None:
        if self._unconfined is None or self._unconfined[0] != install:
            self._unconfined = (install, program.unconfined(install, self._usable))
        return self._unconfined[1]

    def _godot(
        self,
        folder: Path,
        options: list[str],
        context: ToolContext,
        *,
        job: Mapping[str, Any] | None = None,
        timeout: float = program.RUN_SECONDS,
        window: bool = False,
        keep: Callable[[Path], None] | None = None,
        writable: tuple[Path, ...] = (),
        cwd: Path | None = None,
    ) -> _Done:
        """One Godot, to its end. ``options`` go after `--path`; a ``job`` is one for the
        driver. ``keep`` is given the call's folder before it is removed."""
        install, _version = self._install()
        cache = self._cache_dir()
        jobs = cache / "jobs"
        jobs.mkdir(parents=True, exist_ok=True)
        place = Path(tempfile.mkdtemp(prefix="job-", dir=jobs))
        try:
            log = place / "log.txt"
            argv = [*install.command, "--path", str(folder), "--log-file", str(log)]
            argv += [] if window else ["--headless"]
            argv += options
            if job is not None:
                driver = self._driver(cache)
                task = place / "job.json"
                task.write_text(json.dumps(
                    {**job, "result": str(place / "result.json"), "folder": str(place)}
                ), encoding="utf-8")
                argv += ["--script", str(driver), "--", str(task)]
            environment: dict[str, str] | None = None
            if self._no_sandbox(install) is None:
                own = self._own_home(install, cache)
                templates = program.data_dir(install) / "export_templates"
                environment = {
                    "XDG_DATA_HOME": str(own / "data"), "XDG_CONFIG_HOME": str(own / "config"),
                    "XDG_CACHE_HOME": str(own / "cache"),
                }
                read_only = [path for path in (cache / "driver",) if path.exists()]
                with contextlib.suppress(OSError):
                    read_only.insert(0, paths.ensure_project_dir(Path(context.project_root)))
                argv = program.confined(
                    argv, writable=[folder, place, own, *writable], read_only=read_only,
                    visible=[path for path in (cache / "driver", templates) if path.exists()],
                    window=window,
                )
            ran = self._runner(
                argv, timeout=timeout, cancel=context.cancel, env=environment,
                cwd=cwd or folder,
            )
            if ran.stopped:
                raise _refuse("Stopped by the person.", "cancelled")
            if ran.status == 127:
                raise _refuse(f"Godot could not be started: {ran.output}", "no_godot")
            output = report.read(_log(log) or ran.output)
            if keep is not None:
                keep(place)
            return _Done(ran, output, _json(place / "result.json"))
        finally:
            shutil.rmtree(place, ignore_errors=True)

    def _driver(self, cache: Path) -> Path:
        """The driver where Godot can read it: a packaged Cogito can be mounted under /tmp,
        which the sandbox hides. Written again when it is not what this Cogito ships."""
        source = _DRIVER.read_bytes()
        target = cache / "driver" / f"driver-{hashlib.sha256(source).hexdigest()[:16]}.gd"
        if target.is_symlink() or not target.is_file() or target.read_bytes() != source:
            target.parent.mkdir(parents=True, exist_ok=True)
            scratch = target.with_name(f".{os.urandom(6).hex()}.gd")
            scratch.write_bytes(source)
            os.replace(scratch, target)
        return target

    @staticmethod
    def _own_home(install: program.Install, cache: Path) -> Path:
        """Godot's own folders for confined runs: a game's saves there are not the person's.
        The export templates are the person's, by a link."""
        own = cache / "home"
        for name in ("data/godot", "config", "cache"):
            (own / name).mkdir(parents=True, exist_ok=True)
        # As the sandbox shows it: with no link of the person's on the way.
        real = (program.data_dir(install) / "export_templates").resolve()
        link = own / "data" / "godot" / "export_templates"
        if real.is_dir() and (not link.is_symlink() or link.readlink() != real):
            with contextlib.suppress(OSError):
                if link.is_symlink():
                    link.unlink()
                link.symlink_to(real)
        return own

    def _import(self, folder: Path, context: ToolContext) -> None:
        """Import the project when what an import depends on has changed. Without one a new
        picture is «no loader found» and a `class_name` is not known to other scripts."""
        noted = self._noted(folder)
        if (folder / ".godot").is_dir() and _read(noted) == project.signature(folder):
            return
        done = self._godot(folder, ["--import"], context, timeout=program.LONG_SECONDS)
        if done.ran.timed_out:
            raise _refuse(
                f"Godot did not finish importing the project in {int(program.LONG_SECONDS)} s "
                "and was stopped. Very large models or pictures take this long; run again to "
                "go on from where it was.", "timeout")
        self._note(folder)

    def _noted(self, folder: Path) -> Path:
        """Where what a project held when it was last imported is kept, across sessions."""
        name = hashlib.sha256(str(folder).encode()).hexdigest()[:16]
        return self._cache_dir() / "imported" / name

    def _note(self, folder: Path) -> None:
        noted = self._noted(folder)
        with contextlib.suppress(OSError):
            noted.parent.mkdir(parents=True, exist_ok=True)
            noted.write_text(project.signature(folder), encoding="utf-8")

    # -- new, configure -------------------------------------------------------------------

    def _new(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        raw = _text(arguments.get("path"))
        if raw is None:
            raise _refuse("`path` is the folder for the new project, e.g. `games/runner`.")
        folder = self._inside(raw, context)
        if (folder / project.FILE).exists():
            raise _refuse(f"{folder} already is a Godot project. Use configure to change its "
                          "settings, or another folder for a new one.", "exists")
        settings, controls = _settings(arguments), _controls(arguments)
        _install, version = self._install()
        name = _text(arguments.get("name")) or folder.name
        folder.mkdir(parents=True, exist_ok=True)
        # The compatibility renderer runs on every machine and is the one the web has.
        (folder / project.FILE).write_text(
            "config_version=5\n\n[application]\n\n"
            f"config/name={json.dumps(name, ensure_ascii=False)}\n"
            'run/main_scene="res://main.tscn"\n'
            f'config/features=PackedStringArray("{version.feature}", "GL Compatibility")\n\n'
            "[display]\n\nwindow/stretch/mode=\"canvas_items\"\n\n"
            '[rendering]\n\nrenderer/rendering_method="gl_compatibility"\n'
            'renderer/rendering_method.mobile="gl_compatibility"\n',
            encoding="utf-8",
        )
        ignore = folder / ".gitignore"
        if not ignore.exists():
            ignore.write_text(".godot/\n", encoding="utf-8")
        lines = [f"Made the Godot {version.feature} project «{name}» in {folder}."]
        if settings or controls:
            try:
                self._write_settings(folder, settings, controls, context)
            except _Stop as stop:
                lines.append(f"Its settings were not written: {stop.result.content}")
            else:
                lines.append(_written(settings, controls))
        lines.append("Its main scene is res://main.tscn, which does not exist yet: write it, "
                     "then call check and run.")
        return ToolResult(
            content="\n".join(lines), metadata=_CHANGED,
            files_touched=(str(folder / project.FILE),),
        )

    def _configure(
        self, folder: Path, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        settings, controls = _settings(arguments), _controls(arguments)
        if not settings and not controls:
            raise _refuse("Pass `settings` (each by its full path, e.g. "
                          "`application/run/main_scene`) or `controls` (each input action and "
                          "its keys).")
        self._write_settings(folder, settings, controls, context)
        return ToolResult(
            content=f"{_written(settings, controls)}\nWritten in {folder / project.FILE}.",
            metadata=_CHANGED, files_touched=(str(folder / project.FILE),),
        )

    def _write_settings(
        self, folder: Path, settings: Mapping[str, Any], controls: Mapping[str, list[str]],
        context: ToolContext,
    ) -> None:
        done = self._godot(
            folder, [], context,
            job={"action": "set", "settings": settings, "controls": controls},
        )
        result = done.result or {}
        if result.get("ok"):
            return
        said = result.get("said") or [
            result.get("error") or _last(done) or "Godot ended before it wrote them"
        ]
        raise _refuse("Nothing was written:\n" + "\n".join(f"- {line}" for line in said)
                      + "\nFind a setting's path with docs, `ProjectSettings`.")

    # -- check ----------------------------------------------------------------------------

    def _check(
        self, folder: Path, _arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        self._import(folder, context)
        files = project.checked(folder)
        if not files:
            raise _refuse(f"{folder} has no scripts or scenes yet. Write them first.",
                          "nothing_to_check")
        done = self._godot(folder, [], context, job={"action": "check", "files": files})
        if done.result is None:
            return self._unfinished(done, "check the project")
        errors, warnings = done.output.errors, done.output.warnings
        lines = [
            f"Checked {len(files)} files of {folder.name}: "
            + (f"{len(errors)} errors." if errors else "no errors.")
        ]
        lines += report.problems("Errors", errors)
        named = {problem.where.rpartition(":")[0] or problem.loading for problem in errors}
        silent = [path for path in done.result.get("bad") or () if path not in named]
        if silent:
            lines.append(f"These did not load: {', '.join(map(str, silent[:20]))}")
        lines += report.problems("Warnings", warnings)
        lines += _about_main_scene(folder)
        if any(path.suffix == ".cs" for path in project.walk(folder)):
            lines.append("C# scripts are not checked here: build them with `dotnet build`.")
        if not errors and not silent:
            lines.append("Loading is not playing: call run to see that the game works.")
        return ToolResult(
            content="\n".join(lines), metadata={**_UNCHANGED, "errors": len(errors)}
        )

    # -- run, look ------------------------------------------------------------------------

    def _run(
        self, folder: Path, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        return self._played(folder, arguments, context, pictures=())

    def _look(
        self, folder: Path, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        seconds = _number(arguments, "seconds", _SECONDS)
        wanted = arguments.get("at")
        if isinstance(wanted, (int, float)) and not isinstance(wanted, bool):
            wanted = [wanted]
        if wanted in (None, "", []):
            wanted = [seconds]
        if (
            not isinstance(wanted, list) or len(wanted) > _MAX_PICTURES
            or not all(isinstance(at, (int, float)) and not isinstance(at, bool)
                       and 0 <= at <= _MAX_SECONDS for at in wanted)
        ):
            raise _refuse(f"`at` is a list of up to {_MAX_PICTURES} seconds of the run, e.g. "
                          "[0.5, 2].")
        if not self._display():
            raise _refuse("There is no display here, and Godot draws only in a window. Use run: "
                          "it says in text where everything is.", "no_display")
        return self._played(folder, arguments, context, pictures=tuple(sorted(wanted)))

    def _played(
        self, folder: Path, arguments: Mapping[str, Any], context: ToolContext,
        *, pictures: tuple[float, ...],
    ) -> ToolResult:
        scene = self._scene(folder, arguments, context)
        seconds = max([_number(arguments, "seconds", _SECONDS), *pictures])
        inputs = _inputs(arguments)
        self._import(folder, context)
        drawn: list[tuple[float, bytes]] = []

        def keep(place: Path) -> None:
            for index, at in enumerate(pictures):
                data = _bytes(place / f"picture-{index}.png")
                if data:
                    drawn.append((at, data))

        options = ["--fixed-fps", "60", "--audio-driver", "Dummy"]
        done = self._godot(
            folder, [*options, "--disable-vsync"] if pictures else options, context,
            job={
                "action": "play", "scene": scene, "seconds": seconds, "inputs": inputs,
                "pictures": [{"at": at, "name": f"picture-{index}.png"}
                             for index, at in enumerate(pictures)],
            },
            window=bool(pictures), keep=keep if pictures else None,
        )
        result = done.result
        if result is None:
            return self._unfinished(done, f"play {scene}")
        errors = done.output.errors
        lines: list[str] = []
        if not result.get("ok"):
            lines.append(f"The game did not start: {result.get('error')}.")
        else:
            how = "in a window" if pictures else "no window"
            lines.append(
                f"Played {scene} for {result.get('seconds', 0):.1f} s of game time "
                f"({result.get('frames', 0)} frames, {how}): "
                + (f"{len(errors)} different errors." if errors else "no errors.")
            )
            if result.get("why") == "quit":
                lines.append("The game closed itself before the time was up.")
        lines += report.problems("Errors", errors)
        lines += report.problems("Warnings", done.output.warnings)
        lines += [f"Input not sent: {said}." for said in done.output.inputs]
        lines += report.printed(done.output.printed)
        if result.get("tree"):
            lines.append("The scene at the end (positions are global; `was` is its first frame):")
            lines += report.tree(result.get("first") or [], result["tree"])
        images = []
        metadata: dict[str, Any] = {**_UNCHANGED, "errors": len(errors)}
        for at, data in drawn:
            block, marker = result_image(context.artifacts, data, name=f"at {at:g} s")
            lines.append(marker)
            if block is not None:
                images.append(block)
                metadata["preview"] = block.path
        if pictures and not drawn:
            lines.append("No picture could be taken: the window drew nothing.")
        if not result.get("ok"):
            return ToolResult.error("\n".join(lines), "game_failed", **metadata)
        return ToolResult(content="\n".join(lines), images=tuple(images), metadata=metadata)

    def _scene(
        self, folder: Path, arguments: Mapping[str, Any], context: ToolContext
    ) -> str:
        raw = _text(arguments.get("scene"))
        if raw is None:
            main = project.setting(folder, "application", "run/main_scene")
            if not main:
                raise _refuse("The project has no main scene. Pass `scene`, or set one with "
                              "configure: {\"application/run/main_scene\": \"res://main.tscn\"}.",
                              "no_scene")
            if main.startswith("res://") and not (folder / main[6:]).is_file():
                raise _refuse(f"The main scene, {main}, does not exist. Write it, or pass "
                              "`scene`.", "no_scene")
            return main
        if raw.startswith("uid://"):
            return raw
        for path in (folder / raw.removeprefix("res://"), resolve_path(context.project_root, raw)):
            if path.is_file() and folder in path.resolve().parents:
                return project.res(folder, path.resolve())
        scenes = [project.res(folder, path) for path in project.walk(folder)
                  if path.suffix in (".tscn", ".scn")]
        raise _refuse(f"There is no scene {raw} in {folder}. Its scenes: "
                      f"{', '.join(scenes[:20]) or 'none yet'}.", "no_scene")

    def _unfinished(self, done: _Done, what: str) -> ToolResult:
        """Godot ended, or was stopped, before the driver wrote what came of it."""
        ran = done.ran
        if ran.timed_out:
            head = (f"Godot did not finish to {what} in {int(program.RUN_SECONDS)} s and was "
                    "stopped. A script is most likely in a loop that never ends (a `while` "
                    "without an `await`).")
            kind = "timeout"
        else:
            head = (f"Godot ended before it could {what} "
                    f"({programs.ended(ran.status or 0, ran.signal)}).")
            kind = "godot_failed"
        lines = [head, *report.problems("Errors", done.output.errors),
                 *report.printed(done.output.printed)]
        return ToolResult.error("\n".join(lines), kind, **_UNCHANGED)

    # -- docs -----------------------------------------------------------------------------

    def _docs(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        query = _text(arguments.get("query"))
        if query is None:
            raise _refuse("`query` is a class (`CharacterBody2D`), a member "
                          "(`CharacterBody2D.move_and_slide`) or words (`play sound once`).")
        if self._reference is None:
            self._reference = apidocs.Reference(self._api(context))
        return ToolResult(content=self._reference.search(query), metadata=_UNCHANGED)

    def _api(self, context: ToolContext) -> dict[str, Any]:
        install, version = self._install()
        kept = apidocs.cache_file(self._cache_dir(), version.folder)
        if (data := apidocs.load(kept)) is not None:
            return data
        scratch = self._cache_dir() / "jobs" / f"api-{os.urandom(6).hex()}"
        scratch.mkdir(parents=True)
        try:
            # It writes `extension_api.json` where it is started, and needs no project.
            ran = self._runner(
                [*install.command, "--headless", "--dump-extension-api-with-docs"],
                timeout=program.RUN_SECONDS, cancel=context.cancel, cwd=scratch,
            )
            data = _json(scratch / "extension_api.json")
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        if ran.stopped:
            raise _refuse("Stopped by the person.", "cancelled")
        if data is None or "classes" not in data:
            raise _refuse("This Godot did not write its class reference. Its last output:\n"
                          f"{ran.output or '(none)'}", "godot_failed")
        with contextlib.suppress(OSError):
            apidocs.save(kept, data)
        return data

    # -- export ---------------------------------------------------------------------------

    def _export(
        self, folder: Path, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        wanted = _text(arguments.get("platform"))
        there = project.presets(folder)
        if wanted is None:
            raise _refuse(f"`platform` is one of {', '.join(project.TARGETS)}"
                          + (f", or a preset of the project: "
                             f"{', '.join(preset.name for preset in there)}" if there else "")
                          + ".")
        install, version = self._install()
        debug = arguments.get("debug") is True
        target = project.TARGETS.get({"mac": "macos", "osx": "macos", "html5": "web",
                                      "win": "windows"}.get(wanted.lower(), wanted.lower()))
        preset = next((one for one in there if one.name == wanted), None) or next(
            (one for one in there if target is not None and (
                one.platform == target.platform
                or (target.platform == "Linux" and one.platform == "Linux/X11"))), None)
        if preset is None and target is None:
            raise _refuse(f"The project has no export preset called {wanted}. `platform` is one "
                          f"of {', '.join(project.TARGETS)}, or one of its presets: "
                          f"{', '.join(one.name for one in there) or 'none yet'}.")
        if target is None and preset is not None:
            target = next((one for one in project.TARGETS.values()
                           if one.platform == preset.platform), None)
        if target is not None:
            self._have_template(install, version, target, debug)
        main = project.setting(folder, "application", "run/main_scene")
        if not main or (main.startswith("res://") and not (folder / main[6:]).is_file()):
            raise _refuse("The project has no main scene that exists, so what is exported would "
                          "not start. Write it, or set it with configure.", "no_scene")
        output = self._output(folder, arguments, context, target, preset)
        made = preset is None
        if preset is None and target is not None:
            if target.platform == "macOS":
                # Godot refuses a Mac export of both processors without these textures.
                self._write_settings(folder, {
                    "rendering/textures/vram_compression/import_etc2_astc": True}, {}, context)
            preset = project.add_preset(
                folder, target, project.setting(folder, "application", "config/name"))
        assert preset is not None
        before = _stamp(output)
        done = self._godot(
            folder,
            ["--export-debug" if debug else "--export-release", preset.name, str(output)],
            context, timeout=program.LONG_SECONDS, writable=(output.parent,),
        )
        self._note(folder)
        problems = [*report.problems("Errors", done.output.errors),
                    *report.problems("Warnings", done.output.warnings)]
        if done.ran.timed_out or not output.is_file() or _stamp(output) == before:
            why = (f"Godot did not finish in {int(program.LONG_SECONDS)} s and was stopped"
                   if done.ran.timed_out else "Godot wrote no program")
            return ToolResult.error("\n".join([
                f"The export to {preset.name} failed: {why}.", *problems,
                *report.printed(done.output.printed)]), "export_failed", **_CHANGED)
        files = [path for path in sorted(output.parent.iterdir())
                 if path.is_file() and path.name.startswith(output.stem)
                 # A debug build's `.sh` only starts it in a terminal.
                 and path.suffix != ".sh"]
        lines = [f"Exported {'a debug build' if debug else 'the game'} for {preset.name}: "
                 f"{output} ({_size(sum(path.stat().st_size for path in files))})."]
        if len(files) > 1:
            lines.append(f"It needs the files beside it: "
                         f"{', '.join(path.name for path in files if path != output)}.")
        if made:
            lines.append(f"Added the export preset «{preset.name}» to {project.PRESETS}.")
        if preset.platform == "Web":
            lines.append("A browser runs it from a web server, not from the file: "
                         f"`python3 -m http.server -d {output.parent}`.")
        elif preset.platform == "macOS":
            lines.append("It is not signed by an Apple developer: macOS asks before it opens it.")
        lines += problems
        return ToolResult(
            content="\n".join(lines), metadata={**_CHANGED, "errors": len(done.output.errors)},
            files_touched=(str(output),),
        )

    @staticmethod
    def _have_template(
        install: program.Install, version: program.Version, target: project.Target, debug: bool
    ) -> None:
        name = target.template.format(kind="debug" if debug else "release")
        folder = program.data_dir(install) / "export_templates" / version.folder
        if (folder / name).is_file():
            return
        raise _refuse(
            f"Godot's export templates for {version.folder} are not installed ({name} is not in "
            f"{folder}), and without them no Godot can export. They were not installed for the "
            "person. Tell them: in Godot, Editor > Manage Export Templates > Download and "
            "Install (about 1.3 GB), once for each version. Then export again. Action open "
            "opens the editor for them.", "no_templates")

    def _output(
        self, folder: Path, arguments: Mapping[str, Any], context: ToolContext,
        target: project.Target | None, preset: project.Preset | None,
    ) -> Path:
        raw = _text(arguments.get("output"))
        if raw is not None:
            output = self._inside(raw, context)
            if output.is_dir() or not output.suffix:
                raise _refuse(f"`output` is the file to write, with its ending"
                              f"{f' ({target.suffix})' if target else ''}; got {raw}.")
        elif target is None:
            raise _refuse(f"Pass `output`, the file to write for the preset "
                          f"{preset.name if preset else ''} (e.g. `builds/game.apk`).")
        else:
            name = project.setting(folder, "application", "config/name") or folder.name
            word = "".join(char if char.isalnum() or char in "-_" else "_" for char in name)
            stem = "index" if target.platform == "Web" else word.strip("_") or "game"
            place = target.platform.split()[0].lower()
            output = folder / "builds" / place / f"{stem}{target.suffix}"
        if folder in output.parents and output.parent != folder:
            # Godot would import what is exported, and export it inside the next one.
            top = folder / output.relative_to(folder).parts[0]
            if not top.exists():
                top.mkdir(parents=True)
                (top / ".gdignore").touch()
        output.parent.mkdir(parents=True, exist_ok=True)
        return output

    # -- for the person -------------------------------------------------------------------

    def _play(
        self, folder: Path, arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        scene = self._scene(folder, arguments, context)
        self._import(folder, context)
        options = ["--scene", scene] if arguments.get("scene") else []
        return self._window(folder, options, context, "The game is open for the person.")

    def _open(
        self, folder: Path, _arguments: Mapping[str, Any], context: ToolContext
    ) -> ToolResult:
        return self._window(
            folder, ["--editor"], context,
            "The project is open in the person's Godot. Files you change are read again when "
            "they go back to that window.",
        )

    def _window(
        self, folder: Path, options: list[str], context: ToolContext, said: str
    ) -> ToolResult:
        install, _version = self._install()
        if not self._display():
            raise _refuse("There is no display here to open a window on.", "no_display")
        ran = self._runner(
            [*install.command, "--path", str(folder), *options], timeout=_OPEN_WAIT,
            cancel=context.cancel, detach=True, cwd=folder,
        )
        if ran.stopped:
            raise _refuse("Stopped by the person.", "cancelled")
        if ran.status is None:
            return ToolResult(content=said, metadata=_UNCHANGED)
        output = report.read(ran.output)
        if ran.status == 0 and not output.errors:
            return ToolResult(content="It opened and was closed again at once.",
                              metadata=_UNCHANGED)
        return ToolResult.error("\n".join([
            f"Godot did not stay open ({programs.ended(ran.status, ran.signal)}).",
            *report.problems("Errors", output.errors), *report.printed(output.printed),
        ]), "godot_failed", **_UNCHANGED)


# -- arguments ----------------------------------------------------------------------------


def _text(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return None
    return value.strip()


def _given(arguments: Mapping[str, Any], key: str, kind: type) -> Any:
    """An argument that is a list or an object, also when it came written as text."""
    value = arguments.get(key)
    if isinstance(value, str) and value.strip():
        with contextlib.suppress(ValueError):
            value = json.loads(value)
    if value in (None, ""):
        return kind()
    if not isinstance(value, kind):
        raise _refuse(f"`{key}` is {'an object' if kind is dict else 'a list'}.")
    return value


def _number(arguments: Mapping[str, Any], key: str, default: float) -> float:
    raw = arguments.get(key)
    if raw is None or raw == "":
        return default
    try:
        value = -1.0 if isinstance(raw, bool) else float(raw)
    except (TypeError, ValueError, OverflowError):
        value = -1.0
    if not 0 < value <= _MAX_SECONDS:
        raise _refuse(f"`{key}` is a number of seconds up to {int(_MAX_SECONDS)}.")
    return value


def _settings(arguments: Mapping[str, Any]) -> dict[str, Any]:
    settings = _given(arguments, "settings", dict)
    for path in settings:
        if "/" not in str(path):
            raise _refuse(f"`{path}` is not a setting's full path, e.g. "
                          "`application/config/name`.")
    return {str(path): value for path, value in settings.items()}


def _controls(arguments: Mapping[str, Any]) -> dict[str, list[str]]:
    controls: dict[str, list[str]] = {}
    for action, keys in _given(arguments, "controls", dict).items():
        listed = [keys] if isinstance(keys, str) else keys
        if not isinstance(listed, list) or not all(isinstance(key, str) for key in listed):
            raise _refuse(f"`controls`: {action} takes a list of key names, e.g. "
                          "[\"Space\", \"W\"].")
        controls[str(action)] = listed
    return controls


def _inputs(arguments: Mapping[str, Any]) -> list[dict[str, Any]]:
    steps = _given(arguments, "inputs", list)
    if len(steps) > _MAX_INPUTS:
        raise _refuse(f"`inputs` takes up to {_MAX_INPUTS} steps.")
    for step in steps:
        named = [key for key in ("action", "key", "click") if key in step] if isinstance(
            step, dict) else []
        good = len(named) == 1 and all(
            isinstance(step.get(key, 0), (int, float)) for key in ("at", "for"))
        if good and named[0] == "click":
            place = step["click"]
            good = isinstance(place, list) and len(place) == 2 and all(
                isinstance(number, (int, float)) for number in place)
        elif good:
            good = isinstance(step[named[0]], str)
        if not good:
            raise _refuse("Each of `inputs` has `at` (a second) and one of `action`, `key` or "
                          f"`click` [x, y], with `for` to hold it; got {json.dumps(step)[:200]}.")
    return steps


def _written(settings: Mapping[str, Any], controls: Mapping[str, list[str]]) -> str:
    said = [f"{path} = {json.dumps(value, ensure_ascii=False)}"
            for path, value in settings.items()]
    said += [f"input action {action}: {', '.join(keys)}" for action, keys in controls.items()]
    return "Set " + "; ".join(said) + "."


# -- what is there ------------------------------------------------------------------------


def _about_main_scene(folder: Path) -> list[str]:
    main = project.setting(folder, "application", "run/main_scene")
    if not main:
        return ["The project has no main scene, so it does not start: set "
                "application/run/main_scene with configure."]
    if main.startswith("res://") and not (folder / main[6:]).is_file():
        return [f"Its main scene, {main}, does not exist, so it does not start."]
    return []


def _last(done: _Done) -> str:
    errors = done.output.errors
    return errors[-1].text if errors else ""


def _log(path: Path) -> str:
    try:
        size = path.stat().st_size
        with path.open("rb") as file:
            data = file.read(_LOG_HEAD)
            if size > _LOG_HEAD + _LOG_TAIL:
                file.seek(size - _LOG_TAIL)
            data += file.read(_LOG_TAIL)
    except OSError:
        return ""
    return data.decode("utf-8", "replace")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _bytes(path: Path) -> bytes:
    """A picture the driver left. The game can write in that folder too: a link is not
    followed."""
    try:
        return b"" if path.is_symlink() else path.read_bytes()
    except OSError:
        return b""


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        status = path.stat()
    except OSError:
        return None
    return status.st_size, status.st_mtime_ns


def _size(count: int) -> str:
    return f"{count / 1e6:.1f} MB" if count >= 100_000 else f"{count / 1e3:.0f} KB"
