"""Routes for the window's «Artefactos»: the pages the model published (app only, design
2026-12-01). The session's engine holds its gallery (cli.py's ``EngineSession.gallery``, a
`tools.gallery.store.PageStore` there, `GalleryLike` here); the core holds one share service
(`tools.gallery.share.ShareService`, `SharesLike`). This module checks shapes and runs the
blocking parts off the event loop. Every route needs the bearer token; an unknown session
is ``404 {"error": "session not found"}``, and a page id that is not ten lowercase letters
and digits, or that names no page, ``404 {"error": "page not found"}``.

- ``GET /sessions/{id}/pages`` -> ``{"available": bool, "pages": [Summary]}``, newest
  ``updated`` first, where ``Summary`` is ``{"id", "title", "kind", "version", "versions",
  "created", "updated", "bytes", "files", "shared": null | {"url"}}``.
- ``GET /sessions/{id}/pages/{page}`` -> the page and every version's files. 409 without a
  gallery.
- ``GET``/``HEAD /sessions/{id}/pages/{page}/files/{ver}[/{path}]``: a file of version
  ``ver`` (``latest`` or a number), the entry without a path, with its recorded type, its
  digest as ``ETag`` (``If-None-Match`` -> 304) and the page policy. A version by number
  never changes, so it is cached for a year.
- ``DELETE /sessions/{id}/pages/{page}`` -> ``{"status": "trashed"}``: its share stops and
  its folder goes to the system trash (409 ``trash_unavailable`` when the trash refuses).
- ``GET /sessions/{id}/pages/{page}/export[?version=N]`` -> one self-contained HTML file;
  ``413 {"error": "too_large"}`` when it would pass the export's bound (64 MiB).
- ``POST``/``DELETE /sessions/{id}/pages/{page}/share``: share on the local network
  (``{"url", "address", "port", "qr": {"size", "bits"}}``), or stop. With ``{"scope":
  "internet", "version": n, "hours": 1 | 24, "scripts": bool, "snapshot": id}`` the POST
  shares that version over the internet, with no script unless ``scripts`` (default false),
  and answers ``Public``, ``{"url", "qr", "expires", "version", "views", "scripts",
  "ready"}``; ``ready`` is false while Cloudflare has not yet been seen answering the link.
  ``snapshot`` is the check's: when the files are no longer the ones checked it answers 409
  ``{"error": "changed", "check": Check}`` with the check of what is there now. Else 409
  ``password_field``, ``preconnect``, ``tunnel_missing``, ``too_many``,
  ``unknown_version``, ``unavailable``, ``computer_active`` or ``{"error":
  "scripts_refused", "reasons"}``, 502 ``{"error": "tunnel_failed", "detail"}`` (with
  ``"reason"`` when the tunnel named one the window knows, e.g. ``rate_limited``), 400
  ``bad_request`` for any other body. ``DELETE ...?scope=internet`` stops the internet
  share.
- ``GET /sessions/{id}/pages/{page}/share/internet`` -> ``Check``, the check before an
  internet share: ``{"version", "title", "files", "bytes", "blocked", "warnings",
  "scripts", "script_risks", "cdn_blocked", "snapshot", "tunnel": {"installed",
  "available", "size", "declined"}, "active": null | Public}``.
- ``PUT /sessions/{id}/pages/{page}/share/internet`` ``{"version": n, "snapshot": id,
  "acknowledged": bool}`` -> ``Public``: the same link, a new version, checked as a first
  share. The snapshot is the person's acknowledgement of the check's warnings
  (``acknowledged`` is accepted only beside it). 409 ``{"error": "changed", "check"}``,
  ``not_shared``, ``unknown_version``, ``password_field``, ``preconnect``,
  ``computer_active``, ``{"error": "scripts_refused", "reasons"}`` or ``{"error":
  "needs_ack", "warnings"}``.
- ``DELETE /shares/internet`` -> ``{"status": "stopped", "count": n}``: every internet
  share of the core ends.
- ``DELETE /shares?project_root=<abs>`` -> ``{"status": "stopped", "lan": n, "internet":
  m}``: every share of that project ends, on the local network and over the internet (the
  window left the project; one core serves every project it opens). 400 ``bad_request``
  without an absolute path. The folder need not exist any more.

Summaries and the detail carry ``"public": null | Public`` beside ``"shared"``. The
internet routes are the window's alone: the model, a tool or a page never reaches them
(design cogito-lab research/2026-12-01-artifacts/TUNNEL.md). While the model's ``computer``
tool holds the desktop, starting or updating an internet share answers 409
``computer_active``: the model could otherwise click the window's own button.

`chat`, and so every benchmark task, has no gallery, so nothing here changes a request.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from cogito.errors import CogitoError

#: A page id; the store and the desktop hold the same pattern.
PAGE_ID = re.compile(r"^[a-z0-9]{10}$")
_VERSION = re.compile(r"^[1-9][0-9]{0,8}$")
#: A check's snapshot: the sha256 of the files it read.
_SNAPSHOT = re.compile(r"^[0-9a-f]{64}$")
#: The policy every page file is served with: `tools.gallery.refs.PAGE_CSP`, which this
#: layer may not import (a lab test holds the two equal).
PAGE_CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline' 'unsafe-eval' blob: "
    "https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://unpkg.com "
    "https://cdn.tailwindcss.com https://code.jquery.com; style-src 'self' 'unsafe-inline' "
    "https://fonts.googleapis.com https://cdnjs.cloudflare.com https://cdn.jsdelivr.net "
    "https://unpkg.com; font-src 'self' data: https://fonts.gstatic.com "
    "https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://unpkg.com; img-src 'self' "
    "data: blob:; media-src 'self' data: blob:; connect-src 'self'; worker-src 'self' blob:; "
    "frame-src 'self' blob: data:; child-src 'self' blob:; form-action 'none'; base-uri "
    "'self'; object-src 'none'; frame-ancestors 'self'"
)


class PageFileLike(Protocol):
    path: str
    type: str
    sha256: str
    size: int
    data: bytes | None


class GalleryLike(Protocol):
    project_root: Path

    def summaries(self) -> list[dict[str, Any]]: ...

    def detail(self, page_id: str) -> dict[str, Any] | None: ...

    def serve(
        self, page_id: str, n: int | None, path: str | None, *, body: bool = True
    ) -> PageFileLike | None: ...

    def export(self, page_id: str, n: int | None = None) -> tuple[str, bytes] | None: ...

    def delete(self, page_id: str) -> bool | None: ...


class SharesLike(Protocol):
    """The local network share. A share service that also shares over the internet has
    `PublicSharesLike`'s methods; the routes look for them and answer 409 ``unavailable``
    without them."""

    def start(self, project_root: Path, page_id: str) -> dict[str, Any]: ...

    def stop(self, project_root: Path, page_id: str) -> None: ...

    def url(self, project_root: Path, page_id: str) -> str | None: ...


class PublicSharesLike(SharesLike, Protocol):
    def check_public(
        self, project_root: Path, page_id: str, version: int | None = None
    ) -> dict[str, Any]: ...

    def start_public(
        self, project_root: Path, page_id: str, *, version: int, hours: int,
        scripts: bool = False, snapshot: str | None = None,
    ) -> dict[str, Any]: ...

    def update_public(
        self, project_root: Path, page_id: str, version: int, *, snapshot: str | None = None,
        acknowledged: bool = False,
    ) -> dict[str, Any]: ...

    def stop_public(self, project_root: Path, page_id: str) -> None: ...

    def stop_all_public(self) -> int: ...

    def stop_project(self, project_root: Path) -> dict[str, int]: ...

    def public(self, project_root: Path, page_id: str) -> dict[str, Any] | None: ...


#: ``{"installed", "available", "size", "declined"}`` for the tunnel program (cli.py builds it
#: from the component service).
TunnelStatus = Callable[[], "dict[str, Any]"]
_NO_TUNNEL = {"installed": False, "available": False, "size": None, "declined": False}
#: How long an internet share may last.
_HOURS = (1, 24)
#: Errors an internet share answers with 409, by kind.
_CONFLICTS = frozenset(
    {"password_field", "preconnect", "tunnel_missing", "too_many", "unknown_version",
     "unavailable", "not_shared"}
)


#: ``(found, gallery)`` for a session id: ``found`` False for no such session, ``gallery``
#: None for a session without one.
GalleryFor = Callable[[str], "tuple[bool, GalleryLike | None]"]

#: What every page file carries; the share server sends the same.
_NOSNIFF = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message})


def _snapshot(value: Any) -> str | None:
    return value if isinstance(value, str) and _SNAPSHOT.match(value) else None


def _version_number(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


async def _options(request: Request) -> dict[str, Any] | None:
    """The request's JSON object, ``{}`` without a body, None when it is not one."""
    raw = await request.body()
    if not raw.strip():
        return {}
    try:
        options = json.loads(raw)
    except ValueError:
        return None
    return options if isinstance(options, dict) else None


