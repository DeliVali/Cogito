"""What Godot printed, as the model reads it: each different problem once, with the file
and line of the project it came from and how many times it happened.

Godot prints an error as a block (`core/io/logger.cpp`, 4.7.1, and tried):

    SCRIPT ERROR: Attempt to call function 'queue_free' in base 'null instance' ...
              at: _process (res://scripts/coin.gd:4)
              GDScript backtrace (most recent call first):
                  [0] _process (res://scripts/coin.gd:4)

An error raised inside the engine names the engine's own source in `at:`, so the line that
matters is the first one of the backtrace inside the project. A game with a mistake in
`_process` prints it every frame, which is why they are counted and not listed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

#: The driver names each file before it loads it (`check`).
FILE_MARK = "COGITO-FILE"
INPUT_MARK = "COGITO-INPUT "
_MAX_PROBLEMS = 20
_MAX_PRINTED = 40
_LINE = 300
#: The most lines after its first that one message is read for.
_MESSAGE_LINES = 12

_HEAD = re.compile(r"^(SCRIPT ERROR|USER ERROR|USER SCRIPT ERROR|SHADER ERROR|ERROR|"
                   r"USER WARNING|WARNING): (.*)$")
_AT = re.compile(r"^\s+at: (?P<what>.*?) \((?P<where>[^()]*:\d+)\)\s*$")
_FRAME = re.compile(r"^\s+\[\d+\] (?P<what>.*?) \((?P<where>[^()]*:\d+)\)\s*$")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_PROGRESS = re.compile(r"^\[\s*(\d+%|DONE)\s*\]")
#: Said of every run or of this machine, never of the project.
_NOISE = (
    "Godot Engine v", "OpenGL API", "Vulkan ", "Metal ", "D3D12 ", "ALSA lib", "WaylandThread",
)
_NOT_THE_PROJECT = (
    "Could not set V-Sync mode", "All audio drivers failed", 'Condition "status < 0"',
    "Unable to load Wayland", "Can't load XCursor", "ObjectDB instances leaked at exit",
    "resources still in use at exit",
)
#: A second line Godot adds about the same mistake, already told by the first.
_ECHO = re.compile(r'^(Failed to load script ".*" with error|Error loading resource: |'
                   r"Failed loading resource: )")


@dataclass(slots=True)
class Problem:
    kind: str
    text: str
    #: `res://scripts/coin.gd:4`, or "" when no line of the project is named.
    where: str = ""
    function: str = ""
    times: int = 1
    #: The file `check` was loading, or "".
    loading: str = ""

    @property
    def warning(self) -> bool:
        return "WARNING" in self.kind

    def line(self) -> str:
        said = self.text if len(self.text) <= _LINE else self.text[:_LINE] + "..."
        place = f"{self.where}: " if self.where else (
            f"{self.loading}: " if self.loading and self.loading not in said else ""
        )
        inside = f" (in {self.function})" if self.function and self.where else ""
        times = f" [{self.times} times]" if self.times > 1 else ""
        return f"- {place}{said}{inside}{times}"


@dataclass(slots=True)
class Output:
    problems: list[Problem]
    printed: list[str]
    #: Inputs the driver could not send, as it said them.
    inputs: list[str]

    @property
    def errors(self) -> list[Problem]:
        return [problem for problem in self.problems if not problem.warning]

    @property
    def warnings(self) -> list[Problem]:
        return [problem for problem in self.problems if problem.warning]


def read(text: str) -> Output:
    problems: list[Problem] = []
    printed: list[str] = []
    inputs: list[str] = []
    loading = ""
    current: Problem | None = None
    placed, extra = False, 0
    for raw in text.splitlines():
        line = _ANSI.sub("", raw).rstrip()
        if (head := _HEAD.match(line)) is not None:
            current, placed, extra = Problem(head[1], head[2].strip(), loading=loading), False, 0
            problems.append(current)
            continue
        if current is not None and line[:1].isspace():
            placed = placed or bool(_AT.match(line))
            _place(current, line)
            continue
        if current is not None and not placed and extra < _MESSAGE_LINES:
            # A message of several lines, as an export's, ends where its `at:` is.
            extra += 1
            current.text = f"{current.text} {line}".strip()
            continue
        current = None
        if line.startswith(FILE_MARK):
            loading = line[len(FILE_MARK):].strip()
        elif line.startswith(INPUT_MARK):
            inputs.append(line[len(INPUT_MARK):])
        elif line and not line.startswith(_NOISE) and not _PROGRESS.match(line):
            printed.append(line)
    return Output(_distinct(problems), printed, inputs)


def _place(problem: Problem, line: str) -> None:
    match = _AT.match(line) or _FRAME.match(line)
    if match is None or problem.where or not match["where"].startswith("res://"):
        return
    problem.where = match["where"]
    if not match["what"].startswith("GDScript::"):
        problem.function = match["what"]


def _distinct(problems: Iterable[Problem]) -> list[Problem]:
    kept: dict[tuple[str, str, str], Problem] = {}
    for problem in problems:
        if any(said in problem.text for said in _NOT_THE_PROJECT):
            continue
        key = (problem.kind, problem.text, problem.where)
        if key in kept:
            kept[key].times += 1
        else:
            kept[key] = problem
    listed = list(kept.values())
    told = [problem for problem in listed if not _ECHO.match(problem.text)]
    # Kept when it is all Godot said: a missing file is told by nothing else.
    explained = {problem.loading for problem in told}
    return [
        problem for problem in listed
        if not _ECHO.match(problem.text) or (not told or problem.loading not in explained)
    ]


def problems(title: str, listed: list[Problem]) -> list[str]:
    if not listed:
        return []
    lines = [f"{title} ({len(listed)}):", *(p.line() for p in listed[:_MAX_PROBLEMS])]
    if len(listed) > _MAX_PROBLEMS:
        lines.append(f"- ... and {len(listed) - _MAX_PROBLEMS} more; fix these first.")
    return lines


def printed(lines: list[str]) -> list[str]:
    """What the game printed: the same line again and again is said once."""
    folded: list[tuple[str, int]] = []
    for line in lines:
        line = line if len(line) <= _LINE else line[:_LINE] + "..."
        if folded and folded[-1][0] == line:
            folded[-1] = (line, folded[-1][1] + 1)
        else:
            folded.append((line, 1))
    if not folded:
        return []
    shown = [f"  {line}" + (f" [{times} times]" if times > 1 else "") for line, times in folded]
    if len(shown) > _MAX_PRINTED:
        half = _MAX_PRINTED // 2
        shown = [*shown[:half], f"  ... {len(shown) - 2 * half} lines left out ...",
                 *shown[-half:]]
    return ["The game printed:", *shown]


# -- the scene at the end -----------------------------------------------------------------


def _paths(rows: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    named: dict[str, Mapping[str, Any]] = {}
    trail: list[str] = []
    for row in rows:
        trail = [*trail[: int(row.get("depth", 0))], str(row.get("name", ""))]
        named["/".join(trail)] = row
    return named


def tree(before: list[Mapping[str, Any]], after: list[Mapping[str, Any]]) -> list[str]:
    """The scene when the run ended, with what changed since its first frame."""
    was, now = _paths(before), _paths(after)
    lines: list[str] = []
    for path, row in now.items():
        first = was.get(path)
        parts = [f"{row['name']} ({row['type']})"]
        for key, label in (("at", "at"), ("size", "size"), ("velocity", "velocity"),
                           ("text", "text")):
            if key not in row:
                continue
            value = f'"{row[key]}"' if key == "text" else str(row[key])
            changed = first is not None and key in first and first[key] != row[key]
            if key == "at" and changed and first is not None:
                # Carried by its parent: the parent's line already says it moved.
                changed = not row.get("depth") or first.get("local") != row.get("local")
            old = f'"{first[key]}"' if changed and key == "text" else (
                str(first[key]) if changed else ""
            )
            parts.append(f"{label} {value}" + (f" (was {old})" if changed else ""))
        if row.get("hidden"):
            parts.append("hidden")
        variables = []
        for name, value in dict(row.get("vars") or {}).items():
            old = dict((first or {}).get("vars") or {}).get(name)
            variables.append(
                f"{name}={value}" + (f" (was {old})" if old is not None and old != value else "")
            )
        if variables:
            parts.append("{" + ", ".join(variables) + "}")
        if first is None and was:
            parts.append("NEW")
        lines.append("  " * (int(row.get("depth", 0)) + 1) + " ".join(parts))
    gone = [path for path in was if path not in now and "/".join(path.split("/")[:-1]) in now]
    if gone:
        lines.append(f"  Gone since the start: {', '.join(gone[:20])}")
    return lines
