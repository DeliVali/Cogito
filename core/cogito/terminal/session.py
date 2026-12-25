"""A conversation in the terminal: what a message, a key and an event do. `screen` draws it,
`thread` turns events into lines, `commands` holds what `/` does, the core does the work.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

from cogito.config.paths import config_dir
from cogito.config.services import find_key

from . import link, words
from .commands import Commands
from .complete import Typed, attached
from .markdown import Line, Markdown, safe, wrap
from .screen import Menu, Row, Screen
from .thread import Question, Thread, replay, said

#: A turn this long ends with the terminal's bell: the person is likely elsewhere.
BELL_SECONDS = 30.0
#: What of a `!` command's output goes with the next message.
OWN_OUTPUT_CHARS = 20_000
HISTORY_KEPT = 1000


class Kept:
    """The messages typed before, for ↑. One JSON string a line; never one with a key."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> list[str]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return []
        texts = []
        for line in lines[-HISTORY_KEPT:]:
            with contextlib.suppress(ValueError):
                if isinstance(text := json.loads(line), str):
                    texts.append(text)
        if len(lines) > 2 * HISTORY_KEPT:
            with contextlib.suppress(OSError):
                self.path.write_text("".join(json.dumps(text) + "\n" for text in texts), "utf-8")
        return texts

    def add(self, text: str) -> None:
        if find_key(text) or text.startswith(("/connect ", "/login ", "/keys ")):
            return
        with contextlib.suppress(OSError):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(handle, "a", encoding="utf-8") as file:
                file.write(json.dumps(text) + "\n")


def _history(kept: Kept) -> Any:
    from prompt_toolkit.history import History

    class Before(History):
        def load_history_strings(self) -> Any:
            yield from reversed(kept.load())

        def store_string(self, string: str) -> None:
            kept.add(string)

    return Before()


