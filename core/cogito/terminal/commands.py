"""What each ``/`` command does here. The answer is printed below the conversation or shown in
a list; none of it reaches the model, but for the commands that are a message.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import subprocess
import time
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

from . import link, words
from .markdown import Line, safe
from .screen import Menu, Row
from .thread import shown_path

if TYPE_CHECKING:
    from .session import Session

#: The project's instruction files, as the core reads them (`context/prompt.py`).
MEMORY_FILES = ("CLAUDE.md", "AGENTS.md", ".cursorrules")
#: «Deshacer» on a deleted session or server; the core keeps them a little longer.
UNDO_SECONDS = 8.0

#: Why a key was not kept, by the core's ``problem`` (`keys-view.js`).
KEY_PROBLEMS = {
    "empty": "Falta la clave.",
    "not_a_key": "La clave no es válida. Copiar la clave completa, sin espacios.",
    "subscription": "El plan de Claude no se puede usar aquí: Anthropic solo lo permite en sus "
    "propias aplicaciones. Se necesita una clave de API.",
    "admin": "Es una clave de administrador y no da acceso a los modelos. Se necesita una clave "
    "de API estándar.",
    "google": "Gemini se usa a través de OpenRouter. Con una clave de OpenRouter, buscar «gemini» "
    "entre sus modelos.",
}
#: A test that failed, by its ``kind`` (`welcome-view.js`).
TEST_FAILURES = {
    "unauthorized": "Clave no válida.",
    "no_key": "Falta la clave.",
    "no_url": "Falta la URL.",
    "unreachable": "Sin conexión con {host}.",
    "timeout": "{host} no respondió a tiempo.",
    "rate_limited": "Límite de uso alcanzado.",
    "invalid": "La respuesta no es una lista de modelos.",
    "insecure": "La clave solo viaja por https.",
    "bad_url": "URL no válida. Debe empezar con https://.",
    "http": "El servicio respondió {status}.",
}
CONNECTION = {
    "connected": "Conectado",
    "failed": "No se pudo conectar",
    "login": "Requiere iniciar sesión",
    "starting": "Iniciando…",
    "disabled": "Desactivado",
}
CONNECTION_REFUSED = {
    "name": "Nombre no válido",
    "taken": "Ese nombre ya existe",
    "address": "La dirección debe ser https",
    "command": "Comando no válido",
}
MEDIA_NEEDS = {
    "image": "Requiere una clave de OpenRouter (/connect).",
    "video": "Requiere una clave de OpenRouter (/connect).",
    "model3d": "Requiere una clave de Tripo o Meshy (/connect).",
    "audio": "Requiere una clave de OpenRouter o ElevenLabs (/connect).",
    "voice": "Requiere una clave de OpenRouter (/connect).",
}


def when(at: str) -> str:
    """How long ago, as a list of sessions says it."""
    try:
        then = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return ""
    now = datetime.now().astimezone()
    days = (now.date() - then.date()).days
    if days == 0:
        return f"hoy {then:%H:%M}"
    if days == 1:
        return f"ayer {then:%H:%M}"
    return f"hace {days} días" if days < 7 else f"{then:%d/%m/%Y}"


def failure_text(answer: Mapping[str, Any]) -> str:
    if (problem := str(answer.get("problem") or "")) in KEY_PROBLEMS:
        return KEY_PROBLEMS[problem]
    failure = answer.get("failure")
    if not isinstance(failure, Mapping):
        return f"No se pudo conectar. {safe(str(answer.get('error') or ''))}".strip()
    text = TEST_FAILURES.get(str(failure.get("kind")), "No se pudo conectar.").format(
        host=failure.get("host") or "el servicio", status=failure.get("status") or ""
    )
    detail = safe(str(failure.get("message") or "")).split("\n", 1)[0][:200]
    return f"{text} {detail}".strip()


def to_markdown(title: str, items: list[Mapping[str, Any]]) -> str:
    """The conversation as a file, the same one the app exports (`commands-view.js`)."""
    out, tools = [f"# {title}", ""], []

    def flush() -> None:
        if tools:
            out.extend([*(f"- `{tool}`" for tool in tools), ""])
            tools.clear()

    for item in items:
        kind = item.get("type")
        if kind in ("user", "steer"):
            flush()
            out.extend(["## Tú", "", str(item.get("text") or ""), ""])
        elif kind == "assistant" and item.get("text"):
            flush()
            out.extend(["## Cogito", "", str(item["text"]), ""])
        elif kind == "tool":
            target = item.get("target")
            what = (
                " ".join(str(value) for value in (target or {}).values())
                if isinstance(target, Mapping)
                else ""
            )
            tools.append(f"{item.get('name')} {what}".strip().replace("\n", " "))
    flush()
    return "\n".join(out).strip() + "\n"


class Commands:
    def __init__(self, session: Session) -> None:
        self.s = session

    async def run(self, name: str, argument: str) -> None:
        if name in words.MAKES:
            await self.makes(name, argument)
            return
        await getattr(self, f"do_{name}")(argument)

    def say(self, *lines: str | Line) -> None:
        self.s.screen.print(
            [[("quiet", line)] if isinstance(line, str) else line for line in lines]
        )

    def refused(self, answer: Mapping[str, Any]) -> None:
        busy = answer.get("status") == 409
        known = words.ERRORS.get(str(answer.get("error")))
        detail = "" if busy or known else safe(str(answer.get("error") or "")).split("\n", 1)[0]
        self.say(
            [
                ("bad", "✕ "),
                ("", known or (words.BUSY if busy else words.FAILED)),
                ("quiet", f" {detail}" if detail else ""),
            ]
        )

    async def pick(self, title: str, rows: list[Row], *lines: str, **more: Any) -> Any:
        return await self.s.screen.choose(Menu(title, rows, list(lines), **more))

    async def field(
        self, title: str, label: str, *lines: str, secret: bool = False, value: str = ""
    ) -> str:
        said_so = await self.s.screen.choose(
            Menu(title, [], list(lines), ask=label, secret=secret, value=value)
        )
        return str(said_so or "").strip()

    # -- sessions -----------------------------------------------------------------------------

    async def do_new(self, _: str) -> None:
        if self.s.thread.running:
            self.say(words.BUSY)
            return
        if await self.s.open("new"):
            self.say("── Sesión nueva ──")

    async def _conversations(self) -> list[Mapping[str, Any]]:
        answer = await self.s.ask(
            "GET", f"/projects/conversations?{urlencode({'project_root': str(self.s.root)})}"
        )
        return [one for one in answer.get("conversations") or [] if one.get("messages")]

    async def find_session(self, wanted: str) -> str | None:
        """`--resume`'s value: an id, words of a title, or "" to choose from the list."""
        found = await self._conversations()
        if wanted:
            for one in found:
                if one.get("id") == wanted:
                    return wanted
            matching = [
                one
                for one in found
                if all(
                    word in words.plain(str(one.get("title") or ""))
                    for word in words.plain(wanted).split()
                )
            ]
            if len(matching) == 1:
                return str(matching[0]["id"])
            if not matching:
                self.say(f"No se encontró la sesión «{safe(wanted)}».")
            found = matching or found
        return await self._choose_session(found)

    async def _choose_session(self, found: list[Mapping[str, Any]]) -> str | None:
        if not found:
            self.say("Este proyecto no tiene sesiones anteriores.")
            return None
        root = str(self.s.root)
        rows = [
            Row(
                str(one["id"]),
                safe(str(one.get("title") or "Sin título")).split("\n", 1)[0],
                " · ".join(
                    filter(
                        None,
                        (
                            when(str(one.get("last_at") or "")),
                            "abierta" if one.get("open") == self.s.id else "",
                        ),
                    )
                ),
            )
            for one in found
        ]
        gone: list[tuple[int, Row, float]] = []

        async def delete(row: Row | None) -> list[Row] | None:
            if row is None:
                return None
            if row.note.endswith("abierta"):
                menu.note = "Es la sesión abierta"
                return None
            answer = await self.s.ask(
                "DELETE",
                f"/projects/conversations/{quote(row.value)}?{urlencode({'project_root': root})}",
            )
            if answer.get("error"):
                menu.note = "La sesión está en uso" if answer.get("status") == 409 else words.FAILED
                return None
            gone.append((menu.rows.index(row), row, time.monotonic()))
            menu.note = f"Eliminada: {row.label}. Ctrl+Z deshacer"
            return [one for one in menu.rows if one is not row]

        async def undo(_: Row | None) -> list[Row] | None:
            if not gone:
                return None
            at, row, since = gone.pop()
            answer = await self.s.ask(
                "PUT",
                f"/projects/conversations/{quote(row.value)}",
                {"project_root": root, "deleted": False},
            )
            if time.monotonic() - since > UNDO_SECONDS + 1 or answer.get("error"):
                menu.note = "Ya no se puede deshacer"
                return None
            menu.note = ""
            return [*menu.rows[:at], row, *menu.rows[at:]]

        menu = Menu(
            "Sesiones", rows, search=True, keys={"delete": ("eliminar", delete), "c-z": ("", undo)}
        )
        return await self.s.screen.choose(menu)

    async def do_resume(self, wanted: str) -> None:
        if self.s.thread.running:
            self.say(words.BUSY)
            return
        chosen = await self.find_session(wanted)
        if chosen and chosen != self.s.conversation:
            self.say("── Sesión anterior ──")
            await self.s.open(chosen)

    async def do_rewind(self, _: str) -> None:
        rows = [
            Row(point, safe(text).split("\n", 1)[0] or "…")
            for point, text in reversed(self.s.points)
        ]
        if self.s.redo:
            rows.insert(0, Row("", "Rehacer lo que se deshizo"))
        if not rows:
            self.say("Esta conversación no tiene mensajes a los que volver.")
            return
        point = await self.pick("Volver a un mensaje anterior", rows)
        if point is None:
            return
        if point == "":
            answer = await self.s.mine("POST", f"/redo/{quote(self.s.redo)}", {})
            if answer.get("error"):
                self.refused(answer)
            else:
                self.s.redo = ""
                self.say("── Se rehizo ──")
            return
        plan = await self.s.mine("GET", f"/rewind/{quote(point)}")
        if plan.get("error"):
            self.refused(plan)
            return
        files, conflicts = (
            plan.get("files") or [],
            [str(one.get("path")) for one in plan.get("conflicts") or []],
        )
        count = words.count(len(files), "archivo", "archivos")
        what = (
            f"Se deshacen los cambios posteriores: {count} y la conversación"
            if files
            else "Se deshace la conversación posterior"
        )
        rows = [Row({}, "Volver aquí")]
        lines = [what, *(shown_path(str(one.get("path"))) for one in files[:8])]
        if conflicts:
            rows = [
                Row({"keep_conflicts": True}, "Volver y conservar esos archivos"),
                Row({"force": True}, "Volver y sobrescribirlos"),
            ]
            lines.append(
                "Con cambios posteriores de otra mano: "
                + ", ".join(shown_path(path) for path in conflicts[:6])
            )
        body = await self.pick("¿Volver a este punto?", rows, *lines)
        if body is None:
            return
        answer = await self.s.mine("POST", f"/rewind/{quote(point)}", body)
        if answer.get("error"):
            self.refused(answer)

    def rewound(self, event: Mapping[str, Any]) -> None:
        """The core went back to a point: what the conversation says, and the message's words."""
        ids = [point for point, _ in self.s.points]
        if event.get("point_id") in ids:
            del self.s.points[ids.index(event["point_id"]) :]
        self.s.redo = str(event.get("redo_id") or "") if event.get("redo") else ""
        files = event.get("files") or []
        restored = (
            f" · {words.count(len(files), 'archivo restaurado', 'archivos restaurados')}"
            if files
            else ""
        )
        self.say([], f"── Se volvió a un punto anterior{restored} ──")
        if text := str(event.get("point_text") or ""):
            self.s._give_back(text)

    async def do_export(self, _: str) -> None:
        items: list[Mapping[str, Any]] = []
        before = ""
        while True:
            page = await self.s.mine(
                "GET", f"/history?limit=200{f'&before={quote(before)}' if before else ''}"
            )
            if page.get("error"):
                self.refused(page)
                return
            items[:0] = page.get("items") or []
            before = str(page.get("before") or "")
            if not before:
                break
        title = self.s.title or "Conversación"
        stem = re.sub(r"[^\w -]+", "", title).strip()[:60] or "conversacion"
        path = self.s.root / f"{stem}.md"
        number = 2
        while path.exists():
            path, number = self.s.root / f"{stem} {number}.md", number + 1
        try:
            path.write_text(to_markdown(title, items), encoding="utf-8")
        except OSError as exc:
            self.refused({"error": exc.strerror})
            return
        self.say(f"Guardada en {path.name}.")

    # -- the conversation -----------------------------------------------------------------------

    async def do_compact(self, _: str) -> None:
        self.s.screen.note("Resumiendo la conversación…", 600)
        answer = await self.s.mine("POST", "/compact", {}, timeout=link.LONG_SECONDS)
        self.s.screen.note("", 0)
        if answer.get("error"):
            self.refused(answer)
        elif not answer.get("folded"):
            self.say("No hay nada que resumir.")
        elif answer.get("used_before") and answer.get("used_after"):
            self.say(
                f"El contexto pasó de {answer['used_before']:,} a unos "
                f"{answer['used_after']:,} tokens."
            )

    async def do_context(self, _: str) -> None:
        answer = await self.s.mine("GET", "/context")
        if answer.get("error"):
            self.refused(answer)
            return
        parts = [one for one in answer.get("parts") or [] if one.get("id") in words.PARTS]
        used, limit = sum(one["tokens"] for one in parts), answer.get("window_tokens") or 0
        whole = max(limit, used, 1)
        rows = [(words.PARTS[one["id"]], one["tokens"]) for one in parts]
        if limit:
            rows.append(("Libre", max(0, limit - used)))
        self.say(
            [],
            [
                ("strong", "Contexto"),
                ("quiet", f" · ≈ {used:,}{f' de {limit:,}' if limit else ''} tokens"),
            ],
        )
        for name, tokens in rows:
            filled = round(20 * tokens / whole)
            self.say(
                [
                    ("", f"  {name:<27}"),
                    ("chosen" if name != "Libre" else "quiet", "█" * filled + "░" * (20 - filled)),
                    ("", f" {tokens:>9,}"),
                    ("quiet", f" {100 * tokens / whole:5.1f} %"),
                ]
            )
        if at := answer.get("compact_at"):
            self.say(f"  Se resume sola al llegar a {at * 100:.0f} %.")

    async def do_usage(self, _: str) -> None:
        answer = await self.s.ask("GET", "/usage")
        active = answer.get("active")
        if not isinstance(active, Mapping):
            self.refused(answer)
            return
        facts = [
            f"{active.get('tokens_today') or 0:,} tokens en "
            f"{active.get('requests_today') or 0:,} peticiones"
        ]
        if cost := active.get("cost_today"):
            facts.append(f"≈ ${cost['amount']:.2f} {cost['currency']}")
        if speed := active.get("tokens_per_second"):
            facts.append(f"{speed} tokens por segundo")
        self.say(
            [],
            [("strong", "Uso de hoy"), ("quiet", f" · {safe(str(active.get('label') or ''))}")],
            f"  {' · '.join(facts)}",
        )
        budget = answer.get("budget") if isinstance(answer.get("budget"), Mapping) else {}
        month = (answer.get("spend") or {}).get("month_to_date") or {}
        for currency, amount in month.items():
            limit = f" de ${budget['limit']:.2f}" if budget.get("limit") else ""
            self.say(f"  Este mes: ${amount:.2f}{limit} {currency}")

    async def budget(self) -> bool:
        """A new limit, typed while a turn waits at the old one."""
        held = await self.s.ask("GET", "/settings/budget")
        said_so = await self.field("Presupuesto del mes", held.get("currency") or "USD")
        with contextlib.suppress(ValueError):
            amount = float(said_so.replace(",", ".").lstrip("$"))
            answer = await self.s.ask("PUT", "/settings/budget", {"monthly": amount, "daily": None})
            return not answer.get("error")
        return False

    async def do_btw(self, question: str) -> None:
        aside = f"aside-{time.monotonic_ns()}"
        self.s.screen.note("Respondiendo aparte…", 600)
        answer = await self.s.mine(
            "POST", "/aside", {"id": aside, "question": question}, timeout=link.LONG_SECONDS
        )
        self.s.asides.pop(aside, None)
        self.s.screen.note("", 0)
        if answer.get("error"):
            self.refused(answer)
            return
        text = answer.get("text") or "No se pudo responder sin herramientas. Enviar como mensaje."
        self.say([], [("strong", f"Aparte · {safe(question)}")])
        self.s.screen.print(self.s.markdown(str(text)))
        self.say("No se guarda en la conversación.")

    async def _going(self, path: str, body: Any, text: str) -> None:
        """A message whose turn starts, or ends, another way."""
        if self.s.thread.running:
            self.say(words.BUSY)
            return
        answer = await self.s.mine("POST", path, body)
        if answer.get("error"):
            self.refused(answer)
            return
        await self.s.send(text)

    async def do_build(self, text: str) -> None:
        await self._going("/mode", {"mode": "build"}, text)

    async def do_research(self, text: str) -> None:
        await self._going("/mode", {"mode": "research"}, text)

    async def do_goal(self, text: str) -> None:
        await self._going("/goal", {"returns": 12}, text)

    async def do_plan(self, text: str) -> None:
        await self.s.set_mode("plan" if text or self.s.mode != "plan" else "")
        if text:
            await self.s.send(text)
        else:
            self.say(f"Modo plan {'activado' if self.s.mode == 'plan' else 'desactivado'}.")

    async def do_auto(self, _: str) -> None:
        await self.s.set_mode("" if self.s.mode == "auto" else "auto")
        self.say(
            "Automático activado: los permisos se conceden sin preguntar."
            if self.s.mode == "auto"
            else "Automático desactivado."
        )

    async def makes(self, name: str, what: str) -> None:
        place, message = words.MAKES[name]
        view = await self.s.ask("GET", "/roles")
        row = next((one for one in view.get("places") or [] if one.get("place") == place), {})
        if not row.get("model") or row.get("problem") or row.get("install"):
            self.say("Elegir un modelo para usar este comando.")
            await self._choose_maker(row or {"place": place})
            view = await self.s.ask("GET", "/roles")
            row = next((one for one in view.get("places") or [] if one.get("place") == place), {})
            if not row.get("model") or row.get("problem") or row.get("install"):
                self.s._give_back(f"/{name} {what}")
                return
        await self._going("/mode", {"mode": "build"}, message.format(what))

    # -- the project ----------------------------------------------------------------------------

    async def do_diff(self, _: str) -> None:
        answer = await self.s.mine("GET", "/changes")
        if answer.get("error") == "no repository":
            self.say("Esta carpeta no es un repositorio de git.")
        elif answer.get("error"):
            self.refused(answer)
        elif lines := self.s.thread.changes(answer):
            self.s.screen.print(lines)
            await self.s.details()
        else:
            self.say("No hay cambios sin commit.")

    async def do_audit(self, _: str) -> None:
        self.s.screen.note("El Verificador revisa los cambios…", 600)
        answer = await self.s.mine("POST", "/audit", {}, timeout=link.LONG_SECONDS)
        self.s.screen.note("", 0)
        if answer.get("error"):
            self.refused(answer)
        elif not answer.get("audited"):
            self.say("No hay cambios que revisar.")

    async def do_init(self, _: str) -> None:
        await self.s.send(words.INIT_PROMPT)

    async def do_memory(self, _: str) -> None:
        path = next(
            (self.s.root / name for name in MEMORY_FILES if (self.s.root / name).is_file()), None
        )
        if path is None:
            self.say("Este proyecto no tiene instrucciones. /init crea AGENTS.md.")
            return
        editor = (
            os.environ.get("VISUAL")
            or os.environ.get("EDITOR")
            or ("notepad" if os.name == "nt" else "")
        )
        if not editor:
            editor = next((name for name in ("nano", "vim", "vi") if shutil.which(name)), "")
        if not editor:
            self.say(f"No se encontró un editor. Las instrucciones están en {path.name}.")
            return
        import shlex

        arguments = [editor] if os.name == "nt" else shlex.split(editor)
        await self.s.screen.aside(lambda: subprocess.run([*arguments, str(path)], check=False))

    # -- settings -------------------------------------------------------------------------------

    async def do_model(self, name: str) -> None:
        catalog = await self.s.ask("GET", "/models")
        every = [one for group in catalog.get("groups") or [] for one in group.get("models") or []]
        if not every:
            self.say("No hay modelos. /connect agrega uno.")
            return
        wanted = name.lower().split()
        found = [
            one
            for one in every
            if all(word in f"{one['id']} {one.get('label')}".lower() for word in wanted)
        ]
        if name and not found:
            self.say(f"No se encontró el modelo «{safe(name)}».")
            return
        exact = [one for one in found if one["id"] == name]
        if name and (exact or len(found) == 1):
            chosen = (exact or found)[0]["id"]
        else:
            levels = list(words.THINKING)

            def turn(by: int) -> Any:
                async def go(_: Row | None) -> None:
                    now = levels.index(self.s.thinking or "normal")
                    self.s.thinking = levels[max(0, min(len(levels) - 1, now + by))]
                    menu.lines = [f"Pensar: {words.THINKING[self.s.thinking]}  (← → cambiar)"]

                return go

            rows = [self._model_row(one, catalog.get("active")) for one in found]
            menu = Menu(
                "Seleccionar modelo",
                rows,
                search=True,
                at=next(
                    (i for i, one in enumerate(found) if one["id"] == catalog.get("active")), 0
                ),
                lines=[f"Pensar: {words.THINKING[self.s.thinking or 'normal']}  (← → cambiar)"],
                keys={"left": ("", turn(-1)), "right": ("", turn(1))},
            )
            chosen = await self.s.screen.choose(menu)
        if chosen and chosen != catalog.get("active"):
            await self._switch(chosen)

    @staticmethod
    def _model_row(one: Mapping[str, Any], active: Any) -> Row:
        missing = {"key": "falta la clave", "install": "falta la instalación"}.get(
            str(one.get("missing")), ""
        )
        where = "LOCAL" if one.get("origin") == "local" else "API"
        return Row(
            one["id"],
            safe(str(one.get("label") or one["id"])),
            " · ".join(filter(None, (where, missing))),
            "✓" if one["id"] == active else " ",
        )

    async def _switch(self, model: str) -> bool:
        self.s.screen.note("Cambiando de modelo…", 600)
        # Before a first model there is no session to ask through.
        path = f"/sessions/{quote(self.s.id)}/model" if self.s.id else "/connect/activate"
        answer = await self.s.ask("POST", path, {"model_id": model}, timeout=link.LONG_SECONDS)
        self.s.screen.note("", 0)
        if not answer.get("error"):
            if not self.s.id:
                await self.s.first_model(answer.get("model") or {})
            return True
        if answer.get("error") == "unavailable":
            what = (
                "la clave. /connect la agrega"
                if answer.get("missing") == "key"
                else "su instalación"
            )
            self.say(f"Al modelo le falta {what}.")
        elif answer.get("error") == "failed":
            log = [safe(str(line)) for line in answer.get("log") or []][-6:]
            self.say(
                [("bad", "✕ "), ("", "El modelo no pudo iniciar.")], *(f"  {line}" for line in log)
            )
        else:
            self.refused(answer)
        return False

    async def do_roles(self, _: str) -> None:
        at = 0
        while True:
            view = await self.s.ask("GET", "/roles")
            places = view.get("places") or []
            if not places:
                self.refused(view)
                return
            rows = []
            for one in places:
                label = safe(str((one.get("model") or {}).get("label") or ""))
                if one.get("media"):
                    now = label or (
                        "TRELLIS, en Blender" if one["place"] == "model3d" else "Sin elegir"
                    )
                else:
                    now = label if one.get("chosen") else f"Principal ({label})"
                if one.get("problem"):
                    now += " · no disponible"
                if one.get("install"):
                    now += f" · falta descargarla: {words.size(one['install'].get('size_bytes'))}"
                rows.append(Row(one, f"{words.ROLES.get(one['place'], one['place']):<14}", now))
            menu = Menu(
                "Puestos", rows, ["Los puestos sin modelo asignado usan el principal."], at=at
            )
            place = await self.s.screen.choose(menu)
            if place is None:
                return
            at = places.index(place)
            if place.get("media"):
                await self._choose_maker(place)
            else:
                await self._choose_worker(place)

    async def _choose_worker(self, place: Mapping[str, Any]) -> None:
        catalog = await self.s.ask("GET", "/models")
        every = [one for group in catalog.get("groups") or [] for one in group.get("models") or []]
        rows = [Row("", "Modelo principal", mark=" " if place.get("chosen") else "✓")]
        rows += [self._model_row(one, place.get("chosen")) for one in every]
        chosen = await self.pick(words.ROLES[place["place"]], rows, search=True)
        if chosen is not None:
            await self._assign(place["place"], chosen)

    async def _choose_maker(self, place: Mapping[str, Any]) -> None:
        name = str(place["place"])
        if place.get("install"):
            await self._download(place["install"])
            return
        listed = await self.s.ask("GET", f"/roles/media/{name}")
        models = listed.get("models") or []
        if not models:
            self.say(
                MEDIA_NEEDS.get(name, "")
                if not listed.get("error")
                else "No se pudo leer la lista de modelos."
            )
            return
        rows = [Row("", "Ninguno")] if place.get("chosen") else []
        rows += [
            Row(
                one["id"],
                safe(str(one.get("label") or one["id"])),
                safe(str(one.get("price") or "")),
                "✓" if one["id"] == place.get("chosen") else " ",
            )
            for one in models
        ]
        if name == "voice" and place.get("chosen"):
            rows.insert(0, Row("\0voice", "Elegir la voz"))
        chosen = await self.pick(
            words.ROLES[name],
            rows,
            "Se genera sin confirmación hasta el límite de gasto de la clave.",
            search=True,
        )
        if chosen == "\0voice":
            await self._choose_voice()
        elif chosen is not None and await self._assign(name, chosen):
            view = await self.s.ask("GET", "/roles")
            missing = next(
                (
                    one.get("install")
                    for one in view.get("places") or []
                    if one.get("place") == name
                ),
                None,
            )
            if missing:
                await self._download(missing)

    async def _choose_voice(self) -> None:
        held = await self.s.ask("GET", "/roles/voice")
        voices = [
            one if isinstance(one, Mapping) else {"id": one, "name": one}
            for one in held.get("voices") or []
        ]
        rows = [
            Row(
                str(one.get("id") or one.get("name")),
                safe(str(one.get("name") or one.get("label") or one.get("id"))),
                mark="✓" if (one.get("id") or one.get("name")) == held.get("chosen") else " ",
            )
            for one in voices
        ]
        chosen = await self.pick("Voz", rows, search=True) if rows else None
        if chosen:
            await self.s.ask(
                "PUT", "/roles/voice", {"voice": chosen, "speed": held.get("at") or 1.0}
            )

    async def _download(self, component: Mapping[str, Any]) -> None:
        weight = words.size(component.get("size_bytes"))
        if await self.pick(
            f"¿Descargar {weight}?", [Row(True, "Descargar"), Row(None, words.CANCEL)]
        ):
            answer = await self.s.ask(
                "POST", f"/components/{quote(str(component['id']))}/install", {}
            )
            if answer.get("error"):
                self.refused(answer)

    async def _assign(self, place: str, model: str) -> bool:
        answer = await self.s.ask("PUT", "/roles", {"place": place, "model": model})
        if answer.get("error"):
            self.refused(answer)
        return not answer.get("error")

    # keys

    async def do_connect(self, key: str) -> None:
        if key:
            await self.keep_key(key)
            return
        while True:
            listed, local = await asyncio.gather(
                self.s.ask("GET", "/services"), self.s.ask("GET", "/services/local")
            )
            services = listed.get("services") or []
            rows = [
                Row(
                    ("local", server, model),
                    safe(str(model)),
                    f"{safe(str(server.get('name')))} · en este equipo",
                )
                for server in local.get("servers") or []
                for model in server.get("models") or []
            ]
            rows.append(Row(("key",), "Pegar una clave", "el servicio se detecta automáticamente"))
            for one in sorted(services, key=lambda one: not one.get("connected")):
                if one.get("connected"):
                    count = len(one.get("models") or [])
                    note = " · ".join(
                        filter(
                            None,
                            (
                                str(one.get("hint") or ""),
                                words.count(count, "modelo", "modelos")
                                if one.get("kind") == "models"
                                else "",
                            ),
                        )
                    )
                    rows.append(Row(("service", one), safe(str(one.get("name"))), note, "✓"))
                else:
                    looks = one.get("looks")
                    rows.append(
                        Row(
                            ("service", one),
                            safe(str(one.get("name"))),
                            f"clave que empieza con {looks}" if looks else "",
                            " ",
                        )
                    )
            rows.append(Row(("other",), "Otro servidor compatible con OpenAI…"))
            chosen = await self.pick(
                "Conectar un servicio", rows, "La clave se guarda solo en este equipo.", search=True
            )
            if chosen is None:
                return
            if chosen[0] == "local":
                answer = await self.s.ask(
                    "POST",
                    "/services/local",
                    {"base_url": chosen[1]["base_url"], "model": chosen[2]},
                )
                if await self._added(answer):
                    return
            elif chosen[0] == "key" or (chosen[0] == "service" and not chosen[1].get("connected")):
                service = chosen[1] if chosen[0] == "service" else {}
                lines = await self._where(service)
                pasted = await self.field(
                    f"Conectar {safe(str(service.get('name') or 'un servicio'))}",
                    "Clave de API",
                    *lines,
                    secret=True,
                )
                if pasted and await self.keep_key(pasted, str(service.get("id") or "")):
                    return
            elif chosen[0] == "service":
                await self._service(chosen[1])
            elif await self._other_server():
                return

    async def _where(self, service: Mapping[str, Any]) -> list[str]:
        """The page where the key is made, as text: a terminal opens links by itself."""
        pages = (await self.s.ask("GET", "/connect/providers")).get("key_pages") or {}
        page = pages.get(service.get("id"))
        return [f"Crear una clave en {page}"] if page else []

    async def keep_key(self, key: str, service: str = "") -> bool:
        whose = await self.s.ask("POST", "/services/detect", {"key": key})
        if whose.get("problem"):
            self.say([("bad", "✕ "), ("", failure_text(whose))])
            return False
        if not whose.get("service") and not service:
            candidates = [one for one in whose.get("candidates") or [] if one.get("id") != "other"]
            if not candidates:
                self.say("No se reconoció el servicio. Elegirlo en /connect.")
                return False
            service = (
                await self.pick(
                    "¿De qué servicio es esta clave?",
                    [Row(one["id"], one["name"]) for one in candidates],
                )
                or ""
            )
            if not service:
                return False
        body = {"key": key} if whose.get("service") else {"key": key, "service": service}
        self.s.screen.note("Verificando la clave…", 60)
        answer = await self.s.ask("POST", "/services", body)
        self.s.screen.note("", 0)
        if not answer.get("ok"):
            self.say([("bad", "✕ "), ("", failure_text(answer))])
            return False
        self.say([("good", "✓ "), ("", f"{safe(str(answer.get('name')))} conectado")])
        added = answer.get("added") or []
        suggested = answer.get("suggested")
        if added and not await self._working():
            rows = [
                Row(
                    one["id"],
                    safe(str(one.get("label") or one["id"])),
                    "sugerido" if one["id"] == suggested else "",
                )
                for one in added
            ]
            at = next((i for i, one in enumerate(added) if one["id"] == suggested), 0)
            if model := await self.pick("Seleccionar modelo", rows, at=at):
                await self._switch(model)
        return True

    async def _working(self) -> bool:
        return bool((await self.s.ask("GET", "/settings/welcome")).get("working"))

    async def _added(self, answer: Mapping[str, Any]) -> bool:
        model = answer.get("model")
        if not isinstance(model, Mapping):
            self.refused(answer)
            return False
        return await self._switch(str(model["id"]))

    async def _other_server(self) -> bool:
        url = await self.field("Otro servidor", "URL", "Por ejemplo http://127.0.0.1:8080/v1")
        if not url:
            return False
        key = await self.field("Otro servidor", "Clave de API (vacío si no usa)", secret=True)
        body = {"provider": "other", "base_url": url, **({"key": key} if key else {})}
        answer = await self.s.ask("POST", "/connect/api/models", body)
        if not answer.get("ok"):
            self.say([("bad", "✕ "), ("", failure_text(answer))])
            return False
        rows = [
            Row(one["id"], safe(str(one.get("label") or one["id"])))
            for one in answer.get("models") or []
        ]
        model = await self.pick("Seleccionar modelo", rows, search=True)
        return bool(model) and await self._added(
            await self.s.ask("POST", "/connect/save", {"kind": "api", **body, "model": model})
        )

    async def _service(self, service: Mapping[str, Any]) -> None:
        name = safe(str(service.get("name")))
        rows = [Row("remove", "Quitar la clave"), Row("key", "Cambiar la clave")]
        if service.get("kind") == "models":
            rows.insert(0, Row("models", "Elegir modelos"))
        chosen = await self.pick(name, rows, str(service.get("hint") or ""))
        if chosen == "key":
            if pasted := await self.field(f"Conectar {name}", "Clave de API", secret=True):
                await self.keep_key(pasted, str(service["id"]))
        elif chosen == "remove":
            count = len(service.get("models") or [])
            also = f" y {words.count(count, 'modelo', 'modelos')}" if count else ""
            if await self.pick(
                f"¿Quitar la clave de {name}{also}?", [Row(True, "Quitar"), Row(None, words.CANCEL)]
            ):
                answer = await self.s.ask("DELETE", f"/services/{quote(str(service['id']))}")
                if answer.get("problem") == "in_use":
                    label = safe(str((answer.get("model") or {}).get("label") or ""))
                    self.say(f"{label} está en uso. Para quitarlo, seleccionar otro modelo.")
                elif answer.get("error"):
                    self.refused(answer)
        elif chosen == "models":
            await self._service_models(service)

    async def _service_models(self, service: Mapping[str, Any]) -> None:
        listed = await self.s.ask("GET", f"/services/{quote(str(service['id']))}/models")
        if listed.get("error") or listed.get("ok") is False:
            self.say([("bad", "✕ "), ("", failure_text(listed))])
            return
        rows = []
        for one in listed.get("models") or []:
            price = one.get("price") or {}
            facts = [f"{one['ctx'] / 1000:.0f}k de contexto"] if one.get("ctx") else []
            if price.get("input_per_mtok") is not None and price.get("output_per_mtok") is not None:
                facts.append(
                    f"${price['input_per_mtok']:g} entrada, "
                    f"${price['output_per_mtok']:g} salida por millón"
                )
            rows.append(
                Row(
                    one,
                    safe(str(one.get("label") or one["id"])),
                    " · ".join(facts),
                    "✓" if one.get("entry") else " ",
                )
            )
        chosen = await self.pick(f"Modelos de {safe(str(service.get('name')))}", rows, search=True)
        if chosen is None:
            return
        entry = chosen.get("entry")
        if not entry:
            answer = await self.s.ask(
                "POST", f"/services/{quote(str(service['id']))}/models", {"model": chosen["id"]}
            )
            entry = (answer.get("model") or {}).get("id")
            if not entry:
                self.refused(answer)
                return
        await self._switch(str(entry if isinstance(entry, str) else entry.get("id")))

    async def key_in_message(self, text: str, key: str) -> None:
        """A key typed in a message never reaches the model."""
        whose = await self.s.ask("POST", "/services/detect", {"key": key})
        named = {
            one["id"]: one["name"]
            for one in (await self.s.ask("GET", "/services")).get("services") or []
        }
        name = named.get(whose.get("service"), "")
        left = text.replace(key, "").strip()
        chosen = await self.pick(
            f"El mensaje contiene una clave{f' de {name}' if name else ''}. No se envió.",
            [Row("save", "Guardarla y quitarla del mensaje"), Row("drop", "Solo quitarla")],
        )
        self.s._give_back(left)
        if chosen == "save":
            await self.keep_key(key)

    # MCP

    async def do_mcp(self, _: str) -> None:
        def rows_of(listed: Mapping[str, Any]) -> list[Row]:
            rows = []
            for one in listed.get("connections") or []:
                state = CONNECTION.get(str(one.get("status")), "")
                if one.get("status") == "connected":
                    tools = len(one.get("tools") or [])
                    state += f" · {words.count(tools, 'herramienta', 'herramientas')}"
                elif one.get("needs"):
                    state = f"Falta un valor: {', '.join(map(str, one['needs']))}"
                elif one.get("status") == "failed" and one.get("error"):
                    state += f" · {safe(str(one['error'])).splitlines()[0][:80]}"
                rows.append(
                    Row(one, safe(str(one["name"])), state, "✓" if one.get("enabled") else " ")
                )
            return [
                *rows,
                Row("add", "Agregar…", mark=" "),
                Row("import", "Importar de otras apps…", mark=" "),
            ]

        async def fresh() -> list[Row]:
            return rows_of(await self.s.ask("GET", "/connections"))

        removed: list[str] = []

        async def remove(row: Row | None) -> list[Row] | None:
            if row is None or not isinstance(row.value, Mapping):
                return None
            answer = await self.s.ask("DELETE", f"/connections/{quote(row.value['name'])}")
            if not answer.get("error"):
                removed.append(row.value["name"])
                menu.note = f"Servidor {row.label} eliminado. Ctrl+Z deshacer"
            return await fresh()

        async def undo(_: Row | None) -> list[Row] | None:
            if removed:
                answer = await self.s.ask(
                    "POST", f"/connections/{quote(removed.pop())}/restore", {}
                )
                menu.note = "Ya no se puede deshacer" if answer.get("error") else ""
            return await fresh()

        async def retry(row: Row | None) -> list[Row] | None:
            if row is not None and isinstance(row.value, Mapping):
                await self.s.ask("POST", f"/connections/{quote(row.value['name'])}/retry", {})
            return await fresh()

        menu = Menu(
            "Servidores MCP",
            await fresh(),
            ["Los cambios se aplican sin reiniciar."],
            keys={
                "delete": ("quitar", remove),
                "c-z": ("", undo),
                "c-r": ("reintentar", retry),
            },
        )
        while True:
            # The states move while the list is open: a server takes seconds to start.
            watching = asyncio.ensure_future(self._watch(menu, fresh))
            try:
                chosen = await self.s.screen.choose(menu)
            finally:
                watching.cancel()
            if chosen is None:
                return
            if chosen == "add":
                await self._add_server()
            elif chosen == "import":
                await self._import_servers()
            elif chosen.get("status") == "login":
                answer = await self.s.ask("POST", f"/connections/{quote(chosen['name'])}/login", {})
                if answer.get("url"):
                    self.say(
                        f"Iniciar sesión en {chosen['name']}:", [("link", safe(str(answer["url"])))]
                    )
                else:
                    self.refused(answer)
                return
            else:
                await self.s.ask(
                    "PUT",
                    f"/connections/{quote(chosen['name'])}",
                    {"enabled": not chosen.get("enabled")},
                )
            menu.rows = await fresh()

    async def _watch(self, menu: Menu, fresh: Any) -> None:
        while True:
            await asyncio.sleep(1.0)
            if self.s.screen.menu is menu:
                menu.rows = await fresh()
                self.s.screen.redraw()

    async def _add_server(self) -> None:
        command = await self.field(
            "Agregar un servidor MCP",
            "Comando, dirección o JSON",
            "Un comando ejecuta un programa en este equipo.",
        )
        if not command:
            return
        found = await self.s.ask("POST", "/connections/read", {"command": command})
        servers = found.get("servers") or []
        answer = found
        for server in servers:
            name = str(server.get("given") or "")
            if len(servers) == 1:
                runs = safe(str(server.get("command") or ""))
                name = await self.field(
                    "Agregar un servidor MCP", "Nombre", runs, value=str(server.get("name") or "")
                )
                if not name:
                    return
            answer = await self.s.ask("POST", "/connections", {"name": name, "command": command})
            if answer.get("status") == 400:
                break
        if answer.get("status") == 400:
            self.say(
                [
                    ("bad", "✕ "),
                    ("", CONNECTION_REFUSED.get(str(answer.get("code")), "No se pudo agregar")),
                ]
            )

    async def _import_servers(self) -> None:
        found = [
            one
            for one in (
                await self.s.ask("GET", f"/connections/import?session={quote(self.s.id)}")
            ).get("found")
            or []
            if not one.get("taken")
        ]
        if not found:
            self.say("No hay servidores en otras apps.")
            return
        rows = [
            Row(
                one["key"],
                safe(str(one["name"])),
                safe(f"{one.get('source')} · {one.get('command')}"),
            )
            for one in found
        ]
        rows.append(Row("", "Todos"))
        chosen = await self.pick(
            "Importar servidores MCP", rows, "Se copian desactivados, con las claves que tengan."
        )
        if chosen is not None:
            keys = [chosen] if chosen else [one["key"] for one in found]
            answer = await self.s.ask(
                "POST", "/connections/import", {"keys": keys, "session": self.s.id}
            )
            if answer.get("error"):
                self.refused(answer)

    # -- the rest -------------------------------------------------------------------------------

    async def do_doctor(self, _: str) -> None:
        state, services, servers, components, changes = await asyncio.gather(
            self.s.ask("GET", "/settings/welcome"),
            self.s.ask("GET", "/services"),
            self.s.ask("GET", "/connections"),
            self.s.ask("GET", "/components"),
            self.s.mine("GET", "/changes"),
        )

        def add(ok: bool | None, name: str, text: str) -> None:
            mark = [("good", "✓ ")] if ok else [("quiet", "○ ")] if ok is None else [("bad", "✕ ")]
            self.say([*mark, ("", f"{name:<8}"), ("quiet", text)])

        self.say([], [("strong", "Revisión")])
        model = state.get("model")
        if model:
            add(
                bool(state.get("working")),
                "Modelo",
                safe(str(model.get("label")))
                + ("" if state.get("working") else ": le falta su clave o su instalación"),
            )
        else:
            add(False, "Modelo", "Ninguno. /connect agrega uno.")
        held = [
            safe(str(one["name"])) for one in services.get("services") or [] if one.get("connected")
        ]
        add(True if held else None, "Claves", ", ".join(held) or "Ninguna")
        every = servers.get("connections") or []
        wrong = [safe(str(one["name"])) for one in every if one.get("status") == "failed"]
        if every:
            add(
                not wrong,
                "MCP",
                f"Con problema: {', '.join(wrong)}" if wrong else f"{len(every)} en total",
            )
        for one in components.get("components") or []:
            if one.get("state") == "failed":
                add(False, safe(str(one.get("name"))), " No se pudo instalar o iniciar")
        add(
            None if changes.get("error") else True,
            "Git",
            "Esta carpeta no es un repositorio de git."
            if changes.get("error")
            else "Repositorio encontrado",
        )

    async def do_help(self, _: str) -> None:
        self.say([], [("strong", "Comandos")])
        for command in words.COMMANDS:
            name = f"/{command.name}{f' {command.argument}' if command.argument else ''}"
            self.say([("", f"  {name:<22}"), ("quiet", command.text)])
        self.say([], [("strong", "Teclas")])
        for key, text in words.SHORTCUTS:
            self.say([("", f"  {key:<28}"), ("quiet", text)])
