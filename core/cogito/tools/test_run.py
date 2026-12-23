"""The project's own tests, run when a turn that changed code is about to end. APP ONLY.

Not a model tool. `loop/engine.py` (`_maybe_run_tests`) runs it after the build gate
(`tools/build.py`) is satisfied, and sends the model what fails. The build gate itself
never runs a test, so `chat` and every benchmark, which have no `TestRun`, are unchanged.

What others do (read 2026-12-23). Claude Code leaves the command to the person: a `Stop`
hook that exits 2 sends the model back, and is overridden after eight blocks in a row
(code.claude.com/docs/en/hooks-guide). Aider runs `--test-cmd` after every edit with
`--auto-test` (aider.chat/docs/usage/lint-test.html). Both ask for the command. Here it is
found, as the build gate finds a compiler, and `[tests.commands]` names one where it is not.

**Which tests.** The suite is the one nearest to each changed file, up to the project's
root, so a change in `web/` runs `web/package.json`'s tests and not the server's. The whole
suite runs while it fits in the time limit. One that does not is remembered, and then only
the tests of what changed run (`Suite.related`), where the runner can choose them.

**What is new.** A failure already there when the last turn ended is old: it is kept per
project (`_Memory`) and is not the model's to fix unless it was asked to. A project's first
run has nothing to compare with, and the message says how to treat a failure that was
there before.

**What it never does.** It installs nothing: a missing runner, or dependencies that were
never installed, mean "not verified". Offline flags are passed where a runner would fetch
packages by itself. It runs what the agent's own shell could, with that shell's environment
(so an `rm` goes through the guard's shim), and not a command the person's own `deny` rules
refuse. Its reports go to a scratch folder, not to the project.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from cogito.cancel import CancelToken
from cogito.tools import programs
from cogito.tools.shell import git_bash

log = logging.getLogger(__name__)

#: How much of a run's output is read: its end, where every runner says what failed.
_OUTPUT_CHARS = 400_000
#: What the model reads of one failure, and of a run no parser understood.
_FAILURE_LINES = 12
_UNPARSED_LINES = 25
_LINE_CHARS = 240
#: How many suites one round runs: a change across a monorepo is not a reason to run it all.
_SUITES = 3
#: How long a suite that did not fit is remembered before the whole of it is tried again.
_SLOW_SECONDS = 7 * 24 * 3600
_REMEMBERED = 500
#: How many test files a changed module may bring in by being named in them.
_RELATED_FILES = 40

_PRUNED = frozenset(
    {
        "node_modules", "__pycache__", "venv", "dist", "build", "target", "vendor",
        "site-packages", "hidden_tests",
    }
)

_PYTHON = frozenset({".py", ".pyi"})
_NODE = frozenset(
    {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte", ".css"}
)
_JAVA = frozenset({".java", ".kt", ".kts", ".groovy", ".scala"})
_C = frozenset({".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".m", ".mm"})


@dataclass(frozen=True, slots=True)
class Failure:
    #: The test's name as its runner writes it, the same from one run to the next.
    id: str
    #: Its error, a few lines.
    text: str = ""


@dataclass(frozen=True, slots=True)
class Suite:
    """One command that runs tests, and how to read what it says."""

    #: Which runner, and so which parser.
    kind: str
    #: Where it runs.
    root: Path
    argv: tuple[str, ...]
    #: As a person would type it. The model reads this one.
    command: str
    #: The same runner on the tests of what changed; None where it cannot choose.
    related: tuple[str, ...] | None = None
    env: Mapping[str, str] = field(default_factory=dict)
    #: The JUnit report it writes, when it writes one.
    report: Path | None = None
    #: Why it cannot run here; "" when it can.
    missing: str = ""

    @property
    def key(self) -> str:
        return hashlib.sha1(f"{self.root}\0{self.command}".encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class SuiteResult:
    suite: Suite
    #: passed | failed | not_verified | none (it ran no test) | cancelled
    outcome: str
    failures: tuple[Failure, ...] = ()
    #: The failures the last turn did not leave.
    new: tuple[Failure, ...] = ()
    passed: int | None = None
    related: bool = False
    timed_out: bool = False
    detail: str = ""
    output: str = ""
    duration_ms: int = 0


@dataclass(frozen=True, slots=True)
class Round:
    suites: tuple[SuiteResult, ...]

    @property
    def failures(self) -> tuple[Failure, ...]:
        return tuple(failure for suite in self.suites for failure in suite.failures)

    @property
    def new(self) -> tuple[Failure, ...]:
        return tuple(failure for suite in self.suites for failure in suite.new)

    @property
    def ran(self) -> bool:
        return any(suite.outcome in ("passed", "failed") for suite in self.suites)

    @property
    def unfinished(self) -> bool:
        """Nothing was verified, because the tests did not fit in their time."""
        return not self.ran and any(suite.timed_out for suite in self.suites)

    @property
    def cancelled(self) -> bool:
        return any(suite.outcome == "cancelled" for suite in self.suites)

    @property
    def passed(self) -> int | None:
        """How many passed, or None when a runner that ran did not say."""
        counts = [s.passed for s in self.suites if s.outcome in ("passed", "failed")]
        return None if not counts or None in counts else sum(counts)  # type: ignore[arg-type]


class TestRun:
    """The tests of one open project. `on` is the composer's switch."""

    #: Not a test class, whatever its name says to pytest.
    __test__ = False

    def __init__(
        self,
        root: Path,
        *,
        env: Mapping[str, str],
        cancel: CancelToken,
        state_dir: Path,
        wrapper: Sequence[str] = (),
        timeout: float = 120.0,
        commands: Mapping[str, str] | None = None,
        refused: Callable[[str], bool] = lambda command: False,
        on: bool = True,
    ) -> None:
        self.on = on
        self._root = Path(os.path.realpath(root))
        self._env = {**env, "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        self._cancel = cancel
        self._wrapper = tuple(wrapper)
        self._timeout = timeout
        self._command = _configured(self._root, commands or {})
        self._refused = refused
        self._memory = _Memory(state_dir, self._root)
        #: The interpreters seen to have pytest, which takes half a second to ask.
        self._with_pytest: set[str] = set()

    def plan(self, touched: Iterable[Path], scratch: Path | None = None) -> list[Suite]:
        """The suites these changes call for, nearest first, without running one."""
        paths = _inside(touched, self._root)
        if not paths:
            return []
        if self._command is not None:
            if not self._command:
                return []
            return [Suite("any", self._root, _shell(self._command), self._command)]
        finder = _Finder(
            self._root, self._env, scratch or Path(tempfile.gettempdir()), self._with_pytest
        )
        return finder.suites(paths)[:_SUITES]

    def run(self, touched: Iterable[Path]) -> Round:
        paths = list(touched)
        # Under a sandbox /tmp is the command's own, so a report there is never read back:
        # `_failures` then goes by the output.
        with tempfile.TemporaryDirectory(prefix="cogito-tests-") as scratch:
            results: list[SuiteResult] = []
            for suite in self.plan(paths, Path(scratch)):
                results.append(self._one(suite, paths))
                if results[-1].outcome == "cancelled":
                    break
        return Round(tuple(results))

    def _one(self, suite: Suite, touched: Sequence[Path]) -> SuiteResult:
        if suite.missing:
            return SuiteResult(suite, "not_verified", detail=suite.missing)
        if self._refused(suite.command):
            return SuiteResult(suite, "not_verified", detail="the person's own rule refuses it")
        slow = self._memory.slow(suite.key)
        if slow and suite.related is None:
            return SuiteResult(suite, "not_verified", timed_out=True, detail=self._too_long())
        result = self._execute(suite, related=slow)
        if result.timed_out and not slow:
            self._memory.note_slow(suite.key)
            if suite.related is not None:
                result = self._execute(suite, related=True)
        if absent := _not_installed(result, [_text(self._root / path) for path in touched]):
            return replace(
                result, outcome="not_verified", failures=(), detail=f"{absent} is not installed"
            )
        return self._compared(result)

    def _too_long(self) -> str:
        return f"its tests take over {self._timeout:g} s"

    def _execute(self, suite: Suite, *, related: bool) -> SuiteResult:
        argv = suite.related if related and suite.related is not None else suite.argv
        binary = shutil.which(argv[0], path=self._env.get("PATH")) or argv[0]
        # Below the window's priority: a suite uses every core, and the app stays usable.
        nice = shutil.which("nice") if os.name == "posix" else None
        started = time.monotonic()
        ran = programs.run(
            [*self._wrapper, *((nice, "-n", "5") if nice else ()), binary, *argv[1:]],
            timeout=self._timeout, cancel=self._cancel, cwd=suite.root,
            env={**self._env, **suite.env}, inherit=False, keep=_OUTPUT_CHARS, quiet=True,
        )
        result = SuiteResult(
            suite, "not_verified", related=related,
            output=_plain(ran.output).replace(f"{suite.root}{os.sep}", ""),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        if ran.stopped:
            return replace(result, outcome="cancelled")
        if ran.timed_out:
            return replace(result, timed_out=True, detail=self._too_long())
        if ran.signal:
            return replace(result, detail=programs.ended(ran.status or 0, ran.signal))
        return _read(result, ran.status or 0)

    def _compared(self, result: SuiteResult) -> SuiteResult:
        """`result` with its new failures marked, once this run is the one remembered next
        (`remember`)."""
        known = self._memory.failing(result.suite.key)
        return replace(
            result, new=tuple(failure for failure in result.failures if failure.id not in known)
        )

    def remember(self, last: Round) -> None:
        """What still fails as the turn ends: old from the next turn on."""
        for result in last.suites:
            if result.outcome in ("passed", "failed", "none"):
                self._memory.note_failing(
                    result.suite.key, [failure.id for failure in result.failures],
                    keep=result.related,
                )

    @staticmethod
    def is_test_run(command: str) -> bool:
        """Whether a shell command the model ran runs tests, all of them or some."""
        return any(
            _WHOLE.match(_named(part.split())) for part in re.split(r"&&|\|\||[;|\n]", command)
        )

    def whole_run(self, command: str) -> bool:
        """Whether a shell command the model ran is one of this project's suites, all of it:
        such a run that passed does not have to be repeated."""
        if any(mark in command for mark in ("|", ";", "&", "\n", "$(", "`")):
            return False
        if self._command:
            return command.strip() == self._command
        text = _named(command.split())
        match = _WHOLE.match(text)
        if match is None:
            return False
        rest = text[match.end():].split()
        return all(word in _WIDE or _HARMLESS.fullmatch(word) for word in rest)


def _named(words: list[str]) -> str:
    """A command from its program's bare name on, without what is set before it."""
    while words and re.fullmatch(r"\w+=\S*", words[0]):
        words = words[1:]
    return " ".join([Path(words[0]).name, *words[1:]]) if words else ""


#: The commands `_Finder` builds, as a model types them.
_WHOLE = re.compile(
    r"(?:(?:uv run |poetry run |pdm run )?(?:python[\d.]*(?:\.exe)? -m )?(?:pytest|unittest)"
    r"|(?:npm|pnpm|yarn|bun)(?:\.cmd)? (?:run )?test|npm t|go test|cargo test"
    r"|mvnw?(?:\.cmd)?(?: -\S+)* (?:test|verify)|gradlew?(?:\.bat)?(?: -\S+)* (?:test|check)"
    r"|(?:bundle exec )?(?:rspec|rake test)|phpunit|pest|make (?:test|check))(?=\s|$)"
)
_WIDE = frozenset({".", "./...", "tests", "tests/", "test", "test/", "discover"})
#: Options that change what a run prints, never which tests it runs.
_HARMLESS = re.compile(
    r"-[qvsxl]+|-r\w*|--tb=\w+|--color=\w+|--verbose|--quiet|--silent|--offline|--workspace"
    r"|--no-fail-fast|-count=1|--"
)


# -- what is remembered of a project --------------------------------------------------


class _Memory:
    """What fails and what is slow in a project, in a file of Cogito's own."""

    def __init__(self, folder: Path, root: Path) -> None:
        self._path = folder / f"{hashlib.sha1(str(root).encode()).hexdigest()[:16]}.json"

    def _load(self) -> dict[str, dict]:
        try:
            read = json.loads(self._path.read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        return {key: value for key, value in read.items() if isinstance(value, dict)} if (
            isinstance(read, dict)
        ) else {}

    def _change(self, key: str, **values: object) -> None:
        kept = self._load()
        kept[key] = {**kept.get(key, {}), **values}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            partial = self._path.with_suffix(f".{os.getpid()}.tmp")
            partial.write_text(json.dumps(kept), "utf-8")
            partial.replace(self._path)
        except OSError as exc:
            log.warning("could not keep what the tests said: %s", exc)

    def slow(self, key: str) -> bool:
        since = self._load().get(key, {}).get("slow")
        return isinstance(since, int | float) and 0 <= time.time() - since < _SLOW_SECONDS

    def note_slow(self, key: str) -> None:
        self._change(key, slow=time.time())

    def failing(self, key: str) -> frozenset[str]:
        listed = self._load().get(key, {}).get("failing")
        return frozenset(map(str, listed)) if isinstance(listed, list) else frozenset()

    def note_failing(self, key: str, ids: Sequence[str], *, keep: bool) -> None:
        """``keep``: only some of the tests ran, so the others stay as they were."""
        before = self.failing(key)
        now = sorted({*ids, *(before if keep else ())})[:_REMEMBERED]
        if now != sorted(before):
            self._change(key, failing=now)


# -- finding a suite --------------------------------------------------------------------


def _configured(root: Path, commands: Mapping[str, str]) -> str | None:
    """`[tests.commands]`' entry for this project: "" turns its tests off, None is no
    entry."""
    for folder, command in commands.items():
        if Path(os.path.realpath(Path(folder).expanduser())) == root:
            return command.strip()
    return None


def _shell(command: str) -> tuple[str, ...]:
    """The person's own command, in the shell the agent has: Git's bash on Windows."""
    return (git_bash() if os.name == "nt" else "sh", "-c", command)


def _inside(touched: Iterable[Path], root: Path) -> list[Path]:
    """The changed files under the project, whether they are still there or not."""
    kept = []
    for path in touched:
        real = Path(os.path.realpath(path if path.is_absolute() else root / path))
        if real.is_relative_to(root) and not _pruned(real.relative_to(root).parts[:-1]):
            kept.append(real)
    return sorted(set(kept))


def _pruned(parts: Iterable[str]) -> bool:
    return any(part in _PRUNED or part.startswith(".") for part in parts)


def _text(path: Path) -> str:
    try:
        return path.read_text("utf-8", errors="replace")
    except OSError:
        return ""


def _files(root: Path, wanted: re.Pattern[str], limit: int = 5000) -> list[Path]:
    """The files under ``root`` whose name matches, never through a linked folder."""
    found: list[Path] = []
    for folder, names, files in os.walk(root):
        names[:] = sorted(name for name in names if not _pruned((name,)))
        found += [Path(folder) / name for name in sorted(files) if wanted.search(name)]
        if len(found) >= limit:
            break
    return found[:limit]


_PY_TEST = re.compile(r"^(?:test_.*|.*_test|tests?)\.py$")


class _Finder:
    def __init__(
        self, root: Path, env: Mapping[str, str], scratch: Path, with_pytest: set[str]
    ) -> None:
        self._with_pytest = with_pytest
        self._root = root
        self._env = env
        self._scratch = scratch

    def suites(self, touched: Sequence[Path]) -> list[Suite]:
        found: dict[str, Suite] = {}
        for suffixes, markers, build in (
            (_PYTHON, _PY_MARKERS, self._python),
            (_NODE, ("package.json",), self._node),
            (frozenset({".go"}), ("go.mod",), self._go),
            (frozenset({".rs"}), ("Cargo.toml",), self._cargo),
            (_JAVA, _JAVA_MARKERS, self._java),
            (frozenset({".rb"}), ("Gemfile", "Rakefile", ".rspec"), self._ruby),
            (frozenset({".php"}), ("composer.json", "phpunit.xml", "phpunit.xml.dist"), self._php),
        ):
            groups: dict[Path, list[Path]] = {}
            for path in touched:
                if path.suffix in suffixes or path.name in markers:
                    # Python needs no manifest: the project's root stands for one.
                    home = self._nearest(path, markers) or (
                        self._root if build == self._python else None
                    )
                    if home is not None:
                        groups.setdefault(home, []).append(path)
            for home, paths in groups.items():
                suite = build(home, paths)
                if suite is not None:
                    found.setdefault(suite.key, suite)
        if not found and (suite := self._make(touched)):
            found[suite.key] = suite
        return list(found.values())

    def _nearest(self, path: Path, names: Sequence[str]) -> Path | None:
        for folder in path.parents:
            if any((folder / name).is_file() for name in names):
                return folder
            if folder == self._root:
                return None
        return None

    def _topmost(self, start: Path, names: Sequence[str]) -> Path:
        """The highest folder from ``start`` up to the project's root that holds one of
        ``names``: a workspace's or a multi-module build's own root."""
        top = start
        for folder in (start, *start.parents):
            if any((folder / name).is_file() for name in names):
                top = folder
            if folder == self._root:
                break
        return top

    def _which(self, *names: str) -> str:
        path = self._env.get("PATH")
        return next((name for name in names if shutil.which(name, path=path)), "")

    # Python

    def _python(self, home: Path, touched: Sequence[Path]) -> Suite | None:
        tests = _files(home, _PY_TEST)
        if not tests:
            return None
        python = self._interpreter(home)
        if not python:
            return Suite("pytest", home, ("python3",), "pytest", missing="Python is not installed")
        shown = os.path.relpath(python, home) if Path(python).is_absolute() else python
        if (home / "manage.py").is_file() and not (
            "DJANGO_SETTINGS_MODULE" in "".join(_text(home / name) for name in _PY_MARKERS)
            and self._has_pytest(python, home)
        ):
            # `--keepdb`: its test database is kept, never one deleted without a question.
            return Suite("unittest", home, (python, "manage.py", "test", "--keepdb"),
                         f"{shown} manage.py test")
        if self._has_pytest(python, home):
            report = self._scratch / f"{len(list(self._scratch.iterdir()))}.xml"
            argv = (
                python, "-m", "pytest", "-q", "--tb=short", "-o",
                f"cache_dir={self._scratch / 'cache'}", f"--junitxml={report}",
            )
            chosen = self._python_related(home, touched, tests)
            return Suite(
                "pytest", home, argv, f"{shown} -m pytest", report=report, env=self._source(home),
                related=(*argv, *chosen) if chosen else None,
            )
        uses = [_text(path) for path in tests[:50]]
        if any(re.search(r"^\s*(?:import|from) pytest", text, re.M) for text in uses) or not any(
            re.search(r"^\s*(?:import|from) unittest", text, re.M) for text in uses
        ):
            return Suite("pytest", home, (python,), f"{shown} -m pytest",
                         missing="pytest is not installed for this project's Python")
        # `unittest` finds by itself only what is importable from here.
        folders = {path.relative_to(home).parts[0] for path in tests if path.parent != home}
        start = next(iter(folders)) if len(folders) == 1 else ""
        where = (
            ("discover", "-s", start) if start and not (home / start / "__init__.py").is_file()
            else ()
        )
        return Suite("unittest", home, (python, "-m", "unittest", *where),
                     " ".join((shown, "-m unittest", *where)), env=self._source(home))

    def _source(self, home: Path) -> dict[str, str]:
        """A `src/` layout imports its package only once installed, or with this."""
        if not (home / "src").is_dir() or (home / "src" / "__init__.py").is_file():
            return {}
        before = self._env.get("PYTHONPATH")
        return {"PYTHONPATH": os.pathsep.join([str(home / "src"), *([before] if before else [])])}

    def _interpreter(self, home: Path) -> str:
        for folder in (home, *home.parents):
            for name in (".venv", "venv"):
                for inside in ("bin/python", "Scripts/python.exe"):
                    if (folder / name / inside).is_file():
                        return str(folder / name / inside)
            if folder == self._root:
                break
        # On Windows `python3` may be the Store's stand-in, which only opens the Store.
        return self._which(*(("python", "python3") if os.name == "nt" else ("python3", "python")))

    def _has_pytest(self, python: str, home: Path) -> bool:
        binary = shutil.which(python, path=self._env.get("PATH")) or python
        if binary not in self._with_pytest and programs.run(
            [binary, "-c", "import pytest"], timeout=20, cwd=home, env=self._env,
            inherit=False, quiet=True,
        ).status == 0:
            self._with_pytest.add(binary)
        return binary in self._with_pytest

    def _python_related(
        self, home: Path, touched: Sequence[Path], tests: Sequence[Path]
    ) -> list[str]:
        """The changed test files, a changed module's own (`test_cart.py`), and the ones
        that name it in an import."""
        chosen = {path for path in touched if path in tests}
        stems = {path.stem for path in touched if path not in tests and path.stem != "__init__"}
        if stems:
            named = "|".join(map(re.escape, sorted(stems)))
            imports = re.compile(rf"^\s*(?:import|from)\b.*\b(?:{named})\b", re.M)
            own = {name for stem in stems for name in (f"test_{stem}.py", f"{stem}_test.py")}
            chosen |= {path for path in tests if path.name in own}
            for path in tests:
                if len(chosen) >= _RELATED_FILES:
                    break
                if path not in chosen and imports.search(_text(path)):
                    chosen.add(path)
        return sorted(path.relative_to(home).as_posix() for path in chosen)[:_RELATED_FILES]

    # Node

    def _node(self, home: Path, touched: Sequence[Path]) -> Suite | None:
        manifest = home / "package.json"
        script, package = self._test_script(manifest)
        while not script and home != self._root:
            # A package of a workspace may leave its tests to the workspace's root.
            above = self._nearest(home, ("package.json",))
            if above is None:
                return None
            home = above
            script, package = self._test_script(home / "package.json")
        if not script or "no test specified" in script or "--watch" in script:
            return None
        manager = self._manager(home, package)
        command = f"{manager} run test"
        wants = package.get("dependencies") or package.get("devDependencies")
        if wants and not any(
            (folder / name).exists()
            for folder in self._up(home)
            for name in ("node_modules", ".pnp.cjs")
        ):
            return Suite("node", home, (manager,), command, missing="node_modules is not installed")
        if not self._which(manager):
            return Suite("node", home, (manager,), command, missing=f"{manager} is not installed")
        env = {
            # Neither fetches a package manager or a dependency on its own.
            "COREPACK_ENABLE_NETWORK": "0", "npm_config_verify_deps_before_run": "false",
            "npm_config_offline": "true", "npm_config_update_notifier": "false",
        }
        if "react-scripts" in script:
            env["CI"] = "true"  # without it, it watches and never ends
        files = [path.relative_to(home).as_posix() for path in touched if path.is_file()]
        return Suite(
            "node", home, (manager, "run", "test"), command, env=env,
            related=self._node_related(home, script, files) if files else None,
        )

    @staticmethod
    def _test_script(manifest: Path) -> tuple[str, dict]:
        try:
            package = json.loads(_text(manifest) or "{}")
        except ValueError:
            return "", {}
        scripts = package.get("scripts") if isinstance(package, dict) else None
        script = scripts.get("test") if isinstance(scripts, dict) else None
        return (script if isinstance(script, str) else ""), (
            package if isinstance(package, dict) else {}
        )

    def _up(self, home: Path) -> list[Path]:
        folders = []
        for folder in (home, *home.parents):
            folders.append(folder)
            if folder == self._root:
                break
        return folders

    def _manager(self, home: Path, package: Mapping[str, object]) -> str:
        named = str(package.get("packageManager") or "").split("@")[0]
        if named in ("npm", "pnpm", "yarn", "bun"):
            return named
        for folder in self._up(home):
            for lock, manager in (
                ("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun"),
                ("bun.lockb", "bun"), ("package-lock.json", "npm"),
            ):
                if (folder / lock).is_file():
                    return manager
        return "npm"

    def _node_related(
        self, home: Path, script: str, files: Sequence[str]
    ) -> tuple[str, ...] | None:
        for name, arguments in (
            ("vitest", ("related", "--run")), ("jest", ("--findRelatedTests",)),
        ):
            if re.search(rf"\b{name}\b", script):
                for folder in self._up(home):
                    where = str(folder / "node_modules" / ".bin")
                    if found := shutil.which(name, path=where):
                        return (found, *arguments, *files)
        return None

    # Go, Rust, Java

    def _go(self, home: Path, touched: Sequence[Path]) -> Suite | None:
        if not _files(home, re.compile(r"_test\.go$"), limit=1):
            return None
        packages = sorted({
            "./" + path.parent.relative_to(home).as_posix() for path in touched
            if path.parent.is_dir()
        })
        return Suite(
            "go", home, ("go", "test", "./..."), "go test ./...",
            related=("go", "test", *packages) if packages else None,
            missing="" if self._which("go") else "Go is not installed",
        )

    def _cargo(self, home: Path, touched: Sequence[Path]) -> Suite | None:
        top = self._topmost(home, ("Cargo.toml",))
        wide = ("--workspace",) if "[workspace" in _text(top / "Cargo.toml") else ()
        name = re.search(
            r"^\[package\][^\[]*?^name\s*=\s*\"([^\"]+)\"", _text(home / "Cargo.toml"),
            re.M | re.S,
        )
        base = ("cargo", "test", "--offline", "--no-fail-fast")
        return Suite(
            "cargo", top, (*base, *wide), " ".join(("cargo test", *wide)),
            related=(*base, "-p", name.group(1)) if name and wide else None,
            missing="" if self._which("cargo") else "cargo is not installed",
        )

    def _java(self, home: Path, touched: Sequence[Path]) -> Suite | None:
        if (home / "pom.xml").is_file():
            top = self._topmost(home, ("pom.xml",))
            maven = self._wrapped(top, "mvnw", ".m2/wrapper/dists") or self._which("mvn")
            return Suite(
                "maven", top, (maven or "mvn", "-o", "-B", "test"), "mvn test",
                missing="" if maven else "Maven is not installed",
            )
        top = self._topmost(home, ("settings.gradle", "settings.gradle.kts"))
        gradle = self._wrapped(top, "gradlew", ".gradle/wrapper/dists") or self._which("gradle")
        return Suite(
            "gradle", top,
            (gradle or "gradle", "--offline", "--no-daemon", "--console=plain", "--continue",
             "test"),
            "gradle test", missing="" if gradle else "Gradle is not installed",
        )

    def _wrapped(self, top: Path, name: str, downloads: str) -> str:
        """The project's own launcher, only once it has downloaded what it launches."""
        script = top / (f"{name}.{'cmd' if name == 'mvnw' else 'bat'}" if os.name == "nt" else name)
        fetched = programs.home_of(self._env) / downloads
        if script.is_file() and fetched.is_dir() and any(fetched.iterdir()):
            return str(script) if os.name == "nt" or os.access(script, os.X_OK) else ""
        return ""

    # Ruby, PHP, make

    def _ruby(self, home: Path, touched: Sequence[Path]) -> Suite | None:
        with_bundle = (home / "Gemfile").is_file()
        prefix = ("bundle", "exec") if with_bundle else ()
        found = self._which("bundle" if with_bundle else "ruby")
        if (home / "spec").is_dir():
            argv = (*prefix, "rspec")
        elif (home / "Rakefile").is_file() and (home / "test").is_dir():
            argv = (*prefix, "rake", "test")
        else:
            return None
        return Suite("ruby", home, argv, " ".join(argv),
                     missing="" if found else "Ruby is not installed")

    def _php(self, home: Path, touched: Sequence[Path]) -> Suite | None:
        for name in ("pest", "phpunit"):
            if (home / "vendor" / "bin" / name).is_file():
                return Suite(
                    "php", home,
                    ("php", f"vendor/bin/{name}", "--colors=never", "--do-not-cache-result"),
                    f"vendor/bin/{name}",
                    missing="" if self._which("php") else "PHP is not installed",
                )
        return None

    def _make(self, touched: Sequence[Path]) -> Suite | None:
        """`make test`, for a change no other suite answers for."""
        for path in touched:
            if path.suffix in _C | _PYTHON | _NODE | {".sh", ".s", ".asm", ".zig", ".lua"}:
                home = self._nearest(path, ("Makefile", "makefile", "GNUmakefile"))
                if home is not None and any(
                    re.search(r"^test\s*:(?!=)", _text(home / name), re.M)
                    for name in ("GNUmakefile", "makefile", "Makefile")
                ):
                    return Suite("any", home, ("make", "test"), "make test",
                                 missing="" if self._which("make") else "make is not installed")
        return None


_PY_MARKERS = ("pyproject.toml", "pytest.ini", "tox.ini", "setup.cfg", "manage.py", "setup.py")
_JAVA_MARKERS = (
    "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts",
)


# -- reading what it said ----------------------------------------------------------------

_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")


def _plain(text: str) -> str:
    return _ANSI.sub("", text).replace("\r\n", "\n").replace("\r", "\n")


#: A run that could not start its tests, not tests that fail.
_ENVIRONMENT = re.compile(
    r"command not found|is not recognized as an internal|no space left on device"
    r"|could not resolve host|network is unreachable|getaddrinfo|ENOTFOUND"
    r"|cannot access .* in offline mode|offline mode|No cached version of"
    r"|dial tcp|no matching package named|requires go >=|toolchain not available"
    r"|Could not find gem|bundler: command not found|Cannot connect to the Docker daemon",
    re.I,
)

#: How a runner opens one failure: its test's name is group 1. What follows it, up to the
#: next one or to `_STOP`, is the error. Every form was produced here by its runner
#: (2026-12-23); a run is read with the first form of its kind that matches.
_OPENS: Mapping[str, tuple[re.Pattern[str], ...]] = {
    "unittest": (re.compile(r"^(?:FAIL|ERROR): (.+)$"),),
    "go": (
        re.compile(r"^\s*--- FAIL: (\S+)"),
        re.compile(r"^# (\S+)(?: \[\S+\])?$"),
    ),
    "cargo": (
        re.compile(r"^---- (\S+) stdout ----$"),
        re.compile(r"^(error(?:\[E\d+\])?: .+)$"),
    ),
    "maven": (
        re.compile(r"^\[ERROR\] {3,}([\w$.]+(?:\.|>)[\w$\[\]>. ]+):\d+"),
        re.compile(r"^\[ERROR\] (\S+\.(?:java|kt):\[\d+,\d+\] .+)$"),
    ),
    "gradle": (
        re.compile(r"^(\S+(?: > .+)+) FAILED$"),
        re.compile(r"^(?:e: )?(\S+\.(?:java|kt):\d+(?::\d+)?:? .*error.*)$"),
    ),
    "node": (
        re.compile(r"^\s*● (?!Console)(.+ › .+|.+)$"),
        re.compile(r"^\s*FAIL {2}(\S+ > .+|\S+\.\w+ \[ .+ \])$"),
        re.compile(r"^\s*\(fail\) (.+?)(?: \[[\d.]+ ?m?s\])?$"),
        re.compile(r"^\s*✖ (?!failing tests:)(.+?) \([\d.]+ ?m?s\)$"),
        re.compile(r"^\s*not ok \d+ -? ?(.+)$"),
        re.compile(r"^ {2,4}\d+\) (.+)$"),
        re.compile(r"^\s*[✕✘✗] (.+?)(?: \([\d.]+ ?m?s\))?$"),
    ),
    "ruby": (
        re.compile(r"^ {2}\d+\) (?!Failure:|Error:)(.+)$"),
        re.compile(r"^(\w\S*#test_\S+)(?: \[.*)?:?$"),
    ),
    "php": (re.compile(r"^\d+\) (\S.*)$"), re.compile(r"^\s*⨯ (.+?)(?:\s+[\d.]+s)?$")),
}
_BUN, _MOCHA = 2, 5
_OPENS_ANY = tuple(form for kind in _OPENS for form in _OPENS[kind])

_STOP = re.compile(
    r"^(?:=== |ok  |FAIL\b|PASS\b|failures:|test result:|Tests?:|Test Suites:|Snapshots:"
    r"|⎯{5}|={10}|Ran \d+ tests?|\[INFO\]|\[ERROR\] *$|BUILD |Finished in|FAILURES!|\d+ tests? "
    r"completed|Failed examples:|\s*\d+ (?:pass|fail)$|warning: |\d+ runs, )"
)
#: Lines of an error that say nothing about it: the runner's own frames.
_NOISE = re.compile(
    r"node_modules|node:internal|\(node:|site-packages|/rustc/|^\s*⎯+|^\s*-{10,}$"
    r"|^\s*at (?:java\.|jdk\.|org\.junit|worker\.)|note: run with `RUST_BACKTRACE"
    r"|^\s*(?:at )?file:///\S+/node_modules/"
)

_PASSED: tuple[re.Pattern[str], ...] = (
    re.compile(r"^Ran (\d+) tests?", re.M),
    re.compile(r"^test result: .*? (\d+) passed", re.M),
    re.compile(r"^\s*Tests:?\s.*?(\d+) passed", re.M),
    re.compile(r"^(?:ℹ|#) pass (\d+)$", re.M),
    re.compile(r"^\s*(\d+) pass(?:ing\b.*)?$", re.M),
    re.compile(r"^\[(?:INFO|ERROR|WARNING)\] Tests run: (\d+),(?!.*Time elapsed)", re.M),
    re.compile(r"^(?:OK \(|Tests: )(\d+)(?: tests?|, Assertions)", re.M),
    re.compile(r"^(\d+) examples?, ", re.M),
    re.compile(r"^(\d+) runs, ", re.M),
    re.compile(r"^(?:=+ )?.*?\b(\d+) passed\b", re.M),
)
#: The ones that count every test, not those that passed.
_COUNTS_ALL = (0, 5, 6, 7, 8)


def _read(result: SuiteResult, status: int) -> SuiteResult:
    suite, output = result.suite, result.output
    if suite.kind == "pytest":
        if status == 5:
            return replace(result, outcome="none")
        if status in (3, 4):
            return replace(result, detail=_last(output, 3) or f"exit status {status}")
        if suite.report is not None and (read := _junit(suite.report, suite.root)) is not None:
            failures, passed = read
            if not failures and status:
                failures = (Failure(suite.command, _last(output, _UNPARSED_LINES)),)
            return replace(
                result, outcome="failed" if failures else "passed", failures=failures,
                passed=passed,
            )
    if status in (126, 127):
        return replace(result, detail=_last(output, 1) or "it could not be started")
    if status == 0:
        passed = _passed(output, 0)
        return replace(result, outcome="none" if passed == 0 else "passed", passed=passed)
    failures = _failures(suite.kind, output)
    if not failures:
        tail = _last(output, _UNPARSED_LINES)
        if _ENVIRONMENT.search(tail):
            return replace(result, detail=_first(_ENVIRONMENT, tail))
        failures = (Failure(suite.command, tail or f"exit status {status}"),)
    return replace(
        result, outcome="failed", failures=failures, passed=_passed(output, len(failures))
    )


_NO_MODULE = re.compile(r"ModuleNotFoundError: No module named '([\w.]+)'")


def _not_installed(result: SuiteResult, changed: Sequence[str]) -> str:
    """The Python package that keeps every test from importing, when no changed file names
    it: this Python is not the project's own, and no change broke that."""
    if not result.failures or result.passed or result.suite.kind not in ("pytest", "unittest"):
        return ""
    named = [_NO_MODULE.search(failure.text) for failure in result.failures]
    if not all(named):
        return ""
    absent = {match.group(1).split(".")[0] for match in named if match}
    if any(re.search(rf"\b{re.escape(name)}\b", text) for name in absent for text in changed):
        return ""
    return ", ".join(sorted(absent))


def _junit(report: Path, root: Path) -> tuple[tuple[Failure, ...], int] | None:
    """What a JUnit report says failed, and how many passed; None when it cannot be read."""
    try:
        tree = ElementTree.parse(report)
    except (OSError, ElementTree.ParseError):
        return None
    failures: list[Failure] = []
    passed = 0
    for case in tree.iter("testcase"):
        said = next((child for child in case if child.tag in ("failure", "error")), None)
        if said is not None:
            name = _node_id(case.get("classname") or "", case.get("name") or "", root)
            text = (said.text or said.get("message") or "").replace(f"{root}{os.sep}", "")
            failures.append(Failure(name, _python_error(text)))
        elif case.find("skipped") is None:
            passed += 1
    return _unique(failures), passed


def _node_id(classname: str, name: str, root: Path) -> str:
    """pytest's own name for a test (`tests/test_a.py::TestX::test_y`), which its report
    writes with dots. A file that did not import is the name alone."""
    parts = (classname or name).split(".")
    for end in range(len(parts), 0, -1):
        file = "/".join(parts[:end]) + ".py"
        if (root / file).is_file():
            return "::".join([file, *parts[end:], *([name] if classname else [])])
    return f"{classname}::{name}" if classname else name


def _failures(kind: str, output: str) -> tuple[Failure, ...]:
    lines = output.splitlines()
    if kind == "node":
        # node:test and mocha repeat each failure, with its error, under this heading.
        for number, line in enumerate(lines):
            if re.fullmatch(r"\s*(?:✖ failing tests:|\d+ failing)", line):
                lines = lines[number + 1:]
                break
    for form in _OPENS.get(kind, _OPENS_ANY):
        opened = [(number, m) for number, line in enumerate(lines) if (m := form.match(line))]
        if not opened:
            continue
        found: dict[str, str] = {}
        ends = [number for number, _ in opened[1:]] + [len(lines)]
        for (number, match), end in zip(opened, ends, strict=True):
            name = match.group(1).strip()
            body = [lines[number]] if kind == "maven" else []
            blank = 0
            for line in lines[number + 1 : end]:
                blank = 0 if line.strip() else blank + 1
                if _STOP.match(line) or blank == 3:
                    break
                body.append(line)
            if form is _OPENS["node"][_BUN]:  # it writes the error before the name
                body = _before(lines, number)
            elif form is _OPENS["node"][_MOCHA]:  # a name takes a line for each `describe`
                while body and not name.endswith(":"):
                    name = f"{name} {body.pop(0).strip()}"
                name = name.rstrip(":")
            text = _clipped(body)
            if len(text) > len(found.get(name, "")) or name not in found:
                found[name] = text
        # A Go test fails with each of its subtests: the subtests say why.
        names = [name for name in found if not any(o.startswith(name + "/") for o in found)]
        return tuple(Failure(name, found[name]) for name in names)
    return ()


def _before(lines: Sequence[str], number: int) -> list[str]:
    body: list[str] = []
    for line in reversed(lines[:number]):
        if re.match(r"^\s*\((?:fail|pass|skip|todo)\)|^\S+\.\w+:$", line):
            break
        body.append(line)
    return body[::-1]


def _python_error(text: str) -> str:
    """pytest's `E` lines and the frames right above them: a deep traceback, or a long
    comparison under the error, is cut and never the error itself."""
    lines = [line for line in text.splitlines() if line.strip() not in ("", "E")]
    error = next((number for number, line in enumerate(lines) if line.startswith("E ")), 0)
    return _clipped(lines[max(0, error - 4):])


def _clipped(lines: Iterable[str]) -> str:
    """A failure's lines without blanks and runner frames, the first `_FAILURE_LINES`."""
    kept = [line.rstrip()[:_LINE_CHARS] for line in lines if line.strip()]
    kept = [line for line in kept if not _NOISE.search(line)] or kept
    kept = kept[:_FAILURE_LINES]
    margin = min((len(line) - len(line.lstrip()) for line in kept), default=0)
    return "\n".join(line[margin:] for line in kept)


def _unique(failures: Iterable[Failure]) -> tuple[Failure, ...]:
    return tuple({failure.id: failure for failure in failures}.values())


def _last(output: str, count: int) -> str:
    lines = [line.rstrip()[:_LINE_CHARS] for line in output.splitlines() if line.strip()]
    return "\n".join(lines[-count:])


def _first(pattern: re.Pattern[str], text: str) -> str:
    return next((line.strip() for line in text.splitlines() if pattern.search(line)), "")


def _passed(output: str, failed: int) -> int | None:
    for number, pattern in enumerate(_PASSED):
        if counts := [int(found) for found in pattern.findall(output)]:
            total = sum(counts)
            return max(0, total - failed) if number in _COUNTS_ALL else total
    return None


# -- what the model reads --------------------------------------------------------------

_PROMPT = (
    "[harness check, not a message from the person] You changed code, so the harness ran the "
    "project's tests before ending the turn. Failing: {count}\n{failures}\n\n"
    "Fix what your change broke: in the code, or in the test when what was asked for makes the "
    "test wrong. Never delete, skip or weaken a test to make it pass. If one of them already "
    "failed before your change, or needs something this machine does not have, leave it and say "
    "so in your final answer.{old}"
)
_OLD = "\n\nAlready failing when the last turn ended, so not from this one: {names}"
#: How a message this module wrote opens, for a history read back (`loop.readback`).
OPENING = _PROMPT.split("{count}", 1)[0]
#: How many failures are written with their error; the rest are only named.
_SHOWN = 8


def message(ran: Round, *, old_too: bool = False) -> str:
    """The repair message: each failure and its error, by the command that ran it. The new
    ones, or with ``old_too`` all of them; the old are named as such either way."""
    parts: list[str] = []
    shown = 0
    for result in ran.suites:
        failures = result.failures if old_too else result.new
        if not failures:
            continue
        where = "" if len(ran.suites) == 1 else f" in {result.suite.root.name}/"
        parts.append(f"\n$ {result.suite.command}{where}")
        rest = []
        for failure in failures:
            if shown < _SHOWN:
                shown += 1
                text = "\n".join("    " + line for line in failure.text.splitlines())
                parts.append(f"- {failure.id}" + (f"\n{text}" if text else ""))
            else:
                rest.append(failure.id)
        if rest:
            more = f" and {len(rest) - 20} more" if len(rest) > 20 else ""
            parts.append(f"- also: {', '.join(rest[:20])}{more}")
    new = {failure.id for failure in ran.new}
    old = [failure.id for failure in ran.failures if failure.id not in new]
    return _PROMPT.format(
        count=len(ran.failures if old_too else new), failures="\n".join(parts),
        old=_OLD.format(names=", ".join(old[:10])) if old else "",
    )


def listing(ran: Round) -> str:
    """What the window's row opens onto: each command and how it ended, then its failures."""
    parts = []
    for result in ran.suites:
        parts.append(f"$ {result.suite.command}")
        if result.outcome == "not_verified":
            parts.append(result.detail)
            continue
        for failure in result.failures:
            parts.append(f"\n{failure.id}")
            parts += ["    " + line for line in failure.text.splitlines()]
        if not result.failures:
            parts.append(_last(result.output, 12))
        parts.append("")
    return "\n".join(parts).strip()