def _public_error(exc: CogitoError) -> JSONResponse | None:
    if exc.kind in _CONFLICTS:
        return _error(409, exc.kind)
    if exc.kind == "scripts_refused":
        reasons = [str(reason) for reason in getattr(exc, "reasons", [])]
        return JSONResponse(status_code=409, content={"error": exc.kind, "reasons": reasons})
    if exc.kind == "needs_ack":
        warnings = list(getattr(exc, "warnings", []))
        return JSONResponse(status_code=409, content={"error": exc.kind, "warnings": warnings})
    if exc.kind == "tunnel_failed":
        detail = getattr(exc, "detail", None) or str(exc)
        reason = getattr(exc, "reason", "")
        content = {"error": "tunnel_failed", "detail": str(detail)}
        # Only the reasons the window knows; anything else is a plain failure.
        if reason in ("rate_limited", "exited", "timeout", "start_failed", "bad_hostname"):
            content["reason"] = reason
        return JSONResponse(status_code=502, content=content)
    if exc.kind == "bind_failed":
        return _error(500, "bind_failed")
    return None


def _etags(header: str | None) -> set[str]:
    if not header:
        return set()
    return {tag.strip().removeprefix("W/") for tag in header.split(",") if tag.strip()}


def register(
    app: FastAPI,
    *,
    authorized: Callable[[Request], bool],
    gallery_for: GalleryFor,
    shares: SharesLike | None = None,
    tunnel_status: TunnelStatus | None = None,
    desktop_control_active: Callable[[], bool] = lambda: False,
) -> None:
    """Wire the gallery routes. ``gallery_for`` maps a session id to its gallery; ``shares``
    is the core's share service, None where there is none; ``tunnel_status`` says whether
    the tunnel program is installed; ``desktop_control_active`` whether the model's
    ``computer`` tool holds the desktop now."""

    def controlled() -> bool:
        try:
            return bool(desktop_control_active())
        except Exception:  # unknown counts as held: never share while unsure
            return True

    def internet(name: str) -> Callable[..., Any] | None:
        return getattr(shares, name, None) if shares is not None else None

    def check(request: Request) -> None:
        if not authorized(request):
            raise HTTPException(status_code=401, detail="missing or wrong token")

    def find(session_id: str, page_id: str | None = None) -> tuple[Any, JSONResponse | None]:
        found, gallery = gallery_for(session_id)
        if not found:
            return None, _error(404, "session not found")
        if page_id is not None and not PAGE_ID.match(page_id):
            return None, _error(404, "page not found")
        if gallery is None:
            return None, _error(409, "gallery not available")
        return gallery, None

    def shared(gallery: Any, page_id: str) -> dict[str, str] | None:
        if shares is None:
            return None
        url = shares.url(gallery.project_root, page_id)
        return {"url": url} if url else None

    def public(gallery: Any, page_id: str) -> dict[str, Any] | None:
        live = internet("public")
        return live(gallery.project_root, page_id) if live is not None else None

    async def full_check(gallery: Any, page_id: str, checked: dict[str, Any]) -> dict[str, Any]:
        """A share service's check with the tunnel's state and the live share."""
        status = dict(_NO_TUNNEL)
        if tunnel_status is not None:
            status.update(await asyncio.to_thread(tunnel_status))
        status["declined"] = bool(status.get("declined"))
        active = await asyncio.to_thread(public, gallery, page_id)
        return {**checked, "tunnel": status, "active": active}

    async def refused(gallery: Any, page_id: str, exc: CogitoError) -> JSONResponse:
        if exc.kind == "changed":
            check = await full_check(gallery, page_id, dict(getattr(exc, "check", {})))
            return JSONResponse(status_code=409, content={"error": "changed", "check": check})
        mapped = _public_error(exc)
        if mapped is None:
            raise exc
        return mapped

    @app.get("/sessions/{session_id}/pages")
    async def list_pages(session_id: str, request: Request) -> JSONResponse:
        check(request)
        found, gallery = gallery_for(session_id)
        if not found:
            return _error(404, "session not found")
        if gallery is None:
            return JSONResponse({"available": False, "pages": []})
        pages = await asyncio.to_thread(gallery.summaries)
        for page in pages:
            page["shared"] = shared(gallery, page["id"])
            page["public"] = public(gallery, page["id"])
        return JSONResponse({"available": True, "pages": pages})

    @app.get("/sessions/{session_id}/pages/{page_id}")
    async def get_page(session_id: str, page_id: str, request: Request) -> JSONResponse:
        check(request)
        gallery, missing = find(session_id, page_id)
        if missing is not None:
            return missing
        detail = await asyncio.to_thread(gallery.detail, page_id)
        if detail is None:
            return _error(404, "page not found")
        return JSONResponse(
            {**detail, "shared": shared(gallery, page_id), "public": public(gallery, page_id)}
        )

    async def page_file(
        session_id: str, page_id: str, version: str, path: str | None, request: Request
    ) -> Response:
        check(request)
        gallery, missing = find(session_id, page_id)
        if missing is not None:
            return missing
        if version == "latest":
            number = None
        elif _VERSION.match(version):
            number = int(version)
        else:
            return _error(404, "page not found")
        head = request.method == "HEAD"
        tags = _etags(request.headers.get("if-none-match"))
        # The bytes are read in the same pass unless the answer may be a 304 or a HEAD.
        found = await asyncio.to_thread(
            gallery.serve, page_id, number, path, body=not head and not tags
        )
        if found is None:
            return _error(404, "page not found")
        etag = f'"{found.sha256}"'
        headers = {
            "ETag": etag,
            "Cache-Control": (
                "no-cache" if number is None else "public, max-age=31536000, immutable"
            ),
            "Content-Security-Policy": PAGE_CSP,
            **_NOSNIFF,
        }
        if etag in tags or "*" in tags:
            return Response(status_code=304, headers=headers)
        if head:
            return Response(
                content=b"",
                headers={**headers, "Content-Length": str(found.size)},
                media_type=found.type,
            )
        full = found
        if full.data is None:
            full = await asyncio.to_thread(gallery.serve, page_id, number, path, body=True)
        if full is None or full.data is None:
            return _error(404, "page not found")
        headers["ETag"] = f'"{full.sha256}"'
        return Response(content=full.data, headers=headers, media_type=full.type)

    @app.api_route(
        "/sessions/{session_id}/pages/{page_id}/files/{version}", methods=["GET", "HEAD"]
    )
    async def page_entry(session_id: str, page_id: str, version: str, request: Request) -> Response:
        return await page_file(session_id, page_id, version, None, request)

    @app.api_route(
        "/sessions/{session_id}/pages/{page_id}/files/{version}/{path:path}",
        methods=["GET", "HEAD"],
    )
    async def page_path(
        session_id: str, page_id: str, version: str, path: str, request: Request
    ) -> Response:
        return await page_file(session_id, page_id, version, path, request)

    @app.delete("/sessions/{session_id}/pages/{page_id}")
    async def delete_page(session_id: str, page_id: str, request: Request) -> JSONResponse:
        check(request)
        gallery, missing = find(session_id, page_id)
        if missing is not None:
            return missing
        if await asyncio.to_thread(gallery.detail, page_id) is None:
            return _error(404, "page not found")
        if shares is not None:
            await asyncio.to_thread(shares.stop, gallery.project_root, page_id)
        stop_public = internet("stop_public")
        if stop_public is not None:
            await asyncio.to_thread(stop_public, gallery.project_root, page_id)
        outcome = await asyncio.to_thread(gallery.delete, page_id)
        if outcome is None:
            return _error(404, "page not found")
        if outcome is False:
            return _error(409, "trash_unavailable")
        return JSONResponse({"status": "trashed"})

    @app.get("/sessions/{session_id}/pages/{page_id}/export")
    async def export_page(session_id: str, page_id: str, request: Request) -> Response:
        check(request)
        gallery, missing = find(session_id, page_id)
        if missing is not None:
            return missing
        raw = request.query_params.get("version")
        number = None
        if raw is not None:
            if not _VERSION.match(raw):
                return _error(404, "page not found")
            number = int(raw)
        try:
            exported = await asyncio.to_thread(gallery.export, page_id, number)
        except CogitoError as exc:
            # Inlined copies of every reference would pass the export's bound.
            if exc.kind == "export_too_large":
                return _error(413, "too_large")
            raise
        if exported is None:
            return _error(404, "page not found")
        filename, document = exported
        return Response(
            content=document,
            media_type="text/html; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
                **_NOSNIFF,
            },
        )

    @app.post("/sessions/{session_id}/pages/{page_id}/share")
    async def share_page(session_id: str, page_id: str, request: Request) -> JSONResponse:
        check(request)
        gallery, missing = find(session_id, page_id)
        if missing is not None:
            return missing
        if await asyncio.to_thread(gallery.detail, page_id) is None:
            return _error(404, "page not found")
        options = await _options(request)
        if options is None:
            return _error(400, "bad_request")
        scope = options.get("scope", "lan")
        if scope == "internet":
            return await share_internet(gallery, page_id, options)
        if scope != "lan":
            return _error(400, "bad_request")
        if shares is None:
            return _error(409, "unavailable")
        try:
            answer = await asyncio.to_thread(shares.start, gallery.project_root, page_id)
        except CogitoError as exc:
            if exc.kind == "no_network":
                return _error(409, "no_network")
            if exc.kind == "bind_failed":
                return _error(500, "bind_failed")
            raise
        return JSONResponse(answer)

    async def share_internet(gallery: Any, page_id: str, options: dict[str, Any]) -> JSONResponse:
        version = _version_number(options.get("version"))
        hours = options.get("hours")
        scripts = options.get("scripts", False)
        snapshot = _snapshot(options.get("snapshot"))
        if version is None or isinstance(hours, bool) or hours not in _HOURS:
            return _error(400, "bad_request")
        if not isinstance(scripts, bool) or snapshot is None:
            return _error(400, "bad_request")
        start_public = internet("start_public")
        if start_public is None:
            return _error(409, "unavailable")
        if controlled():
            return _error(409, "computer_active")
        try:
            answer = await asyncio.to_thread(
                lambda: start_public(
                    gallery.project_root, page_id, version=version, hours=hours,
                    scripts=scripts, snapshot=snapshot,
                )
            )
        except CogitoError as exc:
            return await refused(gallery, page_id, exc)
        return JSONResponse(answer)

    @app.get("/sessions/{session_id}/pages/{page_id}/share/internet")
    async def internet_check(session_id: str, page_id: str, request: Request) -> JSONResponse:
        check(request)
        gallery, missing = find(session_id, page_id)
        if missing is not None:
            return missing
        check_public = internet("check_public")
        if check_public is None:
            if await asyncio.to_thread(gallery.detail, page_id) is None:
                return _error(404, "page not found")
            return _error(409, "unavailable")
        try:
            checked = await asyncio.to_thread(check_public, gallery.project_root, page_id, None)
        except CogitoError as exc:
            if exc.kind == "unknown_version":
                return _error(404, "page not found")
            raise
        return JSONResponse(await full_check(gallery, page_id, checked))

    @app.put("/sessions/{session_id}/pages/{page_id}/share/internet")
    async def internet_update(session_id: str, page_id: str, request: Request) -> JSONResponse:
        check(request)
        gallery, missing = find(session_id, page_id)
        if missing is not None:
            return missing
        if await asyncio.to_thread(gallery.detail, page_id) is None:
            return _error(404, "page not found")
        options = await _options(request) or {}
        version = _version_number(options.get("version"))
        snapshot = _snapshot(options.get("snapshot"))
        acknowledged = options.get("acknowledged", False)
        if version is None or snapshot is None or not isinstance(acknowledged, bool):
            return _error(400, "bad_request")
        update_public = internet("update_public")
        if update_public is None:
            return _error(409, "unavailable")
        if controlled():
            return _error(409, "computer_active")
        try:
            answer = await asyncio.to_thread(
                lambda: update_public(
                    gallery.project_root, page_id, version, snapshot=snapshot,
                    acknowledged=acknowledged,
                )
            )
        except CogitoError as exc:
            return await refused(gallery, page_id, exc)
        return JSONResponse(answer)

    @app.delete("/shares/internet")
    async def unshare_internet(request: Request) -> JSONResponse:
        check(request)
        stop_all_public = internet("stop_all_public")
        count = 0
        if stop_all_public is not None:
            count = int(await asyncio.to_thread(stop_all_public))
        return JSONResponse({"status": "stopped", "count": count})

    @app.delete("/shares")
    async def unshare_project(request: Request) -> JSONResponse:
        check(request)
        raw = request.query_params.get("project_root") or ""
        if not raw or not Path(raw).is_absolute():
            return _error(400, "bad_request")
        stop_project = internet("stop_project")
        counts = {"lan": 0, "internet": 0}
        if stop_project is not None:
            ended = await asyncio.to_thread(stop_project, Path(raw).resolve())
            counts = {"lan": int(ended.get("lan", 0)), "internet": int(ended.get("internet", 0))}
        return JSONResponse({"status": "stopped", **counts})

    @app.delete("/sessions/{session_id}/pages/{page_id}/share")
    async def unshare_page(session_id: str, page_id: str, request: Request) -> JSONResponse:
        check(request)
        gallery, missing = find(session_id, page_id)
        if missing is not None:
            return missing
        scope = request.query_params.get("scope", "lan")
        if scope == "internet":
            stop_public = internet("stop_public")
            if stop_public is not None:
                await asyncio.to_thread(stop_public, gallery.project_root, page_id)
            return JSONResponse({"status": "stopped"})
        if scope != "lan":
            return _error(400, "bad_request")
        if shares is not None:
            await asyncio.to_thread(shares.stop, gallery.project_root, page_id)
        return JSONResponse({"status": "stopped"})
