"""The person's own hooks and refusals, from `config.toml`. APP ONLY.

A hook is a command of theirs that runs before a tool call (and may refuse it) or after one
(and may tell the model something): a formatter after every edit, a check before a command.
The contract is Claude Code's (code.claude.com/docs/en/hooks, read 2026-12-23), so a script
written for it works here: the call as JSON on standard input, exit code 2 refuses a call or,
after it, sends standard error to the model, and any other failure is logged and changes
nothing. Its tool names match too (`Edit|Write`, `Bash`), and a path is sent under both names
(`path`, `file_path`).

    [permissions]
    deny = ["shell(git push*)", "read(.env)", "slow_server__*"]

    [[hooks]]
    event = "PostToolUse"
    matcher = "Edit|Write"
    command = "jq -r .tool_input.file_path | xargs ruff format -q"

A refusal is a rule for the model, not a sandbox: `shell(git push*)` does not stop a script
that pushes. Both are read from the person's own file only. A project cannot bring its own,
since a cloned repository would then run a command here.
"""

from __future__ import annotations

import json
import logging
import os
import re
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from cogito import procs
from cogito.cancel import CancelToken
from cogito.config import paths
from cogito.config.settings import HookSettings
from cogito.loop.hooks import HookBus, HookDecision, HookPoint

log = logging.getLogger(__name__)

#: How much of a hook's standard error the model reads: its end, where the reason is.
_SAID_CHARS = 4000
#: How much of a result a hook is sent, so a large one never fills the pipe for nothing.
_RESPONSE_CHARS = 100_000
#: Claude Code's names for tools Cogito calls something else.
_NAMES = {"bash": "shell", "webfetch": "web_fetch", "websearch": "web_search", "task": "delegate"}
#: What a refusal's pattern is compared with, by the first of these arguments a call has.
_AIMS = ("command", "path", "url", "query", "pattern")
#: Where one shell command ends and the next begins. Quotes are not read: a separator inside
#: them splits too, which can only make more pieces to compare.
_SPLIT = re.compile(r"&&|\|\||[;|&\n]")

_DENIED = (
    "The person's own rule `{rule}` refuses this call. Do not look for another way to do the "
    "same; say what you needed it for."
)


def _tool_name(name: str) -> str:
    lowered = name.strip().casefold().removeprefix("mcp__")
    return _NAMES.get(lowered, lowered)


def matches(matcher: str, tool: str) -> bool:
    """Whether ``matcher`` (names joined by ``|``, each with ``*`` allowed) names ``tool``."""
    names = [part for part in matcher.split("|") if part.strip()]
    return not names or any(fnmatchcase(tool.casefold(), _tool_name(part)) for part in names)


def denied(rules: Sequence[str], tool: str, arguments: Mapping[str, Any], root: Path) -> str:
    """The first rule that refuses this call, or ""."""
    for rule in rules:
        name, _, pattern = rule.partition("(")
        if not matches(name, tool):
            continue
        pattern = pattern.strip().removesuffix(")").replace(":*", "*")
        if not pattern or any(fnmatchcase(aim, pattern) for aim in _aims(arguments, root)):
            return rule
    return ""


def _aims(arguments: Mapping[str, Any], root: Path) -> list[str]:
    key = next((key for key in _AIMS if isinstance(arguments.get(key), str)), "")
    value = str(arguments.get(key, "")).strip()
    if key == "command":
        return [value, *(" ".join(part.split()) for part in _SPLIT.split(value))]
    if key == "path":
        # `.env`, `./.env` and the absolute path are one file, and a bare name means that
        # name in any folder, as in a .gitignore.
        full = Path(os.path.normpath(root / Path(value).expanduser()))
        inside = [full.relative_to(root).as_posix()] if full.is_relative_to(root) else []
        return [value, full.as_posix(), full.name, *inside]
    return [value]


def _run(hook: HookSettings, payload: Mapping[str, Any], root: Path, cancel: CancelToken) -> str:
    """Run one hook. What it said on standard error when it exited 2, else ""."""
    options: dict[str, Any] = (
        {"creationflags": procs.NEW_GROUP} if procs.IS_WINDOWS else {"start_new_session": True}
    )
    try:
        process = subprocess.Popen(
            hook.command, shell=True, cwd=root, stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            env=paths.user_environment(), **options,
        )
    except OSError as exc:
        log.warning("the hook %r did not start: %s", hook.command, exc)
        return ""
    sent: bytes | None = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    deadline = time.monotonic() + hook.timeout
    while True:
        try:
            _, said = process.communicate(sent, timeout=0.1)
            break
        except subprocess.TimeoutExpired:
            sent = None  # `communicate` keeps what it was given the first time
            if cancel.cancelled or time.monotonic() > deadline:
                _stop(process)
                if not cancel.cancelled:
                    log.warning("the hook %r took over %g s", hook.command, hook.timeout)
                return ""
    text = said.decode("utf-8", errors="replace").strip()
    if process.returncode == 2:
        return text[-_SAID_CHARS:] or "it gave no reason"
    if process.returncode:
        log.warning("the hook %r exited %d: %s", hook.command, process.returncode, text[-300:])
    return ""


def _stop(process: subprocess.Popen[bytes]) -> None:
    if procs.IS_WINDOWS:
        procs.terminate_trees([process.pid], grace=1.0)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()
    process.wait()


def subscribe(
    bus: HookBus,
    hooks: Sequence[HookSettings],
    deny: Sequence[str],
    *,
    root: Path,
    session_id: str,
    cancel: CancelToken,
    before: bool = True,
    after: bool = True,
) -> None:
    """Attach the person's refusals and hooks. Before the guard's own subscription, so a call
    they refuse asks nothing. ``before`` and ``after`` choose which side is attached."""
    leading = [hook for hook in hooks if hook.event == "PreToolUse"]
    following = [hook for hook in hooks if hook.event == "PostToolUse"] if after else []

    def described(event: str, call: Any) -> dict[str, Any]:
        arguments = dict(call.input)
        if isinstance(arguments.get("path"), str):
            arguments["file_path"] = str(root / Path(arguments["path"]).expanduser())
        return {
            "session_id": session_id, "cwd": str(root), "hook_event_name": event,
            "tool_name": call.name, "tool_input": arguments,
        }

    def on_before(point: HookPoint, payload: Mapping[str, Any]) -> HookDecision | None:
        call = payload["call"]
        if rule := denied(deny, call.name, call.input, root):
            return HookDecision("deny", _DENIED.format(rule=rule))
        for hook in leading:
            if matches(hook.matcher, call.name) and (
                said := _run(hook, described("PreToolUse", call), root, cancel)
            ):
                return HookDecision("deny", f"The person's hook refused this call: {said}")
        return None

    def on_after(point: HookPoint, payload: Mapping[str, Any]) -> HookDecision | None:
        call, result = payload["call"], payload["result"]
        notes = []
        for hook in following:
            if not matches(hook.matcher, call.name) or result.is_error:
                continue
            sent = described("PostToolUse", call)
            sent["tool_response"] = {"content": result.content[:_RESPONSE_CHARS]}
            if said := _run(hook, sent, root, cancel):
                notes.append(said)
        if not notes:
            return None
        return HookDecision("note", "\n\n[the person's hook, after this call]\n" + "\n".join(notes))

    if before and (deny or leading):
        bus.subscribe(HookPoint.BEFORE_TOOL, on_before)
    if following:
        bus.subscribe(HookPoint.AFTER_TOOL, on_after)
