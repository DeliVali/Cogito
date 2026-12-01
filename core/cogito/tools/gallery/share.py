"""Sharing a page on the local network, for a phone or another computer to open (APP-ONLY).

One small HTTP server per core, started when the first page is shared, bound to this
machine's LAN address on a port the system picks. Each share is a path holding a 128-bit
random token (W3C TAG, "Good Practices for Capability URLs", 2014, read 2026-12-01), and
it always serves the page's latest version, so a shared link follows the model's updates
(Claude Code shares the latest version too: code.claude.com/docs/en/artifacts.md, read
2026-12-01). It answers GET and HEAD only, serves nothing but the shared pages' recorded
files, and sends the page policy on every one. Text files of 1 KiB or more are sent
gzipped to a client that asks, compressed once and kept by digest.

Plain http on a LAN address is not a secure context, and a firewall may block the port;
nothing here changes a firewall. The window shows the address and a QR code (`qr.py`).
"""

from __future__ import annotations

import contextlib
import gzip
import ipaddress
import logging
import secrets
import socket
import threading
from collections import OrderedDict
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from cogito.errors import CogitoError

from . import qr, refs
from .store import PageStore

log = logging.getLogger(__name__)

#: Seconds a connection may sit idle or send slowly.
SOCKET_TIMEOUT = 10
#: Connections served at once; past it a new one is closed at once, before any token check,
#: so a flood of connections from the LAN cannot hold a thread each.
MAX_CONNECTIONS = 32
GZIP_MIN_BYTES = 1024
#: The most compressed bytes kept, in total.
GZIP_CACHE_BYTES = 32 * 1024 * 1024
_NOT_FOUND = b"Not found\n"
_ROBOTS = b"User-agent: *\nDisallow: /\n"
_PRIVATE = tuple(
    ipaddress.ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")
)
#: Documentation addresses (RFC 5737): never answered, so connecting a UDP socket to one
#: only asks the kernel which local address its default route would use.
_PROBES = ("192.0.2.1", "198.51.100.1")
_TEXT_TYPES = (
    "text/", "application/json", "application/xml", "image/svg+xml", "application/wasm",
    "model/gltf+json",
)


class NoNetwork(CogitoError):
    kind = "no_network"


class BindFailed(CogitoError):
    kind = "bind_failed"


