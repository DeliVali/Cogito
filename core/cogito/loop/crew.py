"""APP ONLY: every change goes through three roles, in this order.

1. The Architect reads, and closes the plan: the problem, the constraints, the design.
2. The Implementer writes the code and makes it build and run: the turn's git diff.
3. The Verifier runs the plan's checks and audits the diff against its constraints. It
   approves the work for a commit, or returns the exact failures to the Implementer.

A message that asks for no change is answered by the Architect and ends there.

**Who does what.** LangGraph holds the order: which role is next, how many times the work
may come back, where a stopped turn goes on. The work inside a role is `Engine`'s, on one
transcript, so changing role costs no request and a local model's server keeps the prompt it
already read. The Architect's limits are refusals, never another tool list, for the same
reason. The Verifier is a subagent: it has not seen how the code came to be, only the plan,
the diff and the results, which is what makes its reading worth having.

**Research.** The Architect sends questions out with `delegate`; each is a Researcher with a
context of its own, and only the Architect writes from what they bring (LangChain's own
finding: several agents writing one text came out uncoordinated, langchain.com/blog/
open-deep-research, read 2026-12-24). The window hears whether a turn began that way.

**On one graphics card.** With no choice made, every role is the model already loaded, told
apart by instructions and context, and the roles share its cached prompt.

**What the harness decides itself.** A check that fails returns the work without asking a
model whether it failed. Nothing is audited when nothing changed, nor twice when the
Implementer answered without changing anything.

LangGraph is imported when it is used: at the first letter of the first message (`warm`), so
the turn does not wait for it, or by the turn itself. It costs 0.6 to 2.2 s and 59 MB, more
than half of it LangSmith's client, which it imports whole (measured 2026-12-24, langgraph
1.3.6), and an app that is only open pays none of it. Its tracing is off here whatever
the environment says, so a conversation never leaves through it.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, TypedDict

from cogito.config.roles import ARCHITECT, IMPLEMENTER, RESEARCHER, RETURNS, VERIFIER
from cogito.loop import gitdiff
from cogito.loop.changes import build_turn_changes
from cogito.loop.plan import reads_only
from cogito.loop.state import RunState, StopReason
from cogito.tools.close_plan import Plan

log = logging.getLogger(__name__)

# ruff: noqa: E501 - the harness's own texts, one line each as the model reads them.
#: In the system message, once: the notes of each turn stay one line.
STANDING = """\
# How work is done here
Every change goes through three roles, in this order. The harness says when the role changes.
- Architect: you start here on every message. Read what you need, then call `close_plan` with the problem, the constraints and the technical design. Nothing is changed or run before that. A message that asks for no change (a question, a greeting) is just answered, with no plan. When it needs research first (an open question, a technique to choose, a flaw to find), split it into questions that do not depend on each other and send each to a `delegate`, the Researcher; put together what they bring yourself.
- Implementer: you, once the plan is closed. Write the code and make it build and run. If the plan turns out wrong, close a corrected one and go on.
- Verifier: another reader, who runs the plan's checks and audits the diff against the constraints. It approves the work for a commit or returns the exact failures for you to fix."""

ARCHITECT_NOTE = "[harness] You are the Architect."
RESEARCH = "research"
BUILD = "build"
_ASKED = {
    RESEARCH: " The person asked for research first: send its questions to `delegate` before you plan or answer.",
    BUILD: " The person asked for no research: read the project and close the plan.",
}
_REFUSED = (
    "You are the Architect: `{name}` waits until the plan is closed. Read what you still "
    "need, then call `close_plan`; you carry it out right after."
)
#: What needs no plan: it changes no code, and is asked about by itself.
_NOT_WORK = frozenset({"generate", "voice_speak", "voice_listen"})
_RETURNED = (
    "[harness, the Verifier returned the work, {n} of {limit}] You are the Implementer. It is "
    "not approved for these reasons. Fix exactly them, then say in a line or two what you "
    "changed. If one is wrong, say why and leave it.\n{failures}"
)
_APPROVED = "[harness, the Verifier approved the work]{passed}"
_REJECTED = "[harness, the Verifier did not approve the work]\n{failures}"
_NO_VERDICT = "[harness, the Verifier gave no verdict]"
_SPOKE = (
    "[harness] You are the Implementer. The person wrote while the work was being verified."
)

