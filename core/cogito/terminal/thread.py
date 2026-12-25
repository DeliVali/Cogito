"""The conversation as lines: the core's events (`server/app.py`) in, what to print and what
is going on out. Pure: it draws nothing and asks nothing, so a test feeds it events.

A line printed is the terminal's own from then on, with its scroll, search and copy, and this
process keeps nothing of it: that is why the memory does not grow with the conversation.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from . import words
from .markdown import Line, Markdown, safe, wrap

#: Lines of a diff and of a command's output shown under its row; Ctrl+O opens the rest.
DIFF_LINES = 14
OUTPUT_LINES = 4
OUTSIDE = "<outside project>"


@dataclass(slots=True)
class Question:
    """Something that waits for the person: ``approval``, ``permission`` or ``budget``."""

    kind: str
    id: str
    title: str
    lines: list[str]
    #: What each choice sends and its text.
    choices: list[tuple[str, str]]
    #: What the line left behind names.
    what: str


@dataclass(slots=True)
class Running:
    name: str
    target: str
    since: float
    #: What a subagent does now.
    now: str = ""


@dataclass(slots=True)
class Detail:
    title: str
    text: str
    ref: str = ""


def shown_path(path: str) -> str:
    return safe(path.replace(OUTSIDE, "fuera del proyecto"))


def target_of(target: Mapping[str, Any] | None) -> str:
    """What a call was about, on one line."""
    target = target or {}
    for key in ("url", "command", "pattern", "query"):
        if isinstance(target.get(key), str) and target[key]:
            whole = safe(target[key]).strip()
            first = whole.split("\n", 1)[0]
            return f"{first} …" if "\n" in whole else first
    paths = target.get("paths") or []
    if len(paths) == 1:
        return shown_path(str(paths[0]))
    return words.count(len(paths), "archivo", "archivos") if paths else ""


def tool_name(name: str) -> str:
    """An MCP server's tool is ``server__tool``."""
    server, split, tool = name.partition("__")
    return f"{server} · {tool}" if split and server else name


def said_by(name: str, form: int, target: str) -> str:
    verbs = words.VERBS.get(name)
    if verbs is None:
        return f"{words.OTHER_VERB[form]} {tool_name(name)}" + (f" · {target}" if target else "")
    return f"{verbs[form]} {target}".rstrip(" :")


def ask_approval(event: Mapping[str, Any]) -> Question:
    """The guard's question, from the facts it sends (`cli._window_approver`)."""
    action = str(event.get("action") or "")
    command = safe(str(event.get("command") or "")).strip()
    lines = command.split("\n") if command else []
    if action in words.INSTALLS:
        packages = ", ".join(safe(str(name)) for name in event.get("packages") or [])
        source = " · ".join(
            filter(
                None,
                (
                    safe(str(event.get("manager") or "")),
                    "AUR" if event.get("source") == "AUR" else "",
                ),
            )
        )
        lines = [line for line in (" · ".join(filter(None, (packages, source))), *lines) if line]
        return Question(
            "approval", str(event["id"]), words.INSTALLS[action], lines, _yes(), packages or command
        )
    if action == "external_tool":
        what = f"{event.get('server') or ''} · {event.get('tool_title') or event.get('tool') or ''}"
        return Question(
            "approval", str(event["id"]), f"¿Usar {safe(what)}?", lines, _yes(), safe(what)
        )
    note = words.RECOVERY.get(
        str(event.get("recovery") or ""),
        words.RECOVERY["trash" if event.get("recoverable") else "none"],
    )
    items = [item for item in event.get("items") or [] if isinstance(item, Mapping)]
    for item in items:
        entries = item.get("entries")
        held = ""
        if item.get("kind") == "dir" and isinstance(entries, int):
            held = f" · carpeta, {entries:,}{' o más' if item.get('capped') else ''} archivos"
        lines.append(f"{_item_verb(item)} {shown_path(str(item.get('path')))}{held}")
    if not items:
        lines.extend(shown_path(str(path)) for path in event.get("targets") or [])
    lines.extend(
        f"Todo lo que coincida en {shown_path(str(where))}" for where in event.get("within") or []
    )
    unresolved = [safe(str(word)) for word in event.get("unresolved") or []]
    if unresolved:
        lines.append(f"No se pudo resolver: {', '.join(unresolved)}")
    listed = [shown_path(str(name)) for name in event.get("listed") or []]
    lines.extend(f"Borrar {name}" for name in listed)
    if event.get("listed_more"):
        lines.append(f"… y {event['listed_more']} más")
    where = " fuera del proyecto" if event.get("outside") else ""
    verb = {"move": "Mover archivos", "overwrite": "Sobrescribir archivos"}.get(
        action, "Borrar archivos"
    )
    if action == "command":
        verb = "Ejecutar un comando que descarta archivos"
    return Question(
        "approval",
        str(event["id"]),
        f"¿{verb}{where}? ({note})",
        lines,
        _yes(),
        command.split("\n", 1)[0] or safe(str(event.get("summary") or "")),
    )


