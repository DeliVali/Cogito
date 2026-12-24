"""APP ONLY: the composer's plan mode, in which the model reads and answers with a plan.

Claude Code, OpenCode and Gemini CLI all have one: the model may look at the project and may
not change it until the person has read what it means to do (code.claude.com/docs/en/
permission-modes, opencode.ai/docs/agents, geminicli.com/docs/cli/plan-mode, read
2026-12-23). The tool list does not change with the mode, so a local model's server keeps
the prompt it already read; a call the mode does not allow is answered with the reason.

What it allows is what a tool says of itself (`ToolSpec.mutates`, `ToolSpec.operates`), and
`shell` for a command known to only read. That list is short on purpose: anything not
recognised is refused, and the model has `read`, `grep` and `glob` for the rest.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping
from typing import Any

#: Goes after the person's message on every turn of the mode: a fold may have taken the
#: last one away.
PLANNING = (
    "[harness, plan mode] The person wants a plan before anything changes. Look at what you "
    "need (read, grep, glob, the web, commands that only read, such as `git log`). Calls that "
    "change files, run anything else or act on programs are refused in this mode. Then close "
    "the plan with `close_plan`, its design in steps that name the files each one touches. It "
    "ends the turn: say before it what is still theirs to decide, if anything. They will say "
    "when to carry it out."
)
#: Once, on the first turn after the mode is turned off.
ENDED = (
    "[harness, plan mode ended] If this message asks for the plan, call `close_plan` with no "
    "arguments and carry it out."
)
_REFUSED = (
    "Plan mode: `{name}` is not used until the person has read the plan. Go on with what "
    "reading can tell you, and put this step in the plan."
)

_READS = frozenset({"ls", "cat", "head", "tail", "wc", "file", "stat", "du", "pwd", "cd"})
_GIT_READS = frozenset({"log", "status", "diff", "show", "blame", "ls-files", "rev-parse"})
#: Writing to a file, running another program, or text the shell turns into something else.
_NOT_PLAIN = re.compile(r"[<>`$\n\\]")
_JOINS = re.compile(r"&&|\|\||[;|]")
#: git options that write a file or start a program.
_GIT_ACTS = ("--output", "--ext-diff", "--textconv", "-O")


def only_reads(command: str) -> bool:
    """Whether every part of ``command`` is one known to read and print."""
    if _NOT_PLAIN.search(command) or re.search(r"(?<!&)&(?!&)", command):
        return False
    for part in _JOINS.split(command):
        try:
            words = shlex.split(part)
        except ValueError:
            return False
        if not words:
            return False
        if words[0] == "git":
            if len(words) < 2 or words[1] not in _GIT_READS:
                return False
            if any(word.startswith(_GIT_ACTS) for word in words[2:]):
                return False
        elif words[0] not in _READS:
            return False
    return True


def reads_only(spec: Any, arguments: Mapping[str, Any]) -> bool:
    """Whether a call only looks, by what the tool says of itself."""
    if spec.name == "shell":
        return only_reads(str(arguments.get("command", "")))
    if spec.delegates:
        return str(arguments.get("kind") or "").strip().lower() != "write"
    return not (spec.mutates or spec.operates)


class PlanMode:
    """One session's switch. ``on`` is set from the server's thread and read by the loop's."""

    def __init__(self) -> None:
        self.on = False
        self._told = False

    def note(self, text: str) -> str | None:
        """What the model reads after the person's message (`Engine`'s ``turn_note``)."""
        told, self._told = self._told, self.on
        if self.on:
            return PLANNING
        return ENDED if told else None

    def refusal(self, spec: Any, arguments: Mapping[str, Any]) -> str:
        """Why this call waits for the plan to be read, or ""."""
        if not self.on:
            return ""
        return "" if reads_only(spec, arguments) else _REFUSED.format(name=spec.name)