AUDIT = """\
You are the Verifier. Another agent wrote the change below for a person, following a closed plan. You have not seen how; read it as someone who has to answer for it. The person does not see your steps.

- You only read: read, grep, glob, the web. The harness already ran the plan's checks and gives you the results; other tools listed here are refused.
- For each constraint, find in the diff, or in the code around it, whether it holds.
- Look for what the diff itself breaks: wrong logic, a case it misses, an error swallowed, a secret or a stray file added, something changed that nobody asked for.
- Report only what you confirmed by reading, with the file and line. Taste, style and ideas for later are not failures.
- You have at most {steps} steps. Make each call without a line before it.

End your answer with exactly one of these, in this form:

VERDICT: APPROVED
COMMIT: <one line that says what the change does, in the style of the project's commits>

VERDICT: REJECTED
1. <file:line> <what fails, and which constraint or what goes wrong> (one line each, in the language the person wrote in)

# What the person asked
{asked}

# The closed plan
{plan}

# Checks, run by the harness
{checks}
{subjects}
# The diff
{diff}"""
AUDIT_STEPS = 24
_NOW = (
    "You audit without a plan: judge the change by itself and by what the project's own "
    "instructions ask."
)
#: The diff in the Verifier's opening message; the rest is in a file it can read.
DIFF_TOKENS = 12_000
#: The end of a check's output that a failure carries.
_OUTPUT_CHARS = 2_500
#: What a shell answers for a command that is not there or cannot run: the check is wrong or
#: the machine lacks it, which says nothing about the work.
_NOT_RUN = frozenset({126, 127})

_VERDICT = re.compile(r"^[\s>*_`#]*VERDICT\s*[:：]?[\s*_`]*(APPROVED|REJECTED)\b", re.I | re.M)
_COMMIT = re.compile(r"^[\s>*_`]*COMMIT\s*:\s*[*_`]*(.+?)[*_`\s]*$", re.I | re.M)
_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s+(.*\S)")


@dataclass(frozen=True, slots=True)
class Check:
    command: str
    #: None when it could not run at all.
    ok: bool | None
    output: str = ""

    def as_event(self) -> dict[str, Any]:
        return {"command": self.command, "ok": self.ok}


@dataclass(frozen=True, slots=True)
class Verdict:
    #: True, False, or None when the Verifier gave none.
    approved: bool | None
    failures: tuple[str, ...] = ()
    commit: str = ""
    checks: tuple[Check, ...] = ()
    files: tuple[str, ...] = ()
    #: Each file's content when it was audited, so only that is committed.
    content: tuple[str | None, ...] = ()

    def listed(self) -> str:
        return "\n".join(f"{n}. {text}" for n, text in enumerate(self.failures, 1))


def _digests(root: Path, files: Sequence[str]) -> tuple[str | None, ...]:
    def digest(name: str) -> str | None:
        try:
            return hashlib.sha256((root / name).read_bytes()).hexdigest()
        except OSError:  # deleted, which is a state too
            return None

    return tuple(digest(name) for name in files)


def read_verdict(text: str) -> Verdict:
    """The Verifier's words as a verdict. The last one counts: a model may restate the form
    before it answers."""
    given = list(_VERDICT.finditer(text))
    if not given:
        return Verdict(None)
    found = given[-1]
    after = text[found.end():]
    if found.group(1).upper() == "APPROVED":
        said = _COMMIT.search(after)
        return Verdict(True, commit=said.group(1).strip()[:200] if said else "")
    items: list[str] = []
    for line in after.splitlines():
        if item := _ITEM.match(line):
            items.append(item.group(1))
        elif items and line.strip():
            items[-1] += " " + line.strip()
    if not items and after.strip():
        items = [after.strip()]
    return Verdict(False, tuple(items) or ("The Verifier rejected it without saying why.",))


