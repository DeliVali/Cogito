"""``cogito -p``: one message, its answer, and out. The answer goes to stdout and everything
else to stderr, so ``cogito -p "..." > file`` and a pipe hold only what was asked for.

With nobody to ask, what needs permission is refused, and said, unless ``--auto``.
"""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from cogito.config.services import find_key

from . import link, words
from .complete import attached
from .markdown import safe
from .thread import Thread

OK, FAILED, USAGE, INTERRUPTED = 0, 1, 2, 130
#: How long the last words and the changes may take after the turn's end.
_LAST_SECONDS = 5.0


def run(
    core: link.Core,
    root: Path,
    text: str,
    *,
    model: str = "",
    conversation: str | None = "new",
    wanted: str = "",
    output: str = "text",
    auto: bool = False,
    plan: bool = False,
    thinking: str = "",
) -> int:
    def tell(line: str) -> None:
        sys.stderr.write(f"{line}\n")
        sys.stderr.flush()

    if find_key(text):
        tell("El mensaje contiene una clave. No se envió.")
        return USAGE
    try:
        core.start(model)
    except (link.CoreFailed, OSError) as exc:
        tell("Cogito no pudo iniciar")
        tell(safe(getattr(exc, "tail", "") or str(exc)))
        return FAILED
    threading.Thread(target=link.start_store, daemon=True).start()
    if wanted:
        listed = core.call(
            "GET", f"/projects/conversations?{urlencode({'project_root': str(root)})}"
        )
        found = [
            one["id"]
            for one in listed.get("conversations") or []
            if one.get("id") == wanted
            or words.plain(wanted) in words.plain(str(one.get("title") or ""))
        ]
        if len(found) != 1:
            tell(
                "No se encontró la sesión" if not found else "Varias sesiones coinciden; usar su id"
            )
            return USAGE
        conversation = found[0]
    body: dict[str, Any] = {"project_root": str(root)}
    if conversation is not None:
        body["conversation"] = conversation
    opened = core.call("POST", "/sessions", body)
    session = opened.get("id")
    if not session:
        error = str(opened.get("error") or "No se pudo abrir el proyecto")
        known = {
            "no model": "Falta un modelo. Agregarlo con /connect en cogito.",
            "conversation in use elsewhere": words.HELD,
        }
        tell(known.get(error) or safe(error))
        return FAILED
    if conversation is None and not opened.get("title"):
        listed = core.call(
            "GET", f"/projects/conversations?{urlencode({'project_root': str(root)})}"
        )
        if any(one.get("messages") for one in listed.get("conversations") or []):
            # A script that continues must not be answered without what came before.
            tell(words.HELD)
            return FAILED
    here = f"/sessions/{quote(str(session))}"
    heard: queue.Queue[Mapping[str, Any] | None] = queue.Queue()
    threading.Thread(
        target=core.events, args=(str(session), heard.put, lambda: heard.put(None)), daemon=True
    ).start()
    for name, on in (("auto", auto), ("plan", plan)):
        if on:
            core.call("POST", f"{here}/{name}", {"on": True})
    message: dict[str, Any] = {"text": text}
    if files := [{"path": str(path)} for path in attached(text, root)]:
        message["attachments"] = files
    if thinking:
        message["thinking"] = thinking
    thread = Thread(width=100)
    thread.start()
    started = time.monotonic()
    answer = core.call("POST", f"{here}/turns", message)
    if answer.get("error"):
        reason = answer.get("reason") or answer["error"]
        tell(f"✕ {safe(str(reason))}")
        return FAILED
    changed: list[str] = []
    stopping = False
    while True:
        try:
            event = heard.get(timeout=0.5 if not thread.ended else _LAST_SECONDS)
        except queue.Empty:
            if thread.ended:
                break
            continue
        except KeyboardInterrupt:
            if stopping:
                return INTERRUPTED
            stopping = True
            core.call("POST", f"{here}/interrupt", {})
            continue
        if event is None:
            tell("Cogito se cerró")
            tell(safe(core.tail()))
            return FAILED
        if output == "stream-json":
            sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        kind = event.get("type")
        if kind == "turn_changes":
            changed = [str(one.get("path")) for one in event.get("files") or []]
        lines = thread.handle(event)
        if kind not in ("text_delta", "assistant_text", "turn_complete", "error"):
            for line in lines:
                if words_of := "".join(part for _, part in line):
                    tell(words_of)
        while thread.questions:
            question = thread.questions.pop(0)
            if auto and question.kind == "permission":
                decision = question.choices[0][0]
                core.call(
                    "POST", f"{here}/permissions/{quote(question.id)}", {"decision": decision}
                )
                continue
            tell(f"✕ Sin permiso: {question.title} {question.what}. Con --auto se permite.")
            if question.kind == "approval":
                core.call("POST", f"{here}/approvals/{quote(question.id)}", {"allowed": False})
            elif question.kind == "permission":
                core.call("POST", f"{here}/permissions/{quote(question.id)}", {"decision": "deny"})
            else:
                core.call("POST", f"{here}/budget/{quote(question.id)}", {"decision": "stop"})
        if thread.ended:
            if kind == "error":
                tell("".join(part for line in lines for _, part in line))
            break
    if thread.ended == "provider_failure":
        for line in thread.failed(thread.failure or {})[:2]:
            tell("".join(part for _, part in line))
    good = thread.ended == "end_turn"
    if output == "text":
        if thread.final_text:
            sys.stdout.write(thread.final_text.rstrip("\n") + "\n")
        elif not good and thread.ended != "provider_failure":
            tell(words.STOPS.get(thread.ended, words.STOPPED))
    elif output == "json":
        sys.stdout.write(
            json.dumps(
                {
                    "result": thread.final_text,
                    "stop_reason": thread.ended,
                    "ok": good,
                    "session": opened.get("conversation"),
                    "model": core.model,
                    "files": changed,
                    "duration_ms": round(1000 * (time.monotonic() - started)),
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    sys.stdout.flush()
    return OK if good else INTERRUPTED if stopping else FAILED
