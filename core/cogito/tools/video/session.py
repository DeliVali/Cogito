"""OpenShot's sessions: the tool's own, with no window, and the person's editor.

A session is a host process that holds one project and answers commands. The tool uses
two kinds and never mixes them:

- Its own, for one call. `session serve` is started with no display at all and a session
  folder made for it, loads the project file, answers the call's commands and is stopped.
  The project file is the state between calls, so nothing is left running and nothing can
  go stale.
- The person's editor. An open OpenShot window publishes a session in the person's own
  session folder; when one holds the project the call is about, the commands go there, so
  the person watches each change and their undo takes it back. The tool never starts,
  stops or discards anything in such a session.

Every command is one run of OpenShot's command line (`program.call`); nothing here speaks
its socket protocol, which is OpenShot's to change.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cogito.cancel import CancelToken

from . import leftovers, program

__all__ = ["OpenShot", "Reply", "Session", "SessionError"]

#: A host answers once the project is loaded: a second for an empty one (measured,
#: 2026-12-02), longer for a project with hundreds of clips.
START_SECONDS = 90.0
#: OpenShot's own wait for one command (`--timeout`); the run is ended a little after it.
ASK_SECONDS = 30.0
_GRACE = 10.0
_TAIL = 1200
#: Codes of a command that did not get an answer: it timed out, or could not reach
#: OpenShot. Not `usage` (a command this OpenShot lacks) nor `cancelled`.
_UNANSWERED = ("timeout", "connection_failed")


class SessionError(Exception):
    """A session could not be started or reached; ``kind`` names why for the result."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True, slots=True)
class Reply:
    """What one command answered."""

    ok: bool
    #: The answer's data, as OpenShot's JSON gives it.
    data: Any = None
    #: The answer when it is text and not JSON: the timeline as text, a command's help.
    text: str = ""
    #: OpenShot's error code (`not_found`, `validation_error`, `revision_conflict`...), or
    #: `cancelled`, `timeout`, `not_started`, `usage`, `failed`.
    code: str = ""
    message: str = ""
    details: Any = None
    #: The project's revision after the command, for a command a session answered.
    revision: int | None = None
    #: The ids a batch's named steps made.
    refs: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Session:
    id: str
    #: The folder its record is in: the tool's own for a session it started, None for the
    #: person's editor, whose record is in their session folder.
    registry: Path | None
    #: "headless" (the tool's) or "gui" (the person's window).
    mode: str
    #: The project file it holds, "" when it holds none.
    project: str = ""
    revision: int = 0
    dirty: bool = False

    @property
    def live(self) -> bool:
        return self.mode == "gui"