class _Turn(TypedDict, total=False):
    """What LangGraph carries: where the turn is, never its content."""

    where: str
    ends: bool
    returned: int


@dataclass
class _Running:
    """One turn, kept while it can still be resumed."""

    state: RunState
    asked: str
    #: What the person attached; its images are the Verifier's too.
    attachments: Sequence[Any] = ()
    where: str = ARCHITECT
    returned: int = 0
    part: Any = None
    #: How the current role starts: a call that returns its part.
    start: Callable[[], Any] | None = None
    reason: StopReason = StopReason.END_TURN
    before: str | None = None
    audited: str | None = None
    snapshots: gitdiff.Snapshots | None = None


#: Takes the Verifier's opening message and answers with its words ("" when it could not).
Audit = Callable[[str, RunState, Sequence[Any]], str]
#: Puts the role's model in place for one part and says which it is.
Seat = Callable[[str], contextlib.AbstractContextManager[str]]


@contextlib.contextmanager
def _nobody(role: str) -> Iterator[str]:
    yield ""


class Crew:
    """One conversation's three roles. The engine's thread runs it; the server's reads it."""

    def __init__(
        self,
        root: Path,
        *,
        emit: Callable[[Mapping[str, Any]], None] = lambda event: None,
        plan_only: Callable[[], bool] = lambda: False,
        returns: Callable[[], int] = lambda: RETURNS,
        clip: Callable[[str], str] = lambda text: text,
    ) -> None:
        self._root = Path(root)
        self._emit = emit
        self._plan_only = plan_only
        self._returns = returns
        self._clip = clip
        self.engine: Any = None
        self.audit: Audit | None = None
        self.seat: Seat = _nobody
        #: The Researcher's own model for one subagent, or None for the one at work.
        #: Loads what a turn needs before the first one is sent (`warm`).
        self.warm: Callable[[], None] = lambda: None
        self.researcher: Callable[[], Mapping[str, Any] | None] = lambda: None
        #: The roles whose model takes images.
        self.who_sees: Callable[[], Sequence[str]] = lambda: ()
        #: The model a place uses now, as the person knows it.
        self.model_of: Callable[[str], str] = lambda place: ""
        #: Who holds the pen now. Outside a turn run in roles nobody is limited.
        self.role = IMPLEMENTER
        self.plan: Plan | None = None
        self.verdict: Verdict | None = None
        self._turn: _Running | None = None
        self._goal = 0
        self._asked = ""
        self._mode = ""

    # -- what the hooks and the tool ask -------------------------------------------------

    def close(self, plan: Plan | None) -> str:
        """`close_plan` was called (`tools.close_plan.ClosePlanTool`)."""
        if plan is None and self.plan is None:
            return "none"
        if plan is not None:
            self.plan = plan
        handing = self.role == ARCHITECT
        if plan is not None or handing:
            self._emit({"type": "plan_closed", "plan": self.plan.as_event()})
        if not handing:
            return "replaced"
        self._shown(BUILD)
        return "waits" if self._plan_only() else "handed"

    def refusal(self, spec: Any, arguments: Mapping[str, Any]) -> str:
        """Why the Architect does not make this call yet, or ""."""
        if self.role != ARCHITECT:
            return ""
        if spec.name in _NOT_WORK:
            return ""
        if reads_only(spec, arguments):
            if spec.delegates:
                self._shown(RESEARCH)
            return ""
        return _REFUSED.format(name=spec.name)

    def note(self, text: str) -> str | None:
        if self.role != ARCHITECT:
            return None
        asked, self._asked = self._asked, ""
        return ARCHITECT_NOTE + _ASKED.get(asked, "")

    def ask_mode(self, mode: str) -> None:
        """`/research` and `/build`: how the next turn starts, instead of the Architect's
        own reading of the message."""
        self._asked = mode if mode in _ASKED else ""

    def _shown(self, mode: str) -> None:
        """Say once a turn whether it began with research or went to the work."""
        if not self._mode:
            self._mode = mode
            self._emit({"type": "mode", "mode": mode})

    def forget(self) -> None:
        """A new conversation holds no plan of the old one."""
        self.plan = self.verdict = None
        self._let_go()

    def set_goal(self, returns: int) -> None:
        """`/goal`: this many returns for the next turn, instead of the usual few."""
        self._goal = max(0, returns)

    # -- a turn ----------------------------------------------------------------------------

    def run(
        self, text: str, state: RunState, begin: Callable[[], Any], attachments: Sequence[Any] = ()
    ) -> Any:
        """One turn in roles. ``begin`` opens it (`Engine.run` with the message)."""
        self._let_go()
        self._mode = ""
        turn = self._turn = _Running(state, asked=text, attachments=attachments, start=begin)
        return self._drive(turn)

    def resume(self, state: RunState, again: Callable[[], Any]) -> Any:
        """Carry on the turn a provider failure stopped, in the role it stopped in."""
        turn = self._turn
        if turn is None:  # stopped before this process, or outside the roles
            self.role = IMPLEMENTER
            return again()
        turn.state, turn.reason = state, StopReason.END_TURN
        if turn.where != VERIFIER:
            turn.start = again
        return self._drive(turn)

    def commit(self, message: str) -> dict[str, Any]:
        """Commit what the Verifier approved, if it is still what is on disk."""
        verdict = self.verdict
        if verdict is None or not verdict.approved or not verdict.files:
            return {"ok": False, "problem": "not_approved"}
        if _digests(self._root, verdict.files) != verdict.content:
            return {"ok": False, "problem": "changed"}
        made, said = gitdiff.commit(self._root, verdict.files, message)
        if not made:
            return {"ok": False, "problem": "git", "log": said[-2000:]}
        self.verdict = None
        return {"ok": True, "commit": said}

    def review(self, state: RunState) -> Verdict | None:
        """`/audit`: the Verifier alone, on what is not committed. None when there is nothing."""
        changes = gitdiff.working_changes(self._root)
        if changes is None or not changes.files:
            return None
        diff = "\n".join(f"# {file.path} ({file.status})\n{file.diff}" for file in changes.files)
        files = tuple(file.path for file in changes.files)
        before, self.role = self.role, VERIFIER
        try:
            with self.seat(VERIFIER) as model:
                self._emit({"type": "role", "role": VERIFIER, "model": model})
                verdict = self._judge(state, "", diff, files, plan=None)
        finally:
            self.role = before
        self.verdict = verdict
        self._tell(verdict, 0, 0)
        return verdict

    def worker(self, name: str, arguments: Mapping[str, Any]) -> dict[str, str]:
        """Whose work a call is, for the window's row: the role at work, the Researcher's for
        a subagent it is sent on, the place's for something made."""
        place = self.role
        if name == "delegate":
            place = RESEARCHER
        elif name == "generate":
            from cogito.tools.media.tool import kind_of

            place = kind_of(arguments)
        return {"role": place, "model": self.model_of(place)}

    def _drive(self, turn: _Running) -> Any:
        self.engine.in_parts(True)
        try:
            from langsmith import tracing_context

            with tracing_context(enabled=False):
                _graph().invoke(
                    {"where": turn.where, "returned": turn.returned},
                    {"configurable": {"crew": self}, "recursion_limit": 1000},
                )
            result = self.engine.finish(turn.state, turn.part, turn.reason)
        finally:
            self.engine.in_parts(False)
            self.role = IMPLEMENTER
            self._goal = 0
        if result.stop_reason is not StopReason.PROVIDER_FAILURE:
            self._let_go()
        return result

    def _let_go(self) -> None:
        if self._turn is not None and self._turn.snapshots is not None:
            self._turn.snapshots.close()
        self._turn = None

    # -- the roles, as LangGraph's nodes ---------------------------------------------------

    def _work(self, role: str) -> dict[str, Any]:
        """The Architect's or the Implementer's part."""
        turn = self._turn
        turn.where = self.role = role
        with self.seat(role) as model:
            self._emit({"type": "role", "role": role, "model": model})
            if role == IMPLEMENTER and turn.snapshots is None:
                turn.snapshots = gitdiff.Snapshots(self._root)
                turn.before = turn.snapshots.take()
            start, turn.start = turn.start, None
            turn.part = start() if start is not None else self.engine.go_on(turn.state, "")
        handed = turn.part.stop_reason is StopReason.HANDOFF
        if role == ARCHITECT:
            if handed:
                self.engine.amend("The closed plan:\n" + self.plan.render())
            return {"where": IMPLEMENTER, "ends": not handed or self._plan_only()}
        return {"where": VERIFIER, "ends": turn.part.stop_reason is not StopReason.END_TURN}

    def _verify(self) -> dict[str, Any]:
        turn = self._turn
        turn.where = self.role = VERIFIER
        done = {"where": VERIFIER, "ends": True, "returned": turn.returned}
        after = turn.snapshots.take() if turn.snapshots is not None else None
        if turn.before is not None and after is not None:
            files, diff = turn.snapshots.changed(turn.before, after)
            state_now = after
        else:
            # No repository, or git was too slow: what the file tools wrote.
            changed = build_turn_changes(dict(turn.part.file_changes)).files
            files = tuple(file.path for file in changed)
            diff = "\n".join(f"# {file.path} ({file.status})\n{file.diff}" for file in changed)
            state_now = diff
        checks = self.plan.checks if self.plan is not None else ()
        if not files and not checks:
            return done
        if turn.audited is not None and state_now == turn.audited:
            # Returned, and answered without a change: the verdict stands and the person
            # has both.
            return done
        turn.audited = state_now
        limit = self._goal or self._returns()
        with self.seat(VERIFIER) as model:
            self._emit({"type": "role", "role": VERIFIER, "model": model})
            verdict = self._judge(turn.state, turn.asked, diff, files, plan=self.plan)
        if verdict is None:
            turn.reason = StopReason.USER_INTERRUPT
            return done
        self.verdict = verdict
        left = limit - turn.returned
        if self.engine.pending_steer_count() and not turn.state.cancel.cancelled:
            # The person spoke meanwhile: it is delivered now, with what the Verifier found.
            self._tell(verdict, turn.returned, limit)
            note = _SPOKE + ("\n" + verdict.listed() if verdict.failures else "")
            turn.start = lambda: self.engine.go_on(turn.state, note)
            return {"where": IMPLEMENTER, "ends": False, "returned": turn.returned}
        if verdict.approved is False and left > 0:
            turn.returned += 1
            self._tell(verdict, turn.returned, limit, returned=True)
            note = _RETURNED.format(n=turn.returned, limit=limit, failures=verdict.listed())
            turn.start = lambda: self.engine.go_on(turn.state, note)
            return {"where": IMPLEMENTER, "ends": False, "returned": turn.returned}
        self._tell(verdict, turn.returned, limit)
        self.engine.add_note(turn.state, _closing(verdict))
        return done

    def _judge(
        self, state: RunState, asked: str, diff: str, files: Sequence[str],
        *, plan: Plan | None,
    ) -> Verdict | None:
        """The checks, and only when none fails the audit. None when the person stopped it."""
        checks: list[Check] = []
        for command in plan.checks if plan is not None else ():
            result = self.engine.run_check(command, state)
            if state.cancel.cancelled:
                return None
            code = result.metadata.get("exit_code")
            ok = None if code is None or code in _NOT_RUN else code == 0
            checks.append(Check(command, ok, result.content[-_OUTPUT_CHARS:].strip()))
        held = {
            "checks": tuple(checks), "files": tuple(files),
            "content": _digests(self._root, files),
        }
        if failed := [check for check in checks if check.ok is False]:
            return Verdict(
                False,
                tuple(f"`{check.command}` fails:\n{check.output}" for check in failed),
                **held,
            )
        if not files:
            return Verdict(True, **held)
        ran = "\n".join(
            f"$ {check.command}\n"
            + ("passed" if check.ok else f"could not run here: {check.output[-400:]}")
            for check in checks
        )
        subjects = gitdiff.recent_subjects(self._root)
        opening = AUDIT.format(
            steps=AUDIT_STEPS,
            asked=asked.strip()[:4000] or "(only the review)",
            plan=plan.render() if plan is not None else _NOW,
            checks=ran or "The plan has none.",
            subjects="\n# The project's last commits\n" + "\n".join(subjects) + "\n"
            if subjects else "",
            diff=self._clip(diff),
        )
        try:
            sent = self._turn.attachments if self._turn is not None else ()
            images = [item for item in sent if getattr(item, "kind", "") == "image"]
            said = self.audit(opening, state, images) if self.audit is not None else ""
        except Exception:  # the work is done; it is only not audited
            log.exception("the Verifier failed")
            said = ""
        if state.cancel.cancelled:
            return None
        return replace(read_verdict(said), **held)

    def _tell(
        self, verdict: Verdict, count: int, limit: int, *, returned: bool = False
    ) -> None:
        self._emit({
            "type": "audit",
            "approved": verdict.approved,
            "failures": list(verdict.failures),
            "checks": [check.as_event() for check in verdict.checks],
            "files": list(verdict.files),
            "commit": verdict.commit,
            "returned": returned,
            "round": count,
            "limit": limit,
        })


