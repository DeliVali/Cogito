"""APP ONLY. Routes for the three roles (`loop.crew`) and the model of each place
(`config.roles`).

``GET /roles``: ``{"places": [{"place", "model": {...}|null, "chosen": id|"", "problem"}],
"returns": n}``: which model takes each place now, and whether the person chose it or it is
the one served. ``PUT /roles {"place", "model"}``: choose; "" goes back to the served one.
400 ``{"error"}`` for a place or a model that does not exist or cannot take it.

``GET /roles/media/{image|video|model3d|audio}``: what can take those places, ``{"models": [{"id",
"label", "price"}]}`` or ``{"error"}``: the lists of the
services connected for them, and the local server when it answers. A place whose model has to
be downloaded first says so in ``install``, ``{"id", "size_bytes"}`` (`GET /components`).

``GET /roles/voice``: what the voice model in place lets one choose, ``{"voices", "speed",
"languages", "chosen", "at", "price", "talk", "listening"}``; ``PUT`` the same path with
``{"voice", "speed"}`` keeps the choice, with ``{"talk"}`` whether the model may talk to the
person and hear them (``listening``: what that still has to download, ``{"id", "size_bytes"}``),
and ``POST /roles/voice/sample`` with them says a short phrase in Spanish,
``{"audio" (base64), "mime"}``. That one is charged: ``price`` is what the window shows first.

``POST /sessions/{id}/audit``: `/audit`, the Verifier on what is not committed. The verdict
arrives as an ``audit`` event; ``{"audited": false}`` when there is nothing. 409 while
anything runs in the session.

``POST /sessions/{id}/commit {"message"}``: commit the files the Verifier approved and
nothing else. ``{"ok": true, "commit"}`` or ``{"ok": false, "problem", "log"}``: ``problem`` is
``not_approved``, ``changed`` (a file is not what was audited) or ``git``.

``POST /sessions/{id}/mode {"mode"}``: `/research` and `/build`, how the next turn starts.

``POST /sessions/{id}/generated/{call_id}/stop``: «Detener» on what `generate` is making; only
that one. ``{"stopped": false}`` when it had ended.

``POST /sessions/{id}/generated/{call_id}/again``: «Regenerar», the same order once more, beside
the file it made. The button shows the price. It arrives as ``generation`` events whose
``after`` is the first card; 409 while a turn runs, 404 for one made before the app opened.

``POST /sessions/{id}/warm``: the person started to write; what only a turn uses is loaded now.

``POST /sessions/{id}/goal {"returns"}``: how many times the next turn's work may come back
from the Verifier (`/goal`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from cogito.config.roles import MAKING
from cogito.errors import CogitoError
from cogito.ids import new_id
from cogito.loop.state import Phase, RunState


class PlacesLike(Protocol):
    def view(self) -> Mapping[str, Any]: ...

    def assign(self, place: str, model: str) -> Mapping[str, Any]: ...

    def media(self, kind: str) -> Mapping[str, Any]: ...

    def voices(self) -> Mapping[str, Any]: ...

    def choose_voice(self, name: str, speed: float) -> Mapping[str, Any]: ...

    def let_talk(self, on: bool) -> Mapping[str, Any]: ...

    def sample(self, name: str, speed: float) -> Mapping[str, Any]: ...


def register(
    app: FastAPI,
    *,
    authorized: Callable[[Request], bool],
    places: PlacesLike,
    claim: Callable[[str], tuple[Any, Any, Any]],
    release: Callable[[str], None],
    cancel_of: Callable[[str], Any],
    engine_of: Callable[[str], Any],
    changed: Callable[[], None],
) -> None:
    async def asked(request: Request, *, body: bool = True) -> dict[str, Any]:
        if not authorized(request):
            raise HTTPException(status_code=401, detail="missing or wrong token")
        if not body:
            return {}
        try:
            sent = await request.json()
        except Exception:
            sent = None
        if not isinstance(sent, dict):
            raise HTTPException(status_code=400, detail="a JSON object is required")
        return sent

    def crew_of(session_id: str) -> Any:
        crew = getattr(engine_of(session_id), "crew", None)
        if crew is None:
            raise HTTPException(status_code=404, detail="no such session")
        return crew

    @app.get("/roles")
    async def get_roles(request: Request) -> JSONResponse:
        await asked(request, body=False)
        return JSONResponse(content=dict(await asyncio.to_thread(places.view)))

    @app.get("/roles/media/{kind}")
    async def get_media(kind: str, request: Request) -> JSONResponse:
        await asked(request, body=False)
        if kind not in MAKING:
            return JSONResponse(status_code=404, content={"error": f"one of {', '.join(MAKING)}"})
        return JSONResponse(content=dict(await asyncio.to_thread(places.media, kind)))

    @app.get("/roles/voice")
    async def get_voice(request: Request) -> JSONResponse:
        await asked(request, body=False)
        return JSONResponse(content=dict(await asyncio.to_thread(places.voices)))

    @app.put("/roles/voice")
    async def put_voice(request: Request) -> JSONResponse:
        body = await asked(request)
        if isinstance(body.get("talk"), bool):
            answer = await asyncio.to_thread(places.let_talk, body["talk"])
        else:
            answer = await asyncio.to_thread(places.choose_voice, *_voice(body))
        await asyncio.to_thread(changed)
        return JSONResponse(content=dict(answer))

    @app.post("/roles/voice/sample")
    async def post_sample(request: Request) -> JSONResponse:
        name, speed = _voice(await asked(request))
        return JSONResponse(content=dict(await asyncio.to_thread(places.sample, name, speed)))

    @app.put("/roles")
    async def put_role(request: Request) -> JSONResponse:
        body = await asked(request)
        place, model = body.get("place"), body.get("model")
        if not isinstance(place, str) or not isinstance(model, str) or len(model) > 300:
            return JSONResponse(status_code=400, content={"error": "place and model required"})
        try:
            answer = await asyncio.to_thread(places.assign, place, model.strip())
        except CogitoError as exc:
            return JSONResponse(status_code=400, content={"error": str(exc)})
        await asyncio.to_thread(changed)
        return JSONResponse(content=dict(answer))

    @app.post("/sessions/{session_id}/audit")
    async def post_audit(session_id: str, request: Request) -> JSONResponse:
        await asked(request, body=False)
        crew_of(session_id)
        response, engine, channel = claim(session_id)
        if response is not None:
            return response
        cancel = cancel_of(session_id)
        cancel.reset()
        try:
            verdict = await asyncio.to_thread(engine.audit, RunState(cancel=cancel))
        except Exception as exc:  # noqa: BLE001 - the model could not be reached
            return JSONResponse(status_code=502, content={"error": str(exc)[:500]})
        finally:
            release(session_id)
            channel.emit({"type": "phase", "phase": Phase.DONE.value})
        return JSONResponse(content={"audited": verdict is not None})

    @app.post("/sessions/{session_id}/generated/{call_id}/stop")
    async def post_stop_making(session_id: str, call_id: str, request: Request) -> JSONResponse:
        await asked(request, body=False)
        crew_of(session_id)
        maker = engine_of(session_id).maker
        return JSONResponse(content={"stopped": maker is not None and maker.stop(call_id)})

    @app.post("/sessions/{session_id}/generated/{call_id}/again")
    async def post_make_again(session_id: str, call_id: str, request: Request) -> JSONResponse:
        await asked(request, body=False)
        crew_of(session_id)
        maker = engine_of(session_id).maker
        if maker is None or not maker.remembers(call_id):
            return JSONResponse(status_code=404, content={"error": "not remembered"})
        response, held, _ = claim(session_id)
        if response is not None:
            return response
        try:
            made = await asyncio.to_thread(maker.again, call_id, new_id())
            if made is None or made.is_error:
                said = made.content if made is not None else ""
                return JSONResponse(content={"ok": False, "log": said[:500]})
            facts = made.metadata
            await asyncio.to_thread(held.note_made, {
                "files": facts["saved"], "place": facts["place"], "model": facts["label"],
                "price": facts["price"], "asked": facts["asked"],
            })
        finally:
            release(session_id)
        return JSONResponse(content={"ok": True})

    @app.post("/sessions/{session_id}/commit")
    async def post_commit(session_id: str, request: Request) -> JSONResponse:
        message = (await asked(request)).get("message")
        if not isinstance(message, str) or not message.strip() or len(message) > 5000:
            return JSONResponse(status_code=400, content={"error": "a message is required"})
        crew = crew_of(session_id)
        response, _, _ = claim(session_id)
        if response is not None:
            return response
        try:
            answer = await asyncio.to_thread(crew.commit, message.strip())
        finally:
            release(session_id)
        return JSONResponse(content=answer)

    @app.post("/sessions/{session_id}/mode")
    async def post_mode(session_id: str, request: Request) -> JSONResponse:
        mode = (await asked(request)).get("mode")
        if mode not in ("research", "build", ""):
            return JSONResponse(status_code=400, content={"error": "research, build or empty"})
        crew_of(session_id).ask_mode(mode)
        return JSONResponse(content={"mode": mode})

    @app.post("/sessions/{session_id}/warm")
    async def post_warm(session_id: str, request: Request) -> JSONResponse:
        await asked(request, body=False)
        crew_of(session_id).warm()
        return JSONResponse(content={"ok": True})

    @app.post("/sessions/{session_id}/goal")
    async def post_goal(session_id: str, request: Request) -> JSONResponse:
        returns = (await asked(request)).get("returns")
        if not isinstance(returns, int) or isinstance(returns, bool) or not 0 <= returns <= 50:
            return JSONResponse(status_code=400, content={"error": "returns: 0 to 50"})
        crew_of(session_id).set_goal(returns)
        return JSONResponse(content={"returns": returns})


def _voice(body: Mapping[str, Any]) -> tuple[str, float]:
    name, speed = body.get("voice"), body.get("speed")
    good = isinstance(speed, int | float) and not isinstance(speed, bool) and 0.1 <= speed <= 5
    return (name[:200] if isinstance(name, str) else ""), float(speed) if good else 1.0