def _item_verb(item: Mapping[str, Any]) -> str:
    return {"move": "Mover", "overwrite": "Sobrescribir"}.get(str(item.get("action")), "Borrar")


def _yes() -> list[tuple[str, str]]:
    return [("allow", words.ALLOW), ("deny", words.DENY)]


@dataclass
class Thread:
    """One session's conversation. `handle` takes an event and answers the lines to print."""

    width: int = 80
    clock: Callable[[], float] = time.monotonic
    running: bool = False
    since: float = 0.0
    role: str = ""
    model: str = ""
    phase: str = ""
    percent: float | None = None
    questions: list[Question] = field(default_factory=list)
    calls: dict[str, Running] = field(default_factory=dict)
    details: list[Detail] = field(default_factory=list)
    #: Messages sent into the running turn and not read yet: id to text.
    steers: dict[str, str] = field(default_factory=dict)
    #: Text that comes back to the message field: a steer nobody read, a rewound message.
    returned: list[str] = field(default_factory=list)
    #: The last turn's end: ``stop_reason``, or ``error``.
    ended: str = ""
    final_text: str = ""
    failure: Mapping[str, Any] | None = None
    #: What a component being installed has so far, by name.
    installing: dict[str, tuple[str, int]] = field(default_factory=dict)
    plan_ready: bool = False
    can_fix: bool = False
    _writer: Markdown | None = None
    _sample: Any = None
    _wrote: bool = False
    _reads: list[tuple[str, str]] = field(default_factory=list)
    _plan_mode: Callable[[], bool] = lambda: False
    _making: dict[str, float] = field(default_factory=dict)

    # -- what is going on, for the live lines ---------------------------------------------------

    def start(self) -> None:
        """A turn begins: a message was sent, or the core started one."""
        self.running, self.since = True, self.clock()
        self.ended = self.final_text = self.role = self.model = ""
        self.failure = None
        self.plan_ready = self.can_fix = False
        self.phase = "sampling"

    def live_text(self) -> Line:
        """The line of the reply being written."""
        return [("", self._writer.pending)] if self._writer and self._writer.pending else []

    def activity(self) -> str:
        if self.questions:
            return "Requiere respuesta"
        now = self.clock()
        if self.calls:
            call = list(self.calls.values())[-1]
            more = f" y {len(self.calls) - 1} más" if len(self.calls) > 1 else ""
            doing = call.now or said_by(call.name, 0, call.target)
            return f"{doing}{more} · {words.elapsed(now - call.since)}"
        if self._making:
            return f"Generando · {words.elapsed(now - min(self._making.values()))}"
        doing = {"compacting": "Compactando el contexto", "compact": "Compactando el contexto"}.get(
            self.phase
        )
        if doing is None:
            doing = "Respondiendo" if self._writer is not None else "Pensando"
        return f"{doing} · {words.elapsed(now - self.since)}"

    # -- events -------------------------------------------------------------------------------

    def handle(self, event: Mapping[str, Any]) -> list[Line]:
        method = getattr(self, f"_on_{event.get('type')}", None)
        return list(method(event) or ()) if method is not None else []

    def _on_phase(self, event: Mapping[str, Any]) -> None:
        self.phase = str(event.get("phase") or "")

    def _on_context_status(self, event: Mapping[str, Any]) -> None:
        value = event.get("percent")
        self.percent = float(value) if isinstance(value, int | float) else None

    # the model's words

    def _on_text_delta(self, event: Mapping[str, Any]) -> list[Line]:
        if event.get("kind") == "thinking" or not event.get("text"):
            return []
        lines: list[Line] = []
        if self._writer is None or self._sample != event.get("sample"):
            if self._writer is not None:
                lines += self._drop()
            lines += self._settle_reads()
            self._writer, self._sample, self._wrote = (
                Markdown(self.width),
                event.get("sample"),
                False,
            )
            lines.append([])
        finished = self._writer.feed(str(event["text"]))
        self._wrote = self._wrote or bool(finished)
        return lines + self._spaced(finished)

    def _on_assistant_text(self, event: Mapping[str, Any]) -> list[Line]:
        if self._writer is not None and self._sample == event.get("sample"):
            lines = self._writer.close()
            self._writer = None
            return self._spaced(lines)
        # A core that streamed nothing: the reply whole.
        text = str(event.get("text") or "").strip()
        if not text:
            return []
        writer = Markdown(self.width)
        return [*self._drop(), *self._settle_reads(), [], *writer.feed(text), *writer.close()]

    def _spaced(self, lines: list[Line]) -> list[Line]:
        """One empty line at most between two blocks."""
        kept: list[Line] = []
        for line in lines:
            if line or not kept or kept[-1]:
                kept.append(line)
        return kept

    def _drop(self) -> list[Line]:
        """A reply that never joined the conversation: a failed attempt."""
        writer, self._writer = self._writer, None
        if writer is None or not (self._wrote or writer.pending):
            return []
        return [*writer.close(), [("quiet", "↺ Respuesta interrumpida, se pidió de nuevo")]]

    # tools

    def _on_tool_start(self, event: Mapping[str, Any]) -> None:
        name, parent = str(event.get("name") or ""), event.get("parent_call_id")
        target = target_of(event.get("target"))
        if parent:
            if (call := self.calls.get(str(parent))) is not None:
                call.now = said_by(name, 0, target)
            return
        if name not in ("close_plan", "generate"):
            self.calls[str(event.get("call_id"))] = Running(name, target, self.clock())

    def _on_tool_end(self, event: Mapping[str, Any]) -> list[Line]:
        name = str(event.get("name") or "")
        if event.get("parent_call_id"):
            return []
        self.calls.pop(str(event.get("call_id")), None)
        status = event.get("status") or ("done" if event.get("ok") else "failed")
        if name == "close_plan" or status == "skipped":
            return []
        if name == "generate" and status in ("done", "cancelled"):
            return []
        target = target_of(event.get("target"))
        note = self._note(event)
        if name == "read" and status == "done":
            self._reads.append((target, note))
            return []
        lines = self._settle_reads()
        ran = (
            name in ("shell", "tests", "build")
            and not event.get("denied")
            and status != "cancelled"
        )
        if status == "cancelled":
            head: Line = [("quiet", f"■ Interrumpido · {target or tool_name(name)}")]
        else:
            ok = status == "done"
            head = [
                ("good" if ok else "bad", "✓ " if ok else "✕ "),
                ("", said_by(name, 1 if ok or ran else 2, target)),
            ]
            if note:
                head.append(("quiet", f" · {note}"))
        lines += wrap(head, self.width, rest=[("", "  ")])
        detail = event.get("detail") if isinstance(event.get("detail"), Mapping) else None
        if detail:
            lines += self._detail(name, target, detail, shown=status != "cancelled")
        return lines

    def _settle_reads(self) -> list[Line]:
        """Reads in a row are one line."""
        reads, self._reads = self._reads, []
        if not reads:
            return []
        if len(reads) == 1:
            target, note = reads[0]
            line: Line = [
                ("good", "✓ "),
                ("", f"Leyó {target}"),
                ("quiet", f" · {note}" if note else ""),
            ]
        else:
            line = [
                ("good", "✓ "),
                ("", f"Leyó {len(reads)} archivos"),
                ("quiet", f" · {', '.join(target for target, _ in reads)}"),
            ]
        return wrap(line, self.width, rest=[("", "  ")])

    def _note(self, event: Mapping[str, Any]) -> str:
        name = event.get("name")
        if event.get("denied"):
            return "no permitido"
        facts = []
        if isinstance(event.get("added"), int) or isinstance(event.get("removed"), int):
            facts.append(f"+{event.get('added') or 0} −{event.get('removed') or 0}")
        findings, found = event.get("findings"), event.get("matches")
        if name == "tests":
            if event.get("error") == "timeout":
                facts.append("no terminaron a tiempo")
            elif findings:
                facts.append(f"{findings} con falla")
                if event.get("files"):
                    facts.append(f"{event['files']} desde antes")
            elif event.get("ok"):
                facts.append(f"{found} pasan" if found else "todas pasan")
        elif name == "build" and findings:
            facts.append(words.count(findings, "error", "errores"))
        elif isinstance(found, int):
            facts.append(
                words.count(found, "resultado", "resultados") if found else "sin resultados"
            )
        elif name == "read" and isinstance(event.get("lines"), int):
            facts.append(words.count(event["lines"], "línea", "líneas"))
        if isinstance(event.get("exit_code"), int) and event["exit_code"]:
            facts.append(f"salió con {event['exit_code']}")
        if isinstance(event.get("background"), str):
            facts.append(
                "sigue en segundo plano"
                + (f", puerto {event['background']}" if event["background"] else "")
            )
        if name in ("shell", "tests", "build", "delegate") and isinstance(
            event.get("duration_ms"), int | float
        ):
            seconds = event["duration_ms"] / 1000
            if seconds >= 1:
                facts.append(words.elapsed(seconds))
        if not facts and not event.get("ok") and event.get("error"):
            facts.append(safe(str(event["error"])).split("\n", 1)[0][:160])
        return " · ".join(facts)

    def _detail(
        self, name: str, target: str, detail: Mapping[str, Any], *, shown: bool
    ) -> list[Line]:
        text = safe(str(detail.get("text") or "")).rstrip()
        if detail.get("kind") not in ("diff", "output"):
            return [[("quiet", f"  {text}")]] if detail.get("kind") == "page" and text else []
        self.details.append(Detail(said_by(name, 1, target), text, str(detail.get("ref") or "")))
        del self.details[:-20]
        if not shown:
            return []
        lines = [line for line in text.split("\n") if not line.startswith(("--- ", "+++ "))]
        diff = detail["kind"] == "diff"
        limit = DIFF_LINES if diff else OUTPUT_LINES
        if not diff and name not in ("shell", "build", "tests"):
            return []
        kept = lines[:limit]
        rest = max(int(detail.get("lines") or 0), len(lines)) - len(kept)
        drawn: list[Line] = []
        for line in kept:
            style = (
                {"+": "added", "-": "removed", "@": "quiet"}.get(line[:1], "quiet")
                if diff
                else "quiet"
            )
            drawn.append([("", "  "), (style, self._cut(line, 2))])
        if rest > 0:
            drawn.append(
                [("quiet", f"  … {words.count(rest, 'línea', 'líneas')} más · Ctrl+O abre todo")]
            )
        return drawn

    def _cut(self, line: str, room: int) -> str:
        limit = self.width - room
        return line if len(line) <= limit else f"{line[: limit - 1]}…"

    # roles

    def _on_role(self, event: Mapping[str, Any]) -> list[Line]:
        self.role, self.model = str(event.get("role") or ""), safe(str(event.get("model") or ""))
        if self.role == "architect":
            return []
        return [
            *self._settle_reads(),
            [],
            [
                ("role", f"● {words.ROLES.get(self.role, self.role)}"),
                ("quiet", f" · {self.model}" if self.model else ""),
            ],
        ]

    def _on_mode(self, event: Mapping[str, Any]) -> list[Line]:
        mode = words.MODES.get(str(event.get("mode")))
        return [[("role", f"● {mode}")]] if event.get("mode") == "research" and mode else []

    def _on_plan_closed(self, event: Mapping[str, Any]) -> list[Line]:
        plan = event.get("plan") if isinstance(event.get("plan"), Mapping) else {}
        lines = [*self._settle_reads(), [], [("heading", "Plan")]]
        goal = safe(str(plan.get("problem") or plan.get("goal") or plan.get("summary") or ""))
        if goal:
            lines += wrap([("", goal)], self.width)
        for key, title in (
            ("design", "Diseño"),
            ("steps", ""),
            ("constraints", "Restricciones"),
            ("checks", "Comprobaciones"),
        ):
            value = plan.get(key)
            if not value:
                continue
            if title:
                lines.append([("strong", title)])
            for item in [value] if isinstance(value, str) else value:
                said = (
                    item
                    if isinstance(item, str)
                    else str(item.get("text") or item.get("command") or "")
                )
                lines += wrap([("", safe(said))], self.width, [("quiet", "• ")], [("", "  ")])
        return lines

    def _on_audit(self, event: Mapping[str, Any]) -> list[Line]:
        failures = [
            safe(str(one if isinstance(one, str) else one.get("text") or one))
            for one in event.get("failures") or []
        ]
        checks = [one for one in event.get("checks") or [] if isinstance(one, Mapping)]
        facts = []
        if failures:
            facts.append(words.count(len(failures), "fallo", "fallos"))
        else:
            passed = sum(1 for check in checks if check.get("ok") is True)
            missed = sum(1 for check in checks if check.get("ok") is None)
            if passed:
                facts.append(words.count(passed, "comprobación pasó", "comprobaciones pasaron"))
            if missed:
                facts.append(words.count(missed, "no se pudo ejecutar", "no se pudieron ejecutar"))
        if event.get("approved") is True:
            head: Line = [("good", "✓ Aprobado")]
        elif event.get("approved") is False and event.get("returned"):
            head = [
                (
                    "warn",
                    f"↺ De vuelta al Implementador · {event.get('round')} de {event.get('limit')}",
                )
            ]
        elif event.get("approved") is False:
            head = [("bad", "✕ No aprobado")]
            self.can_fix = True
        else:
            head = [("bad", "✕ Sin veredicto del Verificador")]
        lines = [*self._settle_reads(), [*head, ("quiet", "".join(f" · {fact}" for fact in facts))]]
        for failure in failures:
            lines += wrap([("", failure)], self.width, [("bad", "  • ")], [("", "    ")])
        return lines

    def _on_role_loading(self, event: Mapping[str, Any]) -> list[Line]:
        return [[("quiet", f"Cargando {safe(str(event.get('model') or ''))}…")]]

    def _on_role_model_failed(self, event: Mapping[str, Any]) -> list[Line]:
        return [
            [
                (
                    "warn",
                    f"No se pudo cargar {safe(str(event.get('model') or ''))}. "
                    "Se usa el modelo principal.",
                )
            ]
        ]

    def _on_offline(self, event: Mapping[str, Any]) -> list[Line]:
        return [[("warn", "Sin internet. El trabajo sigue cuando vuelva la conexión.")]]

    def _on_online(self, event: Mapping[str, Any]) -> list[Line]:
        return [[("good", "Volvió la conexión.")]] if event.get("back") else []

    def _on_generation(self, event: Mapping[str, Any]) -> list[Line]:
        call, stage = str(event.get("call_id") or ""), event.get("stage")
        place = words.ROLES.get(str(event.get("place")), "Generación")
        if stage == "start":
            self._making[call] = self.clock()
            return []
        if stage not in ("end", "stopped", "failed"):
            return []
        started = self._making.pop(call, None)
        if stage == "stopped":
            return [[("quiet", f"■ {place} · Detenido")]]
        if stage == "failed":
            return wrap(
                [
                    ("bad", "✕ "),
                    ("", place),
                    ("quiet", f" · {safe(str(event.get('error') or 'No se pudo generar'))}"),
                ],
                self.width,
                rest=[("", "  ")],
            )
        facts = [safe(str(event.get("model") or "")), safe(str(event.get("price") or ""))]
        if started is not None:
            facts.append(words.elapsed(self.clock() - started))
        lines = [
            [
                ("good", "✓ "),
                ("", place),
                ("quiet", "".join(f" · {fact}" for fact in facts if fact)),
            ]
        ]
        files = event.get("files") or event.get("saved") or []
        lines += [[("", "  "), ("link", shown_path(str(name)))] for name in files]
        return lines

    # questions

    def _on_approval_request(self, event: Mapping[str, Any]) -> list[Line]:
        if any(question.id == event.get("id") for question in self.questions):
            return []
        question = ask_approval(event)
        lines = self._settle_reads()
        if event.get("auto"):
            return [
                *lines,
                [("good", "✓ "), ("quiet", self._cut(f"Automático · {question.what}", 2))],
            ]
        self.questions.append(question)
        return lines

    def _on_approval_resolved(self, event: Mapping[str, Any]) -> list[Line]:
        question = self._answered(event)
        if question is None:
            return []
        return [self._receipt(question, event.get("allowed"), event.get("reason"))]

    def _on_permission_request(self, event: Mapping[str, Any]) -> list[Line]:
        name = safe(str(event.get("name") or event.get("component") or ""))
        lines = [safe(str(event.get(key))) for key in ("description", "target") if event.get(key)]
        weight = words.size(event.get("size_bytes"))
        if event.get("installed"):
            title, choices = (
                f"¿Usar {name}?",
                [("allow_session", "Permitir en esta sesión"), ("deny", words.DENY)],
            )
        else:
            title = f"¿Instalar {name}{f' ({weight})' if weight else ''}?"
            choices = [("install_and_allow", "Instalar"), ("deny", words.DENY)]
        self.questions.append(Question("permission", str(event["id"]), title, lines, choices, name))
        return self._settle_reads()

    def _on_permission_resolved(self, event: Mapping[str, Any]) -> list[Line]:
        question = self._answered(event)
        decision = event.get("decision")
        return (
            [
                self._receipt(
                    question, None if decision is None else decision != "deny", event.get("reason")
                )
            ]
            if question
            else []
        )

    def _on_budget_reached(self, event: Mapping[str, Any]) -> list[Line]:
        period = "del día" if event.get("period") == "day" else "del mes"
        currency = safe(str(event.get("currency") or "USD"))
        title = f"Presupuesto {period} alcanzado"
        lines = [
            f"Gasto: {event.get('spent') or 0:.2f} de {event.get('limit') or 0:.2f} {currency}"
        ]
        self.questions.append(
            Question(
                "budget",
                str(event["id"]),
                title,
                lines,
                [("continue", "Continuar esta tarea"), ("stop", "Detener")],
                title,
            )
        )
        return self._settle_reads()

    def _on_budget_decision(self, event: Mapping[str, Any]) -> list[Line]:
        question = self._answered(event)
        return (
            [self._receipt(question, event.get("decision") != "stop", event.get("reason"))]
            if question
            else []
        )

    def _answered(self, event: Mapping[str, Any]) -> Question | None:
        for question in self.questions:
            if question.id == event.get("id"):
                self.questions.remove(question)
                return question
        return None

    def _receipt(self, question: Question, allowed: Any, reason: Any) -> Line:
        if reason == "interrupted" or allowed is None:
            return [("quiet", self._cut(f"■ Sin respuesta · {question.what}", 0))]
        mark: Line = [("good", "✓ ")] if allowed else [("bad", "✕ ")]
        return [
            *mark,
            ("quiet", self._cut(f"{'Permitido' if allowed else 'Rechazado'} · {question.what}", 2)),
        ]

    # the turn

    def _on_turn_changes(self, event: Mapping[str, Any]) -> list[Line]:
        lines = self._settle_reads()
        return lines + self.changes(event)

    def changes(self, event: Mapping[str, Any]) -> list[Line]:
        files = [one for one in event.get("files") or [] if isinstance(one, Mapping)]
        if not files:
            return []
        lines: list[Line] = [
            [],
            [("strong", f"Cambios · {words.count(len(files), 'archivo', 'archivos')}")],
        ]
        whole = []
        for one in files:
            mark = {"added": "A", "deleted": "D"}.get(str(one.get("status")), "M")
            line: Line = [("quiet", f"  {mark} "), ("", shown_path(str(one.get("path"))))]
            if isinstance(one.get("added"), int):
                line += [
                    ("added", f" +{one['added']}"),
                    ("removed", f" −{one.get('removed') or 0}"),
                ]
            lines.append(line)
            whole.append(safe(str(one.get("diff") or "")))
        if any(whole):
            self.details.append(Detail("Cambios", "\n".join(whole)))
        return lines

    def _on_steer_applied(self, event: Mapping[str, Any]) -> list[Line]:
        text = self.steers.pop(str(event.get("id")), "")
        return [*self._settle_reads(), [], *said(text, self.width)] if text else []

    def _on_steer_dropped(self, event: Mapping[str, Any]) -> None:
        if text := self.steers.pop(str(event.get("id")), ""):
            self.returned.append(text)

    def _on_compacted(self, event: Mapping[str, Any]) -> list[Line]:
        return [*self._settle_reads(), [("quiet", "── Contexto compactado ──")]]

    def _on_auto_continuing(self, event: Mapping[str, Any]) -> list[Line]:
        return [*self._drop_quietly()]

    def _drop_quietly(self) -> list[Line]:
        writer, self._writer = self._writer, None
        return writer.close() if writer is not None else []

    def _on_model_restarting(self, event: Mapping[str, Any]) -> list[Line]:
        return [[("warn", "El modelo local se cerró. Iniciándolo de nuevo…")]]

    def _on_model_changed(self, event: Mapping[str, Any]) -> list[Line]:
        model = event.get("model") if isinstance(event.get("model"), Mapping) else {}
        return [[("quiet", f"Modelo: {safe(str(model.get('label') or model.get('id') or ''))}")]]

    def _on_background_finished(self, event: Mapping[str, Any]) -> list[Line]:
        command = safe(str(event.get("command") or "")).split("\n", 1)[0]
        code = event.get("exit_code")
        ok = code == 0
        return [
            [
                ("good" if ok else "bad", "✓ " if ok else "✕ "),
                ("", f"Terminó en segundo plano: {command}"),
                ("quiet", "" if ok or code is None else f" · salió con {code}"),
            ]
        ]

    def _on_wake_started(self, event: Mapping[str, Any]) -> None:
        self.start()

    def _on_resume_started(self, event: Mapping[str, Any]) -> list[Line]:
        self.start()
        return [[("quiet", "Reintentando…")]]

    def _on_component_install_started(self, event: Mapping[str, Any]) -> None:
        self.installing[str(event.get("id"))] = (safe(str(event.get("name") or "")), 0)

    def _on_component_install_progress(self, event: Mapping[str, Any]) -> None:
        name, _ = self.installing.get(str(event.get("id")), (str(event.get("id")), 0))
        total = event.get("total") or 0
        self.installing[str(event.get("id"))] = (
            name,
            int(100 * (event.get("downloaded") or 0) / total) if total else 0,
        )

    def _on_component_installed(self, event: Mapping[str, Any]) -> list[Line]:
        self.installing.pop(str(event.get("id")), None)
        return [[("good", "✓ "), ("", f"{safe(str(event.get('name') or ''))} instalado")]]

    def _on_component_install_failed(self, event: Mapping[str, Any]) -> list[Line]:
        self.installing.pop(str(event.get("id")), None)
        if event.get("kind") == "cancelled":
            return []
        why = {"disk": "No hay espacio suficiente.", "offline": "Sin conexión."}.get(
            str(event.get("kind")), safe(str(event.get("error") or "")).split("\n", 1)[0]
        )
        return [
            [
                ("bad", "✕ "),
                ("", f"No se pudo instalar {safe(str(event.get('name') or ''))}"),
                ("quiet", f" · {why}" if why else ""),
            ]
        ]

    def _on_program_missing(self, event: Mapping[str, Any]) -> list[Line]:
        how = event.get("command") or event.get("official_url") or ""
        return [
            [
                ("warn", f"Falta {safe(str(event.get('name') or ''))}"),
                ("quiet", f" · {safe(str(how))}" if how else ""),
            ]
        ]

    def _on_service_error(self, event: Mapping[str, Any]) -> None:
        self.failure = dict(event)

    def _on_error(self, event: Mapping[str, Any]) -> list[Line]:
        lines = self._end("error")
        why = (
            "No se encontró la carpeta del proyecto"
            if event.get("code") == "project_missing"
            else ""
        )
        return [
            *lines,
            *wrap(
                [("bad", "✕ "), ("", why or safe(str(event.get("message") or "Error")))],
                self.width,
                rest=[("", "  ")],
            ),
        ]

    def _on_turn_complete(self, event: Mapping[str, Any]) -> list[Line]:
        if not self.running:
            return []
        reason = str(event.get("stop_reason") or "end_turn")
        self.final_text = str(event.get("final_text") or "") if reason == "end_turn" else ""
        took = self.clock() - self.since
        lines = self._end(reason)
        if reason == "provider_failure":
            return lines + self.failed(self.failure or {})
        if reason != "end_turn":
            return [*lines, [("warn", f"■ {words.STOPS.get(reason, words.STOPPED)}")]]
        self.plan_ready = self._plan_mode()
        return [*lines, [("quiet", f"Listo · {words.elapsed(took)}")]]

    def failed(self, event: Mapping[str, Any]) -> list[Line]:
        service = safe(str(event.get("service") or "El servicio"))
        said_so = words.FAILURES.get(str(event.get("category")), words.FAILURE).format(service)
        lines = wrap([("bad", "✕ "), ("", said_so)], self.width, rest=[("", "  ")])
        if detail := safe(str(event.get("message") or "")).strip().split("\n", 1)[0]:
            code = " ".join(str(event[key]) for key in ("status", "code") if event.get(key))
            lines += wrap([("quiet", f"{code} {detail}".strip()[:400])], self.width, [("", "  ")])
        resume = event.get("resume")
        if isinstance(resume, Mapping):
            lines.append(
                [
                    (
                        "quiet",
                        f"  Se reintenta en {words.elapsed(float(resume.get('in_seconds') or 0))}",
                    )
                ]
            )
        elif event.get("category") not in ("context_overflow", "model_gone"):
            lines.append([("quiet", "  Enter sin mensaje para reintentar")])
        return lines

    def _end(self, reason: str) -> list[Line]:
        lines = [*self._drop_quietly(), *self._settle_reads()]
        self.running, self.ended = False, reason
        self.calls.clear()
        self._making.clear()
        self.questions.clear()
        return lines