class Session:
    """Everything one open terminal holds. Runs on the event loop; what waits on the core
    runs on threads (`ask`)."""

    def __init__(
        self,
        core: link.Core,
        root: Path,
        *,
        model: str = "",
        conversation: str | None = "new",
        pick: str | None = None,
        first: str = "",
        auto: bool = False,
        plan: bool = False,
        thinking: str = "",
    ) -> None:
        self.core, self.root = core, root
        self._model, self._conversation, self._pick = model, conversation, pick
        self._mode = "auto" if auto else "plan" if plan else ""
        self.mode = ""
        self.thinking = thinking
        self.id = ""
        self.conversation = ""
        self.title = ""
        self.model_label = ""
        self.ready = False
        self.failed = ""
        self.no_model = False
        self.redo = ""
        self.skills: tuple[tuple[str, str], ...] = ()
        #: Points to go back to, oldest first: message id and its words.
        self.points: list[tuple[str, str]] = []
        self._naming: deque[str] = deque()
        self._waiting: list[str] = [first] if first else []
        self._own_output = ""
        self._own_command: subprocess.Popen[str] | None = None
        self._question: Menu | None = None
        self._ticking = False
        self.sent = 0
        self.asides: dict[str, str] = {}
        self.thread = Thread()
        self.thread._plan_mode = lambda: self.mode == "plan"
        self.screen = Screen(
            completer=Typed(self),
            history=_history(Kept(config_dir() / "terminal_history")),
            submit=self.submit,
            interrupt=self.interrupt,
            cycle_mode=self.cycle_mode,
            details=self.details,
            rewind=lambda: self.commands.run("rewind", ""),
            live=self.live,
            status=self.status,
            working=self.working,
            typed=self.warm,
        )
        self.commands = Commands(self)

    # -- the core -----------------------------------------------------------------------------

    async def ask(self, method: str, path: str, body: Any = None, **more: Any) -> dict[str, Any]:
        return await asyncio.to_thread(self.core.call, method, path, body, **more)

    async def mine(self, method: str, path: str, body: Any = None, **more: Any) -> dict[str, Any]:
        """A request about this session."""
        return await self.ask(method, f"/sessions/{quote(self.id)}{path}", body, **more)

    async def run(self) -> int:
        self.loop = asyncio.get_running_loop()
        self.thread.width = self.screen.width - 1
        self.screen.print(self._welcome())
        self.screen.spawn(self._start())
        try:
            return await self.screen.app.run_async()
        finally:
            self.screen.title("")
            if self._own_command is not None:
                self._own_command.kill()
            self.screen.flush()

    def _welcome(self) -> list[Line]:
        home, here = str(Path.home()), str(self.root)
        shown = f"~{here[len(home) :]}" if here.startswith(home) else here
        return [[("heading", "Cogito"), ("quiet", f"  {shown}")]]

    async def _start(self) -> None:
        try:
            await asyncio.to_thread(self.core.start, self._model)
        except (link.CoreFailed, OSError) as exc:
            self.failed = "Cogito no pudo iniciar"
            tail = safe(getattr(exc, "tail", "") or str(exc)).split("\n")
            self.screen.print(
                [[("bad", f"✕ {self.failed}")], *[[("quiet", f"  {line}")] for line in tail[-12:]]]
            )
            return
        threading.Thread(target=link.start_store, daemon=True).start()
        if self._pick is not None:
            found = await self.commands.find_session(self._pick)
            if found:
                self._conversation = found
            else:
                self._conversation = "new"
        welcome = await self.ask("GET", "/settings/welcome")
        model = welcome.get("model") if isinstance(welcome.get("model"), Mapping) else None
        if name := welcome.get("name"):
            self.screen.print([[("", f"Hola, {safe(str(name))}.")]])
        if model:
            self.model_label = safe(str(model.get("label") or model.get("id") or ""))
            await self.open(self._conversation)
        if not welcome.get("working") and not welcome.get("error"):
            self.no_model = not model
            unserved = welcome.get("unserved")
            log = unserved.get("log") if isinstance(unserved, Mapping) else None
            self.screen.print(
                [
                    [("warn", "No hay un modelo listo para usar.")],
                    *[[("quiet", f"  {safe(str(line))}")] for line in (log or [])[-4:]],
                ]
            )
            await self.commands.run("connect", "")
        await self._send_waiting()

    async def first_model(self, model: Mapping[str, Any]) -> None:
        """There was no model and now there is: the project opens on it."""
        self.model_label = safe(str(model.get("label") or model.get("id") or ""))
        self.no_model = False
        if await self.open(self._conversation):
            self.screen.print([[("quiet", f"Modelo: {self.model_label}")]])
        await self._send_waiting()

    async def _send_waiting(self) -> None:
        if self.ready:
            waiting, self._waiting = self._waiting, []
            for text in waiting:
                await self.submit(text)
        self.screen.redraw()

    async def open(self, conversation: str | None) -> bool:
        """Open the project on a conversation: ``new``, one's id, or None for the latest."""
        body: dict[str, Any] = {"project_root": str(self.root)}
        if conversation is not None:
            body["conversation"] = conversation
        opened = await self.ask("POST", "/sessions", body)
        if not opened.get("id"):
            why = {
                "busy_elsewhere": words.HELD,
                "no_conversation": "La sesión ya no existe.",
                "not_writable": "No se puede escribir en esta carpeta.",
            }.get(str(opened.get("code")), safe(str(opened.get("error") or "")))
            self.screen.print([[("bad", "✕ "), ("", why or "No se pudo abrir el proyecto")]])
            if conversation not in ("new",) and opened.get("code") in (
                "busy_elsewhere",
                "no_conversation",
            ):
                return await self.open("new") if not self.id else False
            if not self.id:
                self.failed = "El proyecto no se pudo abrir"
            return False
        before, self.id = self.id, str(opened["id"])
        self.conversation = str(opened.get("conversation") or "")
        self.title = safe(str(opened.get("title") or ""))
        self.ready, self.redo = True, ""
        self.points.clear()
        self.thread = Thread(width=self.screen.width - 1)
        self.thread._plan_mode = lambda: self.mode == "plan"
        self._listen(self.id)
        if before:
            await self.ask("DELETE", f"/sessions/{quote(before)}")
        self.screen.title(f"Cogito · {self.title or self.root.name}")
        if conversation != "new" and not await self._read_back() and conversation is None:
            # The latest is held by another window: the core answered with a new one.
            if any(one.get("id") != self.conversation for one in await self.commands.sessions()):
                self.screen.print([[("quiet", words.ELSEWHERE)]])
        listed = await self.mine("GET", "/skills")
        self.skills = tuple(
            (str(one.get("name")), safe(str(one.get("description") or "")).split("\n", 1)[0])
            for one in listed.get("skills") or []
            if isinstance(one, Mapping)
        )
        if wanted := self._mode or self.mode:
            self._mode = self.mode = ""
            await self.set_mode(wanted)
        self.screen.redraw()
        return True

    async def _read_back(self) -> bool:
        """A continued conversation's last page, as it was drawn."""
        page = await self.mine("GET", "/history?limit=60")
        items = [item for item in page.get("items") or [] if isinstance(item, Mapping)]
        for item in items:
            if item.get("type") in ("user", "steer") and item.get("point_id"):
                self.points.append((str(item["point_id"]), str(item.get("text") or "")))
        if items:
            more = (
                [[("quiet", "── Mensajes anteriores en /export ──")]] if page.get("before") else []
            )
            self.screen.print([*more, *replay(items, self.screen.width - 1)])
        status = page.get("context_status")
        if isinstance(status, Mapping):
            self.thread.handle({"type": "context_status", **status})
        return bool(items)

    def _listen(self, session: str) -> None:
        def each(event: Mapping[str, Any]) -> None:
            with contextlib.suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self._event, session, event)

        def ended() -> None:
            with contextlib.suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self._lost, session)

        threading.Thread(target=self.core.events, args=(session, each, ended), daemon=True).start()

    def _lost(self, session: str) -> None:
        if session == self.id and not self.core.alive():
            self.failed, self.ready = "Cogito se cerró", False
            self.thread.running = False
            tail = safe(self.core.tail()).split("\n")[-8:]
            self.screen.print(
                [
                    [("bad", f"✕ {self.failed}. Abrir de nuevo con: cogito -c")],
                    *[[("quiet", f"  {line}")] for line in tail],
                ]
            )

    # -- events -------------------------------------------------------------------------------

    def _event(self, session: str, event: Mapping[str, Any]) -> None:
        if session != self.id:
            return
        kind = event.get("type")
        if kind == "point_recorded":
            text = self._naming.popleft() if self._naming else ""
            self.points.append((str(event.get("id")), text))
        elif kind == "aside_delta":
            self.asides[str(event.get("id"))] = self.asides.get(str(event.get("id")), "") + str(
                event.get("text") or ""
            )
        elif kind == "model_changed":
            model = event.get("model") or {}
            self.model_label = safe(str(model.get("label") or model.get("id") or ""))
        elif kind == "thread_reset":
            self.points.clear()
        elif kind == "rewound":
            self.commands.rewound(event)
        elif kind == "steer_queued":
            pass
        was_running = self.thread.running
        started = self.thread.since
        self.thread.width = self.screen.width - 1
        self.screen.print(self.thread.handle(event))
        while self.thread.returned:
            self._give_back(self.thread.returned.pop(0))
        if self.thread.questions and self._question is None:
            self.screen.spawn(self._answer())
        elif self._question is not None and not any(
            question.id == self._question_id for question in self.thread.questions
        ):
            self.screen.close(self._question)
        if was_running and not self.thread.running:
            self._turn_over(time.monotonic() - started)
        if self.thread.running:
            self.tick()
        self.screen.redraw()

    def _turn_over(self, took: float) -> None:
        if took >= BELL_SECONDS:
            self.screen.bell()
        if self.thread.plan_ready:
            self.screen.spawn(self._offer(words.PLAN_GO, "¿Hacer el plan?", "Hacer el plan"))
        elif self.thread.can_fix:
            self.screen.spawn(
                self._offer(words.FIX, "¿Corregir lo que encontró el Verificador?", "Corregir")
            )
        if not self.title:
            self.screen.spawn(self._name())

    async def _name(self) -> None:
        opened = await self.ask(
            "GET", f"/projects/conversations?project_root={quote(str(self.root))}"
        )
        for one in opened.get("conversations") or []:
            if one.get("open") == self.id and one.get("title"):
                self.conversation, self.title = str(one.get("id")), safe(str(one["title"]))
                self.screen.title(f"Cogito · {self.title}")

    async def _offer(self, message: str, title: str, go: str) -> None:
        """What usually follows, one key away. Esc leaves the message field as it was."""
        menu = Menu(title, [Row(True, go), Row(False, "Seguir conversando")], guarded=True)
        if await self.screen.choose(menu):
            if self.mode == "plan":
                await self.set_mode("")
            await self.send(message)

    async def _answer(self) -> None:
        """Ask the oldest question that waits, until none does."""
        while self.thread.questions:
            question = self.thread.questions[0]
            if not self.thread.running or time.monotonic() - self.thread.since > 5:
                self.screen.bell()
            rows = [Row(value, text) for value, text in question.choices]
            if question.kind == "budget":
                rows.insert(1, Row("raise", "Cambiar el presupuesto"))
            self._question = menu = Menu(question.title, rows, question.lines[:12], guarded=True)
            self._question_id = question.id
            choice = await self.screen.choose(menu)
            self._question = None
            if question not in self.thread.questions:
                continue  # answered elsewhere, or the turn was stopped
            if choice is None:
                # Esc is a no, and the work stops there, as in the app.
                self.thread.questions.remove(question)
                await self._reply_to(question, "deny" if question.kind != "budget" else "stop")
                await self.interrupt()
                return
            self.thread.questions.remove(question)
            self.thread.questions.append(question)
            await self._reply_to(question, choice)
            with contextlib.suppress(asyncio.TimeoutError):
                async with asyncio.timeout(5):
                    while question in self.thread.questions:
                        await asyncio.sleep(0.03)
            if question in self.thread.questions:
                self.thread.questions.remove(question)

    async def _reply_to(self, question: Question, choice: str) -> None:
        if question.kind == "approval":
            await self.mine(
                "POST", f"/approvals/{quote(question.id)}", {"allowed": choice != "deny"}
            )
        elif question.kind == "permission":
            await self.mine("POST", f"/permissions/{quote(question.id)}", {"decision": choice})
        else:
            if choice == "raise" and not await self.commands.budget():
                choice = "stop"
            await self.mine("POST", f"/budget/{quote(question.id)}", {"decision": choice})

    # -- the person ---------------------------------------------------------------------------

    def working(self) -> bool:
        return self.thread.running or self._own_command is not None

    def warm(self) -> None:
        """The first letter: what only a turn needs is loaded while the rest is typed."""
        if self.ready and not self.thread.running:
            self.screen.spawn(self.mine("POST", "/warm", {}))

    async def submit(self, text: str) -> None:
        stripped = text.strip()
        if not stripped:
            if self.ready and not self.thread.running and self.thread.ended == "provider_failure":
                self.thread.start()
                await self.mine("POST", "/resume", {})
            return
        parsed = words.parse(stripped, tuple(name for name, _ in self.skills))
        if parsed and parsed[:2] == ("command", "exit"):
            self.screen.app.exit(result=0)
            return
        early = ("help", "connect") if self.no_model else ("help",)
        if parsed and parsed[0] == "command" and parsed[1] in early:
            await self.commands.run(parsed[1], parsed[2])
            return
        if self.no_model:
            self.screen.note(words.NO_MODEL, 6)
            self._give_back(text)
            return
        if not self.ready:
            if self.failed:
                self.screen.note(self.failed)
                self._give_back(text)
            else:
                self._waiting.append(text)
            return
        if parsed and parsed[0] == "unknown":
            self.screen.note(f"El comando /{parsed[1]} no existe")
            self._give_back(text)
        elif parsed and parsed[0] == "command":
            command = words.BY_NAME[parsed[1]]
            if command.needs and not parsed[2]:
                self.screen.note(f"/{command.name} necesita: {command.argument}")
                self._give_back(f"/{command.name} ")
                return
            try:
                await self.commands.run(parsed[1], parsed[2])
            except Exception as exc:  # noqa: BLE001 - one command's fault never ends the session
                self.screen.print([[("bad", f"✕ {safe(str(exc)) or type(exc).__name__}")]])
        elif stripped.startswith("!") and len(stripped) > 1:
            await self.own_command(stripped[1:].strip())
        elif key := find_key(stripped):
            await self.commands.key_in_message(text, key)
        elif parsed and parsed[0] == "skill":
            await self.send(parsed[2] or f"/{parsed[1]}", skills=[parsed[1]])
        else:
            await self.send(stripped)

    def _give_back(self, text: str) -> None:
        """Words that were not sent return to the field, over nothing the person typed since."""
        buffer = self.screen.composer
        buffer.text = f"{text}\n{buffer.text}" if buffer.text.strip() else text
        buffer.cursor_position = len(buffer.text)

    async def send(self, text: str, *, skills: list[str] | None = None) -> bool:
        """A message to the model; into the turn that runs, when one does."""
        whole = f"{self._own_output}\n\n{text}" if self._own_output else text
        if self.thread.running:
            answer = await self.mine("POST", "/steer", {"text": whole})
            if answer.get("id"):
                self._own_output = ""
                self._naming.append(text)
                self.thread.steers[str(answer["id"])] = text
                self.screen.redraw()
                return True
            if answer.get("error") != "no turn running":
                self.screen.note(words.BUSY)
                self._give_back(text)
                return False
            self.thread.running = False
        body: dict[str, Any] = {"text": whole}
        files, refused = await self._attach(text)
        if refused:
            self.screen.note(refused, 6)
            self._give_back(text)
            return False
        if files:
            body["attachments"] = files
        if skills:
            body["skills"] = skills
        if self.thinking:
            body["thinking"] = self.thinking
        self._naming.append(text)
        self.thread.start()
        self.screen.print([[], *said(text, self.screen.width - 1)])
        self.tick()
        answer = await self.mine("POST", "/turns", body)
        if answer.get("error"):
            self.thread.running = False
            if self._naming:
                self._naming.pop()
            busy = answer.get("status") == 409
            self.screen.note(words.BUSY if busy else safe(str(answer["error"])), 6)
            self._give_back(text)
            return False
        self._own_output = ""
        self.sent += 1
        return True

    async def _attach(self, text: str) -> tuple[list[dict[str, str]], str]:
        files = []
        for path in await asyncio.to_thread(attached, text, self.root):
            answer = await self.mine("POST", "/attachments", {"path": str(path)})
            if answer.get("error") or answer.get("reason"):
                return [], f"No se pudo adjuntar {path.name}"
            facts = answer.get("attachment") or {}
            if (
                facts.get("kind") == "image"
                and facts.get("seen") is False
                and not facts.get("seen_by")
            ):
                return (
                    [],
                    f"{self.model_label or 'El modelo'} no ve imágenes. "
                    "/model o /roles permite elegir otro.",
                )
            files.append({"path": str(path)})
        return files, ""

    async def interrupt(self) -> None:
        if self._own_command is not None:
            self._own_command.kill()
        elif self.thread.running:
            await self.mine("POST", "/interrupt", {})

    async def own_command(self, command: str) -> None:
        """`!command`: the person's own, run here as they typed it, with no question asked.
        The model reads what it printed with the next message."""
        if self._own_command is not None:
            self.screen.note("Ya hay un comando en ejecución")
            return
        self.screen.print([[], [("mine", f"! {safe(command)}")]])
        shell: dict[str, Any] = {"shell": True}
        if os.name == "posix":
            shell |= {"executable": os.environ.get("SHELL") or "/bin/sh", "start_new_session": True}
        try:
            process = subprocess.Popen(
                command,
                cwd=self.root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                **shell,
            )
        except OSError as exc:
            self.screen.print([[("bad", f"✕ {exc.strerror or exc}")]])
            return
        self._own_command = process
        kept: list[str] = []

        def read() -> int:
            for line in process.stdout or ():
                kept.append(line)
                shown = safe(line.rstrip("\n"))
                self.loop.call_soon_threadsafe(self.screen.print, [[("", f"  {shown}")]])
            return process.wait()

        self._own_started = time.monotonic()
        self.tick()
        try:
            code = await asyncio.to_thread(read)
        finally:
            self._own_command = None
        if code:
            self.screen.print([[("quiet", f"  salió con {code}")]])
        output = "".join(kept)
        if len(output) > OWN_OUTPUT_CHARS:
            half = OWN_OUTPUT_CHARS // 2
            left_out = f"[... {len(output) - 2 * half} characters left out ...]"
            output = f"{output[:half]}\n{left_out}\n{output[-half:]}"
        self._own_output = "\n\n".join(
            filter(
                None,
                (
                    self._own_output,
                    f"[The person ran this in their own shell]\n$ {command}\n{output.rstrip()}\n"
                    f"(exit code {code})",
                ),
            )
        )[-2 * OWN_OUTPUT_CHARS :]

    # -- modes --------------------------------------------------------------------------------

    async def cycle_mode(self) -> None:
        order = ["", "auto", "plan"]
        await self.set_mode(order[(order.index(self.mode) + 1) % 3])

    async def set_mode(self, mode: str) -> None:
        if not self.ready:
            self._mode = self.mode = mode
            self.screen.redraw()
            return
        for name in ("auto", "plan"):
            if (name == mode) != (name == self.mode):
                answer = await self.mine("POST", f"/{name}", {"on": name == mode})
                if answer.get("error"):
                    self.screen.note("No se pudo cambiar el modo")
                    return
        self.mode = mode
        self.screen.redraw()

    # -- the last lines -----------------------------------------------------------------------

    def tick(self) -> None:
        """Move the seconds while something runs. Nothing is drawn while nothing does."""
        if not self._ticking and self.working():
            self._ticking = True
            self.loop.call_later(1.0, self._tock)

    def _tock(self) -> None:
        self._ticking = False
        self.screen.redraw()
        self.tick()

    def live(self, width: int) -> list[Line]:
        lines: list[Line] = []
        thread = self.thread
        if pending := thread.live_text():
            lines += wrap(pending, width)[-4:]
        for text in thread.steers.values():
            lines.append([("quiet", f"En cola: {safe(text).splitlines()[0]}"[:width])])
        for name, percent in thread.installing.values():
            lines.append([("quiet", f"Instalando {name}… {percent} %"[:width])])
        if self._own_command is not None:
            took = words.elapsed(time.monotonic() - self._own_started)
            lines.append([("quiet", f"Ejecutando · {took} · Esc detener")])
        elif thread.running:
            who = words.ROLES.get(thread.role, "")
            model = f" · {thread.model}" if thread.model else ""
            head = f"● {who}{model} · " if who else "● "
            doing = thread.activity()
            tail = "" if thread.questions else " · Esc detener"
            room = width - len(head) - len(tail)
            lines.append(
                [
                    ("role", head),
                    ("", doing if len(doing) <= room else f"{doing[: max(4, room - 1)]}…"),
                    ("quiet", tail),
                ]
            )
        elif self._waiting:
            lines.append(
                [
                    ("quiet", f"En cola: {safe(text).splitlines()[0]}"[:width])
                    for text in self._waiting[:1]
                ]
            )
        if lines and len(lines[0]) and thread.running:
            lines.insert(0, [])
        return lines

    def status(self) -> Line:
        if self.failed:
            return [("bad", self.failed)]
        if self.no_model:
            return [("warn", words.NO_MODEL)]
        if not self.ready:
            return [("quiet", "Iniciando…")]
        parts: Line = [("quiet", self.model_label or "Sin modelo")]
        if self.thread.percent is not None:
            full = self.thread.percent
            parts.append(("warn" if full >= 80 else "quiet", f" · contexto {full:.0f} %"))
        if self.mode:
            parts.append(("mode", f" · {'automático' if self.mode == 'auto' else 'plan'}"))
        if self.thinking and self.thinking != "normal":
            parts.append(("quiet", f" · pensar: {words.THINKING[self.thinking].lower()}"))
        parts.append(("quiet", " · / comandos · @ archivos"))
        return parts

    async def details(self) -> None:
        """Ctrl+O: the last diff or output whole."""
        if not self.thread.details:
            self.screen.note("Todavía no hay un resultado para abrir")
            return
        detail = self.thread.details[-1]
        text = detail.text
        if detail.ref:
            whole = await self.mine("GET", f"/artifacts/{detail.ref}")
            text = safe(str(whole.get("text") or "")) or text
        width = self.screen.width - 1
        styles = {"+": "added", "-": "removed", "@": "quiet"}
        diff = "\n@@" in f"\n{text}"
        lines = [
            part
            for line in text.split("\n")
            for part in wrap([(styles.get(line[:1], "") if diff else "", line)], width)
        ]
        await self.screen.page(detail.title, lines)

    def markdown(self, text: str) -> list[Line]:
        writer = Markdown(self.screen.width - 1)
        return [*writer.feed(text), *writer.close()]


def interactive(core: link.Core, root: Path, **options: Any) -> int:
    """Open the conversation; answers the exit code."""
    session = Session(core, root, **options)
    try:
        code = asyncio.run(session.run())
    finally:
        core.stop()
    if session.sent and session.title:
        sys.stdout.write("Para continuar esta sesión: cogito -c\n")
    return code or 0
