"""APP ONLY. Routes for the three roles (`loop.crew`) and the model of each place
(`config.roles`).

``GET /roles``: ``{"places": [{"place", "model": {...}|null, "chosen": id|"", "problem"}],
"returns": n}``: which model takes each place now, and whether the person chose it or it is
the one served. ``PUT /roles {"place", "model"}``: choose; "" goes back to the served one.
400 ``{"error"}`` for a place or a model that does not exist or cannot take it.

``POST /sessions/{id}/audit``: `/audit`, the Verifier on what is not committed. The verdict
arrives as an ``audit`` event; ``{"audited": false}`` when there is nothing. 409 while
anything runs in the session.

``POST /sessions/{id}/commit {"message"}``: commit the files the Verifier approved and
nothing else. ``{"ok": true, "commit"}`` or ``{"ok": false, "problem", "log"}``: ``problem`` is
``not_approved``, ``changed`` (a file is not what was audited) or ``git``.

``POST /sessions/{id}/mode {"mode"}``: `/research` and `/build`, how the next turn starts.

``POST /sessions/{id}/goal {"returns"}``: how many times the next turn's work may come back
from the Verifier (`/goal`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from cogito.errors import ConfigError
from cogito.loop.state import Phase, RunState


class PlacesLike(Protocol):
    def view(self) -> Mapping[str, Any]: ...

    def assign(self, place: str, model: str) -> Mapping[str, Any]: ...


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

    @app.put("/roles")
    async def put_role(request: Request) -> JSONResponse:
        body = await asked(request)
        place, model = body.get("place"), body.get("model")
        if not isinstance(place, str) or not isinstance(model, str) or len(model) > 300:
            return JSONResponse(status_code=400, content={"error": "place and model required"})
        try:
            answer = await asyncio.to_thread(places.assign, place, model.strip())
        except ConfigError as exc:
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

    @app.post("/sessions/{session_id}/goal")
    async def post_goal(session_id: str, request: Request) -> JSONResponse:
        returns = (await asked(request)).get("returns")
        if not isinstance(returns, int) or isinstance(returns, bool) or not 0 <= returns <= 50:
            return JSONResponse(status_code=400, content={"error": "returns: 0 to 50"})
        crew_of(session_id).set_goal(returns)
        return JSONResponse(content={"returns": returns})