def said(text: str, width: int) -> list[Line]:
    """The person's own message, as it stays in the conversation."""
    lines: list[Line] = []
    for index, source in enumerate(safe(text).split("\n")):
        mark = [("mine", "› " if index == 0 else "  ")]
        lines += wrap([("mine", source)], width, mark, [("mine", "  ")])
    return lines


def replay(items: list[Mapping[str, Any]], width: int) -> list[Line]:
    """`GET /history`'s items, drawn as they were live."""
    thread = Thread(width=width)
    lines: list[Line] = []
    for item in items:
        kind = item.get("type")
        if kind in ("user", "steer"):
            lines += [*thread._settle_reads(), [], *said(str(item.get("text") or ""), width)]
        elif kind == "assistant":
            lines += thread.handle({"type": "assistant_text", "text": item.get("text")})
        elif kind == "tool":
            event = {**item, "type": "tool_end"}
            detail = event.get("detail")
            if isinstance(detail, Mapping) and detail.get("kind") == "made":
                files = detail.get("files") or []
                place = words.ROLES.get(str(detail.get("place")), "Generación")
                lines += [
                    *thread._settle_reads(),
                    [("good", "✓ "), ("", place)],
                    *[[("", "  "), ("link", shown_path(str(name)))] for name in files],
                ]
                continue
            lines += thread.handle(event)
        elif kind == "turn_changes":
            lines += thread.handle({**item, "type": "turn_changes"})
        elif kind == "compaction":
            lines += thread.handle({"type": "compacted"})
        elif kind == "turn_stopped":
            lines.append([("warn", f"■ {words.STOPS.get(str(item.get('reason')), words.STOPPED)}")])
        elif kind == "rewind":
            lines.append([("quiet", "── Se volvió a un punto anterior ──")])
    return lines + thread._settle_reads()
