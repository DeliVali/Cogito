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
  (``{"url", "address", "port", "qr": {"size", "bits"}}``), or stop.

`chat`, and so every benchmark task, has no gallery, so nothing here changes a request.
"""

from __future__ import annotations

import asyncio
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
    def start(self, project_root: Path, page_id: str) -> dict[str, Any]: ...

    def stop(self, project_root: Path, page_id: str) -> None: ...

    def url(self, project_root: Path, page_id: str) -> str | None: ...


#: ``(found, gallery)`` for a session id: ``found`` False for no such session, ``gallery``
#: None for a session without one.
GalleryFor = Callable[[str], "tuple[bool, GalleryLike | None]"]

#: What every page file carries; the share server sends the same.
_NOSNIFF = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message})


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
) -> None:
    """Wire the gallery routes. ``gallery_for`` maps a session id to its gallery; ``shares``
    is the core's share service, None where there is none."""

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
        return JSONResponse({**detail, "shared": shared(gallery, page_id)})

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

    @app.delete("/sessions/{session_id}/pages/{page_id}/share")
    async def unshare_page(session_id: str, page_id: str, request: Request) -> JSONResponse:
        check(request)
        gallery, missing = find(session_id, page_id)
        if missing is not None:
            return missing
        if shares is not None:
            await asyncio.to_thread(shares.stop, gallery.project_root, page_id)
        return JSONResponse({"status": "stopped"})