def _closing(verdict: Verdict) -> str:
    """What the next request reads about how this turn ended, and a reopened thread draws."""
    if verdict.approved is None:
        return _NO_VERDICT
    if not verdict.approved:
        return _REJECTED.format(failures=verdict.listed())
    passed = [check.command for check in verdict.checks if check.ok]
    text = _APPROVED.format(passed="".join(f"\npassed: {command}" for command in passed))
    return f"{text}\nCOMMIT: {verdict.commit}" if verdict.commit else text


_compiled: Any = None
_compiling = threading.Lock()


def _graph() -> Any:
    """The roles' order as a LangGraph graph, compiled once for every conversation."""
    global _compiled
    with _compiling:
        if _compiled is None:
            from langchain_core.runnables import RunnableConfig
            from langgraph.graph import END, START, StateGraph

            def crew(config: RunnableConfig) -> Crew:
                return config["configurable"]["crew"]

            def architect(turn: _Turn, config: RunnableConfig) -> dict[str, Any]:
                return crew(config)._work(ARCHITECT)

            def implementer(turn: _Turn, config: RunnableConfig) -> dict[str, Any]:
                return crew(config)._work(IMPLEMENTER)

            def verifier(turn: _Turn, config: RunnableConfig) -> dict[str, Any]:
                return crew(config)._verify()

            def following(turn: _Turn) -> str:
                return END if turn.get("ends") else turn["where"]

            # The functions' annotations are text here (`from __future__`), and LangGraph
            # reads them to know which ones take the configuration.
            for node in (architect, implementer, verifier):
                node.__annotations__ = {"turn": _Turn, "config": RunnableConfig}
            graph = StateGraph(_Turn)
            graph.add_node(ARCHITECT, architect)
            graph.add_node(IMPLEMENTER, implementer)
            graph.add_node(VERIFIER, verifier)
            graph.add_conditional_edges(
                START, lambda turn: turn["where"], [ARCHITECT, IMPLEMENTER, VERIFIER]
            )
            graph.add_conditional_edges(ARCHITECT, following, [IMPLEMENTER, END])
            graph.add_conditional_edges(IMPLEMENTER, following, [VERIFIER, END])
            graph.add_conditional_edges(VERIFIER, following, [IMPLEMENTER, END])
            _compiled = graph.compile()
        return _compiled


_warmed = threading.Event()


def warm(also: Callable[[], None] = lambda: None) -> None:
    """Load LangGraph, and what ``also`` loads, on a thread of their own: the person has
    started to write, so the first message does not wait for them."""
    if _warmed.is_set():
        return
    _warmed.set()

    def load() -> None:
        _graph()
        also()

    threading.Thread(target=load, name="cogito-crew-warm", daemon=True).start()