def _json_line(text: str) -> Any:
    """The JSON a command printed: all of ``text``, or its last line that is an object
    (a library may print a warning before it)."""
    stripped = text.strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except ValueError:
        pass
    for line in reversed(stripped.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


def reply_of(called: program.Called) -> Reply:
    """A finished command as a `Reply`: JSON on stdout is the answer, text on stdout is a
    text answer, and anything else is an error read from stderr."""
    if called.status == -1:
        return Reply(False, code="cancelled", message="It was stopped.")
    if called.status == -2:
        return Reply(False, code="timeout", message="OpenShot did not answer in time.")
    if called.status == 127:
        return Reply(False, code="not_started", message=called.err.strip()[-_TAIL:])
    if called.status == 0:
        parsed = _json_line(called.out)
        if isinstance(parsed, dict) and parsed.get("ok") is True:
            result = parsed.get("result")
            if isinstance(result, dict) and "data" in result and "revision" in result:
                revision = result.get("revision")
                refs = result.get("refs")
                return Reply(
                    True, data=result["data"],
                    revision=revision if isinstance(revision, int) else None,
                    refs=refs if isinstance(refs, dict) else {},
                )
            return Reply(True, data=result)
        if parsed is None:
            return Reply(True, text=called.out.rstrip("\n"))
    failed = _json_line(called.err)
    if isinstance(failed, dict) and isinstance(failed.get("error"), dict):
        error = failed["error"]
        return Reply(
            False, code=str(error.get("code") or "failed"),
            message=str(error.get("message") or ""), details=error.get("details"),
        )
    said = (called.err.strip() or called.out.strip())[-_TAIL:]
    return Reply(False, code="usage" if called.status == 2 else "failed", message=said)


class OpenShot:
    """One OpenShot install, asked through its command line."""

    def __init__(
        self,
        install: program.Install,
        *,
        scratch: Path,
        caller: program.Caller = program.call,
        spawner: program.Spawner = program.spawn,
        ender: Callable[[Any], None] = program.end,
        environ: Mapping[str, str] | None = None,
        home: Path | None = None,
    ) -> None:
        self.install = install
        #: Where the tool's own sessions keep their folder, inside Cogito's cache.
        self._scratch = scratch
        self._call = caller
        self._spawn = spawner
        self._end = ender
        self._environ = environ
        #: OpenShot's home for what the tool runs itself, so the person's own OpenShot
        #: settings, recent projects and logs are left alone.
        self._home = home

    # -- one command -------------------------------------------------------------------

    def ask(
        self,
        session: Session | None,
        words: Sequence[str],
        *,
        stdin: bytes | None = None,
        timeout: float = ASK_SECONDS,
        cancel: CancelToken | None = None,
        persons: bool = False,
    ) -> Reply:
        """Run one command: in ``session``, or with none for what needs no project (help,
        the effect, profile and preset catalogues). ``persons`` asks about the person's
        own OpenShot (the list of their open editors) instead of the tool's."""
        argv = [*self.install.argv, "--cli"]
        if session is not None:
            argv += ["--session", session.id]
        argv += ["--timeout", str(max(1, int(timeout))), *words]
        if session is not None and session.registry is not None:
            env = program.headless_env(session.registry, self._environ, home=self._home)
        elif session is not None or persons:
            env = program.client_env(self._environ)
        else:
            env = program.headless_env(None, self._environ, home=self._home)
        return reply_of(
            self._call(
                argv, env=env, timeout=timeout + max(1.0, min(_GRACE, timeout)),
                cancel=cancel, stdin=stdin,
            )
        )

    # -- the tool's own session ----------------------------------------------------------

    @contextlib.contextmanager
    def headless(
        self, project: Path | None, cancel: CancelToken | None = None
    ) -> Iterator[Session]:
        """A session with no window that holds ``project`` (or a new, empty project), for
        the length of the `with`. It is stopped on the way out, whatever happened."""
        self._scratch.mkdir(parents=True, exist_ok=True)
        registry = Path(tempfile.mkdtemp(prefix="session-", dir=self._scratch))
        # Which process this session is for, so a later sweep can end a host whose
        # caller died before it could stop it.
        (registry / leftovers.OWNER).write_text(program.identity(os.getpid()), encoding="utf-8")
        words = [*self.install.argv, "--cli", "session", "serve"]
        if project is not None:
            words += ["--project", str(project)]
        process = None
        session: Session | None = None
        try:
            try:
                if self._home is not None:
                    self._home.mkdir(parents=True, exist_ok=True)
                process = self._spawn(
                    words, env=program.headless_env(registry, self._environ, home=self._home),
                    log=registry / "host.log",
                )
            except OSError as exc:
                raise SessionError("not_started", f"OpenShot could not be started: {exc}") from exc
            session = self._await(registry, process, cancel)
            yield session
        finally:
            if session is not None and process is not None and process.poll() is None:
                # What was meant to be kept is saved by now; the rest goes with the session.
                # After «Detener» it is not waited for long, and a host that refuses to
                # stop (an export running, a host that hangs) is ended at once.
                stopped = cancel is not None and cancel.cancelled
                asked = self.ask(
                    session, ["session", "stop", "--discard"], timeout=1.0 if stopped else 10.0
                )
                if asked.ok:
                    with contextlib.suppress(Exception):
                        process.wait(timeout=1.0 if stopped else 5.0)
            if process is not None:
                self._end(process)
            shutil.rmtree(registry, ignore_errors=True)

    def _await(self, registry: Path, process: Any, cancel: CancelToken | None) -> Session:
        """The session ``process`` hosts, once it has written its record and answers."""
        deadline = time.monotonic() + START_SECONDS
        while time.monotonic() < deadline:
            if cancel is not None and cancel.cancelled:
                raise SessionError("cancelled", "Stopped before OpenShot had started.")
            for record in sorted(registry.glob("*.json")):
                try:
                    found = json.loads(record.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(found, dict) or not isinstance(found.get("session_id"), str):
                    continue
                session = Session(found["session_id"], registry, "headless")
                status = self.ask(session, ["session", "status"], timeout=5.0, cancel=cancel)
                if status.ok and isinstance(status.data, dict):
                    return _described(status.data, registry)
            if process.poll() is not None:
                raise SessionError(
                    "start_failed",
                    f"OpenShot ended while starting (exit status {process.returncode}). Its "
                    f"last output:\n{_log_tail(registry / 'host.log') or '(none)'}",
                )
            time.sleep(0.05)
        raise SessionError(
            "start_timeout",
            f"OpenShot did not start in {int(START_SECONDS)} s. Its last output:\n"
            f"{_log_tail(registry / 'host.log') or '(none)'}",
        )

    # -- the person's editor ---------------------------------------------------------------

    def windows(self, cancel: CancelToken | None = None) -> list[Session]:
        """The OpenShot windows the person has open, as their sessions.

        Read as "no window", an unknown answer would let a call save the file under a
        window that has it open, so it is asked once more and then refused. Unknown is a
        list that timed out or could not reach OpenShot, and a list that left out a
        window: `session list` gives each window a second and silently drops one that
        does not answer (its GUI thread held by a dialog or a long load), so a live
        window's record missing from the list is a window that did not answer. A list
        stopped by «Detener» is not "no window" either."""
        why = ""
        for _ in range(2):
            listed = self.ask(
                None, ["session", "list"], timeout=10.0, cancel=cancel, persons=True
            )
            if listed.code == "cancelled":
                raise SessionError(
                    "cancelled",
                    "It was stopped while asking OpenShot which windows the person has open.",
                )
            if listed.code in _UNANSWERED:
                why = listed.message or listed.code
                continue
            if not listed.ok or not isinstance(listed.data, list):
                return []
            found = [
                _described(entry, None) for entry in listed.data if isinstance(entry, dict)
            ]
            silent = _silent_windows(
                _person_sessions(program.client_env(self._environ)),
                {session.id for session in found},
            )
            if not silent:
                return [session for session in found if session.live and session.id]
            why = f"{len(silent)} open window(s) did not answer in time"
        raise SessionError(
            "window_unknown",
            f"OpenShot did not say which windows the person has open ({why}), so nothing "
            "was done: a change made without the window could be lost when that window "
            "saves. Call again in a moment; if it keeps failing, ask the person whether "
            "OpenShot is busy (a dialog or a render).",
        )

    def holding(self, project: Path, cancel: CancelToken | None = None) -> Session | None:
        """The person's window that has ``project`` open now, if there is one. Two windows
        on one project are refused: each would save over what the other saved."""
        try:
            wanted = project.resolve()
        except OSError:
            return None
        found: list[Session] = []
        for session in self.windows(cancel):
            if not session.project:
                continue
            try:
                if Path(session.project).resolve() == wanted:
                    found.append(session)
            except OSError:
                continue
        if len(found) > 1:
            raise SessionError(
                "two_windows",
                f"{len(found)} OpenShot windows have {project} open, and each would save "
                "over what the other saved. Ask the person to close all but one, then call "
                "again.",
            )
        return found[0] if found else None

    def launch(self, project: Path) -> tuple[bool, str, Any]:
        """Start the editor on ``project`` for the person and leave it running. Returns
        whether it is still up a moment later, its output when it is not, and its
        process (None when it could not be started)."""
        self._scratch.mkdir(parents=True, exist_ok=True)
        log = self._scratch / "editor.log"
        try:
            process = self._spawn(
                [*self.install.argv, str(project)],
                env=program.window_env(self._environ), log=log,
            )
        except OSError as exc:
            return False, str(exc), None
        try:
            status = process.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            # Still running: the editor is up.
            return True, "", process
        return status == 0, _log_tail(log), process


def _described(status: Mapping[str, Any], registry: Path | None) -> Session:
    revision = status.get("revision")
    return Session(
        id=str(status.get("session_id") or ""),
        registry=registry,
        mode=str(status.get("mode") or "headless"),
        project=str(status.get("project") or ""),
        revision=revision if isinstance(revision, int) else 0,
        dirty=status.get("dirty") is True,
    )


def _person_sessions(env: Mapping[str, str]) -> Path:
    """The folder the person's OpenShot keeps its session records in (OpenShot's
    `protocol.session_dir`)."""
    given = env.get("OPENSHOT_SESSION_DIR")
    if given:
        return Path(given)
    return Path(env.get("HOME") or Path.home()) / ".openshot_qt" / "sessions"


def _silent_windows(folder: Path, answered: set[str]) -> list[str]:
    """The windows whose record is in ``folder`` and whose process is the one that wrote
    it, still running, but that are not in ``answered``. A record left by a window that
    crashed names a process that has ended, or a pid given since to a newer process."""
    if os.name != "posix":
        # Whether a pid runs is asked with a signal, which on Windows would end it.
        return []
    try:
        records = sorted(folder.glob("*.json"))
    except OSError:
        return []
    silent: list[str] = []
    for path in records:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            written = path.stat().st_mtime
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("mode") != "gui":
            continue
        name, pid = record.get("session_id"), record.get("pid")
        if not isinstance(name, str) or not name or name in answered:
            continue
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            continue
        try:
            os.kill(pid, 0)
        except PermissionError:
            pass  # another user's process, but running
        except OSError:
            continue
        started = _started_at(pid)
        # A second of slack: the boot time it is counted from is in whole seconds.
        if started is None or started <= written + 1.0:
            silent.append(name)
    return silent


def _started_at(pid: int) -> float | None:
    """When ``pid`` started, as a wall-clock time, or None where that cannot be read."""
    named = program.identity(pid)
    if not named:
        return None
    try:
        boot = next(
            float(line.split()[1])
            for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines()
            if line.startswith("btime ")
        )
        return boot + int(named.split()[1]) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def _log_tail(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()[-_TAIL:]
    except OSError:
        return ""
