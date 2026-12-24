"""APP ONLY. `close_plan`: the Architect's one act. It closes the plan the Implementer
carries out and the Verifier audits against, and hands the turn over (`loop.crew`).

A tool, not a form read out of the reply: the call is what ends the Architect's part, so a
message that needs no change never becomes a plan, and what the Verifier holds the work to is
exactly what was closed."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Any

from cogito.provider.base import PayloadShape, Provenance, Reproducibility, Retention, ToolSpec
from cogito.tools.base import ToolContext, ToolResult, parameters

NAME = "close_plan"
_MAX_LIST = 20
_MAX_CHARS = 4000


@dataclass(frozen=True, slots=True)
class Plan:
    problem: str
    constraints: tuple[str, ...]
    design: str
    checks: tuple[str, ...] = ()

    def render(self) -> str:
        lines = [f"Problem: {self.problem}", "Constraints:"]
        lines += [f"{n}. {text}" for n, text in enumerate(self.constraints, 1)] or ["(none)"]
        lines.append(f"Design: {self.design}")
        if self.checks:
            lines += ["Checks:", *(f"$ {command}" for command in self.checks)]
        return "\n".join(lines)

    def as_event(self) -> dict[str, Any]:
        return {**asdict(self), "constraints": list(self.constraints), "checks": list(self.checks)}


#: The handoff, said as the call's result: no message of its own, so a turn on one model is
#: one conversation whose prefix the server already holds.
HANDED = (
    "Plan closed. You are now the Implementer: carry it out now. Write the code, make it "
    "build and run, and stay inside the constraints. Then say in a few lines what you did; "
    "the Verifier runs the checks and audits the diff after that."
)
_WAITS = "Plan closed. The person reads it before anything changes."
_REPLACED = "The plan is replaced. Go on with this one."
_EMPTY = (
    "close_plan needs `problem`, `constraints` and `design`. With none of them it goes on "
    "with the plan already closed, and there is none."
)

_DESCRIPTION = (
    "Close the plan and start the work. Call it once you have read enough, before changing "
    "or running anything. Keep it as short as the task: one line per field for a small one. "
    "With no arguments it goes on with the last plan closed in this conversation, for a "
    "message that asks to carry it out or to continue."
)


def _texts(value: Any) -> tuple[str, ...]:
    """A list as models send it: a list, or lines of text."""
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, list | tuple):
        return ()
    said = (" ".join(str(item).split()).lstrip("-*• ") for item in value)
    return tuple(text[:_MAX_CHARS] for text in said if text)[:_MAX_LIST]


class ClosePlanTool:
    def __init__(self, close: Callable[[Plan | None], str]) -> None:
        #: Given the plan (None to go on with the one held); answers "handed", "waits",
        #: "replaced" or "none".
        self._close = close
        self.spec = ToolSpec(
            name=NAME,
            description=_DESCRIPTION,
            parameters=parameters(
                {
                    "problem": {
                        "type": "string",
                        "description": "What is wrong or missing, and what the person will have.",
                    },
                    "constraints": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "What the result must respect, each one checkable by reading the "
                            "diff or running something."
                        ),
                    },
                    "design": {
                        "type": "string",
                        "description": "How it will be done: the files, and what changes in each.",
                    },
                    "checks": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Shell commands, run from the project's folder, that exit 0 only "
                            "when the work is right: build, tests, benchmarks. Leave it out "
                            "when nothing can be run."
                        ),
                    },
                }
            ),
            aliases={
                "problem": ("goal", "summary"), "constraints": ("restrictions", "requirements"),
                "design": ("plan", "steps", "approach"),
                "checks": ("commands", "tests", "benchmarks", "verification"),
            },
            budget_tokens=300,
            core=True,
            summary="close the plan and start the work",
            provenance=Provenance(
                reproducibility=Reproducibility.MUTABLE,
                retention=Retention.ACKNOWLEDGEMENT,
                shape=PayloadShape.COMPACT,
            ),
            verbatim=("checks",),
        )

    def run(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        problem = str(arguments.get("problem") or "").strip()[:_MAX_CHARS]
        design = arguments.get("design") or ""
        if isinstance(design, list):
            design = "\n".join(str(line) for line in design)
        design = str(design).strip()[:_MAX_CHARS]
        constraints = _texts(arguments.get("constraints"))
        checks = _texts(arguments.get("checks"))
        plan = None
        if problem or design or constraints:
            missing = [
                name for name, given in (("problem", problem), ("design", design)) if not given
            ]
            if missing:
                return ToolResult.error(
                    f"close_plan also needs {' and '.join(f'`{name}`' for name in missing)}.",
                    "bad_arguments",
                )
            plan = Plan(problem, constraints, design, checks)
        what = self._close(plan)
        if what == "none":
            return ToolResult.error(_EMPTY, "bad_arguments")
        if what == "replaced":
            return ToolResult(content=_REPLACED)
        return ToolResult(
            content=HANDED if what == "handed" else _WAITS, metadata={"handoff": True}
        )