def _private(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.version == 4 and any(ip in net for net in _PRIVATE)


def lan_address() -> str | None:
    """This machine's IPv4 address on the local network, or None."""
    for probe in _PROBES:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                udp.connect((probe, 9))
                address = udp.getsockname()[0]
        except OSError:
            continue
        if _private(address):
            return address
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return None
    for info in infos:
        address = info[4][0]
        if _private(address):
            return address
    return None


def _textual(content_type: str) -> bool:
    return content_type.startswith(_TEXT_TYPES)


def _matches(header: str | None, tags: tuple[str, ...]) -> bool:
    if not header:
        return False
    if header.strip() == "*":
        return True
    for raw in header.split(","):
        tag = raw.strip()
        if tag.startswith("W/"):
            tag = tag[2:]
        if tag in tags:
            return True
    return False


class _GzipCache:
    """Compressed copies by digest, the oldest dropped past the byte bound."""

    def __init__(self, limit: int = GZIP_CACHE_BYTES) -> None:
        self._limit = limit
        self._items: OrderedDict[str, bytes] = OrderedDict()
        self._size = 0
        self._lock = threading.Lock()

    def get(self, digest: str, data: bytes) -> bytes:
        with self._lock:
            found = self._items.get(digest)
            if found is not None:
                self._items.move_to_end(digest)
                return found
        packed = gzip.compress(data, compresslevel=6, mtime=0)
        with self._lock:
            if digest not in self._items and len(packed) <= self._limit:
                self._items[digest] = packed
                self._size += len(packed)
                while self._size > self._limit:
                    _, dropped = self._items.popitem(last=False)
                    self._size -= len(dropped)
        return packed

    def __len__(self) -> int:
        return len(self._items)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Cogito"
    sys_version = ""
    timeout = SOCKET_TIMEOUT
    server: _Server

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def __getattr__(self, name: str) -> Callable[[], None]:
        # Every method but GET and HEAD gets 405 (BaseHTTPRequestHandler looks up do_X).
        if name.startswith("do_"):
            return self._refuse
        raise AttributeError(name)

    def _refuse(self) -> None:
        self._send(405, b"Method not allowed\n", "text/plain; charset=utf-8", allow=True)

    def do_GET(self) -> None:  # noqa: N802
        self._answer(body=True)

    def do_HEAD(self) -> None:  # noqa: N802
        self._answer(body=False)

    def _send(
        self,
        status: int,
        data: bytes,
        content_type: str,
        *,
        body: bool = True,
        headers: dict[str, str] | None = None,
        allow: bool = False,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex")
        self.send_header("Cache-Control", "no-cache")
        if allow:
            self.send_header("Allow", "GET, HEAD")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body and data:
            self.wfile.write(data)

    def _missing(self, body: bool) -> None:
        self._send(404, _NOT_FOUND, "text/plain; charset=utf-8", body=body)

    def _answer(self, *, body: bool) -> None:
        try:
            target = urlsplit(self.path).path
        except ValueError:
            self._missing(body)
            return
        if target == "/robots.txt":
            self._send(200, _ROBOTS, "text/plain; charset=utf-8", body=body)
            return
        token, slash, rest = target.lstrip("/").partition("/")
        share = self.server.service.find(token)
        if share is None:
            self._missing(body)
            return
        if not slash:
            self._send(
                301, b"", "text/plain; charset=utf-8", body=body, headers={"Location": f"/{token}/"}
            )
            return
        path = unquote(rest) if rest else None
        if path is not None and not refs.is_published_path(path):
            self._missing(body)
            return
        root, page_id = share
        store = self.server.service.store(root)
        asked = self.headers.get("If-None-Match")
        # Read the bytes in the same pass unless the answer may be a 304.
        found = store.serve(page_id, None, path, body=not asked)
        if found is None:
            self._missing(body)
            return
        tags = (f'"{found.sha256}"', f'"{found.sha256}.gz"')
        textual = _textual(found.type) and found.size >= GZIP_MIN_BYTES
        headers = {"Content-Security-Policy": refs.PAGE_CSP}
        if textual:
            headers["Vary"] = "Accept-Encoding"
        packed = textual and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()
        headers["ETag"] = tags[1] if packed else tags[0]
        if _matches(asked, tags):
            self.send_response(304)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Robots-Tag", "noindex")
            self.end_headers()
            return
        full = found if found.data is not None else store.serve(page_id, None, path, body=True)
        if full is None or full.data is None or full.sha256 != found.sha256:
            self._missing(body)
            return
        data = full.data
        if packed:
            data = self.server.service.gzip.get(full.sha256, data)
            headers["Content-Encoding"] = "gzip"
        self._send(200, data, full.type, body=body, headers=headers)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    service: ShareService

    def __init__(self, address: tuple[str, int], handler: type[_Handler]) -> None:
        super().__init__(address, handler)
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._clients: set[socket.socket] = set()
        self._clients_lock = threading.Lock()

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        with self._clients_lock:
            self._clients.add(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._release(request)
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release(request)

    def _release(self, request: Any) -> None:
        with self._clients_lock:
            if request not in self._clients:
                return
            self._clients.discard(request)
        self._slots.release()

    def close_clients(self) -> None:
        """End every open connection, so no handler keeps serving after a stop."""
        with self._clients_lock:
            clients = list(self._clients)
        for client in clients:
            with contextlib.suppress(OSError):
                client.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                client.close()


class ShareService:
    """The core's shares, keyed by (project root, page id)."""

    def __init__(self, *, address: Callable[[], str | None] = lan_address) -> None:
        self._address = address
        self._lock = threading.Lock()
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._by_page: dict[tuple[str, str], str] = {}
        self._by_token: dict[str, tuple[Path, str]] = {}
        self._stores: dict[str, PageStore] = {}
        self._codes: dict[str, dict[str, Any]] = {}
        self.gzip = _GzipCache()

    # -- what the handler asks -----------------------------------------------------------

    def find(self, token: str) -> tuple[Path, str] | None:
        if not token:
            return None
        with self._lock:
            return self._by_token.get(token)

    def store(self, root: Path) -> PageStore:
        key = str(root)
        with self._lock:
            store = self._stores.get(key)
            if store is None:
                store = self._stores[key] = PageStore(root)
            return store

    # -- what the routes ask -------------------------------------------------------------

    @staticmethod
    def _key(project_root: Path, page_id: str) -> tuple[str, str]:
        return str(Path(project_root)), page_id

    def _ensure_server(self, address: str | None) -> _Server:
        """The server, on ``address``. Called with the lock held."""
        if address is None:
            raise NoNetwork("this computer has no local network address")
        if self._server is not None and self._server.server_address[0] == address:
            return self._server
        self._stop_server()
        try:
            server = _Server((address, 0), _Handler)
        except OSError as exc:
            raise BindFailed(f"could not listen on {address}: {exc}") from exc
        server.service = self
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.2},
            name="cogito-share", daemon=True,
        )
        thread.start()
        self._server, self._thread = server, thread
        return server

    def _stop_server(self) -> None:
        server, thread = self._server, self._thread
        self._server = self._thread = None
        if server is None:
            return
        try:
            server.shutdown()
        finally:
            server.server_close()
            server.close_clients()
        if thread is not None:
            thread.join(timeout=5)

    def _url(self, server: _Server, token: str) -> str:
        host, port = server.server_address[:2]
        return f"http://{host}:{port}/{token}/"

    def start(self, project_root: Path, page_id: str) -> dict[str, Any]:
        """Share the page (again, the same link when it is already shared):
        ``{"url", "address", "port", "qr": {"size", "bits"}}``. Raises `NoNetwork` or
        `BindFailed`."""
        key = self._key(project_root, page_id)
        # Found before the lock: it may wait seconds on a name lookup, and every request the
        # share server answers needs the lock.
        address = self._address()
        with self._lock:
            server = self._ensure_server(address)
            token = self._by_page.get(key)
            if token is None:
                token = secrets.token_urlsafe(16)
                self._by_page[key] = token
                self._by_token[token] = (Path(project_root), page_id)
            url = self._url(server, token)
            host, port = server.server_address[:2]
            code = self._codes.get(url)
            if code is None:
                encoded = qr.encode(url)
                code = self._codes[url] = {"size": encoded.size, "bits": encoded.bits()}
        return {"url": url, "address": host, "port": port, "qr": code}

    def url(self, project_root: Path, page_id: str) -> str | None:
        with self._lock:
            token = self._by_page.get(self._key(project_root, page_id))
            if token is None or self._server is None:
                return None
            return self._url(self._server, token)

    def stop(self, project_root: Path, page_id: str) -> None:
        with self._lock:
            token = self._by_page.pop(self._key(project_root, page_id), None)
            if token is not None:
                self._by_token.pop(token, None)
            if not self._by_page:
                self._stop_server()

    def stop_all(self) -> None:
        with self._lock:
            self._by_page.clear()
            self._by_token.clear()
            self._stop_server()

    def close(self) -> None:
        self.stop_all()
