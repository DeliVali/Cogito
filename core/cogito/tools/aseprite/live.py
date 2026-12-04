"""The person's open Aseprite window, reached from the core.

Aseprite's Lua has a WebSocket client and no server, so an extension inside the running
program dials out to the core on loopback: the design of with-pebbly/aseprite-ai-artist
and oaktreegames/aseprite-live-mcp (read 2026-12-01). Cogito's extension is one file,
the same `driver.lua` the batch runs use with a few lines around it (`bridge.lua`), so a
step draws the same pixels in the window as on a file.

What goes through the window is the structured job only: steps on a sprite that is open
there, inside one transaction, so the person undoes it with one Ctrl+Z. A model's own
Lua never runs there: the window is the person's program with whatever trust they gave
it, and nothing confines a script in it.

The extension needs one thing from Aseprite, the socket, and Aseprite itself asks the
person to allow it the first time (`script_access`, src/app/script/security.cpp). Cogito
does not answer that for them.

Each side proves to the other that it holds the token Cogito wrote into the extension,
without sending it: a SHA-256 over the token and the other side's nonce. The port is
fixed, so another program on the machine can take it first, or dial the core; neither
gets the token that way, and neither is obeyed. Until a client has proved the token it
gets little: small frames, one short wait for the upgrade and the proof together, one of
a few places, and nothing at all if it is a page in a browser.

No WebSocket library is among the core's dependencies, and this side needs little of the
protocol: one connection, text and binary frames, no extensions. So it is written here
against RFC 6455.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import secrets
import socket
import struct
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

#: Where the extension looks for the core. Fixed, so the extension reads no file (a read
#: would be one more thing Aseprite asks the person about), and one, since Aseprite asks
#: the person about each socket a script opens until they tell it not to. A second core
#: on the machine finds the port taken and works on files. The number is a choice.
PORTS = (48620,)
EXTENSION = "cogito-bridge"
#: Bumped when `bridge.lua` or the driver changes what the window must run.
VERSION = 5
_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
#: The most one message may carry, only from the window once it has proved the token. The
#: largest is the pixels of a read, which the window holds to `PIXEL_BYTES`. A message
#: past this is let go: its frames are kept until one would take it past the limit (so up
#: to this much of it is held, as Aseprite sends a long message in frames of 32 KiB), then
#: dropped, and the rest is read past without being kept. The window stays connected.
_MAX_MESSAGE = 64 * 1024 * 1024
#: The most bytes of pixels one answer from the window carries, over all its frames: the
#: core sends it with each job, and frames past it are not sent. Half of `_MAX_MESSAGE`,
#: so the binary message they come in always fits. A run on a file has no such limit.
PIXEL_BYTES = _MAX_MESSAGE // 2
#: The most the upgrade request may be, and each message of the proof.
_HANDSHAKE = 8192
#: The most a control frame carries (RFC 6455 5.5).
_CONTROL = 125

_TEXT, _BINARY, _CLOSE, _PING, _PONG = 0x1, 0x2, 0x8, 0x9, 0xA
#: Where the extension dials. Not a secret: the proof after the upgrade is.
PATH = "/cogito"
#: How long a connection has to prove itself, upgrade and proof together.
_PROOF_SECONDS = 10.0
#: How many connections are heard at once that have not proved the token yet.
_UNPROVEN = 4
#: After an error from accept() the listener waits and tries again: first a few
#: milliseconds, then twice as long each time up to a second, as Go's net/http does.
_RETRY_FIRST, _RETRY_MOST = 0.005, 1.0


def proof(token: str, nonce: str, who: str) -> str:
    """What one side sends to show it holds the token: ``who`` is `core` or `window`, so
    one side's proof cannot be played back as the other's."""
    return hashlib.sha256(f"{token}:{nonce}:{who}".encode()).hexdigest()


def outdated(hello: Mapping[str, Any]) -> bool:
    """Whether a window runs an extension older than this core's, by the version it said
    in its hello. Its driver may not know a step the core sends, so it is sent no job
    until the extension is put back and Aseprite restarted. Its list, save, reload and
    open are the same in every version, and it is still asked them. A hello with no
    version is from no extension this core wrote."""
    version = hello.get("version")
    return not isinstance(version, int) or version < VERSION


def _own_origin(value: str) -> bool:
    """Whether an `Origin` header is the one the extension's own client sends. Aseprite's
    WebSocket client names the address it dialled (`ws://127.0.0.1:PORT`, seen in
    1.3.18.6). A page in a browser names itself (`https://...`, or `null`) and cannot
    choose what it names, so anything else is a page."""
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme == "ws" and parts.hostname in ("127.0.0.1", "localhost", "::1")


@dataclass(frozen=True, slots=True)
class Installed:
    """Cogito's extension as it is in the person's Aseprite."""

    folder: Path
    token: str
    ports: tuple[int, ...]
    version: int
    #: What holds the token and could not be made the person's own (POSIX only), as
    #: `install` found it: said in its result.
    exposed: tuple[str, ...] = ()


def extension_folder(user: Path) -> Path:
    return user / "extensions" / EXTENSION


def state(user: Path | None) -> Installed | None:
    """The installed extension's own record, or None where it is not installed."""
    if user is None:
        return None
    folder = extension_folder(user)
    try:
        record = json.loads((folder / "cogito.json").read_text("utf-8"))
        token, ports, version = record["token"], record["ports"], record["version"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(token, str) or not (folder / "bridge.lua").is_file():
        return None
    return Installed(folder, token, tuple(int(port) for port in ports), int(version))


def bridge_source(token: str, ports: Sequence[int]) -> str:
    """The extension's one script: the driver with the bridge around it."""
    here = Path(__file__).parent
    driver = (here / "driver.lua").read_text("utf-8")
    bridge = (here / "bridge.lua").read_text("utf-8")
    listed = ", ".join(str(port) for port in ports)
    return (
        "-- Cogito's extension for Aseprite. Written by Cogito when the person allowed it;\n"
        "-- remove it in Edit > Preferences > Extensions.\n"
        "local D = (function()\n"
        f"{driver}\n"
        "end)()\n\n"
        f'local TOKEN = "{token}"\n'
        f"local PORTS = {{ {listed} }}\n"
        f"local VERSION = {VERSION}\n\n"
        f"{bridge}"
    )


def _private(target: Path | int, mode: int) -> bool:
    """Give a path (or an open file) this mode, and say whether only its owner may now
    reach it. Always true off POSIX, where the profile's ACL decides."""
    if os.name != "posix":
        return True
    # A chmod that fails is not the answer: the mode the path has is.
    with contextlib.suppress(OSError):
        os.chmod(target, mode)
    try:
        return os.stat(target).st_mode & 0o077 == 0
    except OSError:
        return False


def _write_private(path: Path, text: str, mode: int = 0o600) -> bool:
    """Write a file with `mode` from the moment it exists (0600: only the person may
    read it): a new file made with that mode, renamed over the old one, so a link or a
    read-only file left there is replaced and not followed. False where the mode could
    not be set (`_private`)."""
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(temporary, flags, mode)
    try:
        with open(descriptor, "w", encoding="utf-8") as out:
            private = _private(out.fileno(), mode)
            out.write(text)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
    return private


def install(user: Path, ports: Sequence[int] = PORTS) -> Installed:
    """Write the extension into the person's Aseprite config folder. The token is kept
    across reinstalls, so a window that already runs the old script still connects.
    The folder and the two files that hold the token are the person's own, like the rest
    of their Aseprite config."""
    folder = extension_folder(user)
    before = state(user)
    token = before.token if before else secrets.token_hex(16)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    exposed = [] if _private(folder, 0o700) else ["folder"]
    package = json.dumps(
        {
            "name": EXTENSION,
            "displayName": "Cogito",
            "description": "Lets Cogito draw on the sprites open in this window.",
            "version": f"1.0.{VERSION}",
            "author": {"name": "Cogito"},
            "categories": ["Scripts"],
            "contributes": {"scripts": [{"path": "./bridge.lua"}]},
        },
        indent=2,
    )
    # No token in it: the usual mode for a file in the person's config.
    _write_private(folder / "package.json", package, 0o644)
    written = {
        "bridge.lua": bridge_source(token, ports),
        "cogito.json": json.dumps({"token": token, "ports": list(ports), "version": VERSION}),
    }
    for name, text in written.items():
        if not _write_private(folder / name, text):
            exposed.append(name)
    return Installed(folder, token, tuple(ports), VERSION, tuple(exposed))


# -- the socket -------------------------------------------------------------------------


class _Closed(Exception):
    """The window's side of the socket is gone."""


class _TooLarge(_Closed):
    """A frame longer than its reader takes, refused as soon as its length is read. The
    `left` bytes it announced, its mask with them, are still on the line."""

    def __init__(self, final: bool, opcode: int, length: int, left: int) -> None:
        super().__init__()
        self.final, self.opcode, self.length, self.left = final, opcode, length, left


def _recv(sock: socket.socket, count: int, deadline: float | None) -> bytes:
    """One read. With a deadline the socket waits only for the time that is left: a
    client that sends a byte now and then does not get a new wait with each one."""
    if deadline is not None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise _Closed
        sock.settimeout(left)
    return sock.recv(count)


def _read_exact(sock: socket.socket, count: int, deadline: float | None = None) -> bytes:
    data = bytearray()
    while len(data) < count:
        chunk = _recv(sock, count - len(data), deadline)
        if not chunk:
            raise _Closed
        data += chunk
    return bytes(data)


def _skip(sock: socket.socket, count: int) -> None:
    """Read past ``count`` bytes without keeping them."""
    while count > 0:
        chunk = _recv(sock, min(count, 65536), None)
        if not chunk:
            raise _Closed
        count -= len(chunk)


def _read_frame(
    sock: socket.socket, limit: int, deadline: float | None = None
) -> tuple[bool, int, bytes]:
    """One frame of at most ``limit`` bytes. The length is refused as it is read, before
    any of what it announces (`_TooLarge`): the caller says how much this client may send."""
    head = _read_exact(sock, 2, deadline)
    final, opcode = bool(head[0] & 0x80), head[0] & 0x0F
    masked, length = bool(head[1] & 0x80), head[1] & 0x7F
    if length == 126:
        length = struct.unpack(">H", _read_exact(sock, 2, deadline))[0]
    elif length == 127:
        length = struct.unpack(">Q", _read_exact(sock, 8, deadline))[0]
    if length > limit:
        raise _TooLarge(final, opcode, length, length + 4 * masked)
    mask = _read_exact(sock, 4, deadline) if masked else b""
    payload = _read_exact(sock, length, deadline)
    if masked:
        # A client always masks (RFC 6455 5.3).
        wide = (mask * (length // 4 + 1))[:length]
        payload = (int.from_bytes(payload, "big") ^ int.from_bytes(wide, "big")).to_bytes(
            length, "big"
        ) if length else b""
    return final, opcode, payload


def _frame(opcode: int, payload: bytes) -> bytes:
    head = bytes([0x80 | opcode])
    if len(payload) < 126:
        head += bytes([len(payload)])
    elif len(payload) < 65536:
        head += bytes([126]) + struct.pack(">H", len(payload))
    else:
        head += bytes([127]) + struct.pack(">Q", len(payload))
    return head + payload


class Bridge:
    """The core's end: listens on loopback for the extension and sends it requests.

    One window at a time, and the newest wins. This is the rule, written here once
    (`_take` does it; bridge.lua does its part): a window that proves the token while
    another is the window takes its place, and the one it took it from is told so
    (`replaced`) before it is hung up on. Its extension then stops dialling until
    Aseprite restarts or reloads it. Aseprite's WebSocket dials again at once when the
    line breaks, so without that two windows would take the core from each other for
    ever. A window that was not replaced goes on dialling: after the core restarts it
    comes back and is the window again.

    A window whose extension is older than this core's (`outdated`) does not know that
    message, and one that is hung up on dials straight back. So it is never told and
    never hung up on: it stays on the line, and it never takes the place of a window
    that is not outdated. It is the window only while there is no such window (when the
    window leaves, the newest outdated one on the line takes its place), and it is sent
    no job.

    Every request carries an id, and the reply with that id answers it; a window that
    goes away, or does not answer in time, is an answer of None, and the caller works on
    the file. A job that asks for it (`binary`) gets its pixels in a binary message after
    its report, given as bytes in its `pixels`. A message past `_MAX_MESSAGE` is let go
    (up to that much of it is held while it comes), the window stays, and the request it
    answers gets `dropped`, the bytes let go: a report whose pixels were past it comes
    without them, and a text message, whose id cannot be read, is an error for the first
    request the window has not answered. The tool says so: a read gets an error, and so
    does a change whose report was let go; a change whose report came gets a note that
    there is no image of it.

    A request also carries its `deadline`: the second of the wall clock, as the window's
    `os.time` counts it on the same machine, from which the window does not start it. It
    is never later than the moment the core stops waiting. A request the core stops
    waiting for without an answer is cancelled (`cancel`, naming it). A current window
    starts neither, and answers that it did not run it (`ran` false), so a window that was
    busy (a dialog, another script) does not make a change after the call has said what
    it did. One it had already started when the core stopped waiting may still land.
    """

    def __init__(self, token: str, ports: Sequence[int] = PORTS) -> None:
        self._token = token
        self._ports = tuple(ports)
        self._server: socket.socket | None = None
        self._window: socket.socket | None = None
        self._hello: dict[str, Any] = {}
        #: Outdated windows kept on the line but not used, oldest first, with their hello.
        self._aside: dict[socket.socket, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._sending = threading.Lock()
        self._waiting: dict[int, tuple[threading.Event, list[Any]]] = {}
        #: For each window, the ids of the requests sent to it that it has not answered
        #: yet, in the order they were sent: the order it answers them in.
        self._sent: dict[socket.socket, deque[int]] = {}
        self._next = 0
        #: Connections being heard that have not proved the token yet.
        self._proving = 0
        #: Whether this core has told a window `replaced`. That window stays off until
        #: Aseprite restarts, whether or not the one that replaced it is still there.
        self.replaced = False
        self.port: int | None = None

    def start(self) -> int | None:
        """Listen on the first free port. None when all are taken (another core has them)."""
        if self._server is not None:
            return self.port
        for port in self._ports:
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                server.bind(("127.0.0.1", port))
            except OSError:
                server.close()
                continue
            server.listen(4)
            self._server, self.port = server, server.getsockname()[1]
            threading.Thread(
                target=self._accept, args=(server,), name="aseprite-bridge", daemon=True
            ).start()
            return self.port
        return None

    def close(self) -> None:
        # Under the lock that a proved window is taken under: one proved after this is
        # not kept.
        with self._lock:
            server, self._server = self._server, None
            window = self._window
            aside = list(self._aside)
            self._aside.clear()
        if server is not None:
            # On Linux close() alone leaves the socket listening while accept() waits on
            # it, and the next client is taken; shutdown() ends that wait.
            with contextlib.suppress(OSError):
                server.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                server.close()
        for sock in (window, *aside):
            self._drop(sock)

    @property
    def connected(self) -> bool:
        return self._window is not None

    @property
    def hello(self) -> Mapping[str, Any]:
        """What the window said of itself when it connected: its Aseprite and API version."""
        return self._hello

    def request(
        self, payload: Mapping[str, Any], *, timeout: float,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any] | None:
        """Ask the window something and wait for its answer. A job goes only to a window
        that is not outdated."""
        # ValueError for NaN or infinity, which JSON has no word for: raised whether or not
        # a window is there, for the caller to turn into a message.
        json.dumps(payload, allow_nan=False)
        with self._lock:
            # The window and its hello as one: an outdated one may become the window
            # after the caller looked.
            window = self._window
            if window is None or (payload.get("kind") == "job" and outdated(self._hello)):
                return None
            self._next += 1
            ident = self._next
            done, slot = threading.Event(), []
            self._waiting[ident] = (done, slot)
        try:
            # Rounded down: the window's clock counts whole seconds.
            deadline = int(time.time() + timeout)
            text = json.dumps({**payload, "id": ident, "deadline": deadline}, allow_nan=False)
            self._send(window, _TEXT, text.encode("utf-8"), ident)
            waited = 0.0
            while not done.wait(0.05):
                waited += 0.05
                # A window set aside (an older one, when a current one came) is still on
                # the line, and its answer is still read.
                with self._lock:
                    gone = self._window is not window and window not in self._aside
                if waited >= timeout or gone or (cancelled is not None and cancelled()):
                    if not gone:
                        self._cancel(window, ident)
                    return None
            return slot[0] if slot else None
        except OSError:
            self._drop(window)
            return None
        finally:
            with self._lock:
                self._waiting.pop(ident, None)

    def _cancel(self, window: socket.socket, ident: int) -> None:
        """Tell the window the core stopped waiting for request ``ident``. Only a current
        window knows the word; an outdated one is not told."""
        with self._lock:
            told = self._window is window and not outdated(self._hello)
        if told:
            message = json.dumps({"kind": "cancel", "request": ident}).encode("utf-8")
            with contextlib.suppress(OSError):
                self._send(window, _TEXT, message)

    # -- the server's own threads -----------------------------------------------------

    def _accept(self, server: socket.socket) -> None:
        wait = 0.0
        while self._server is server:
            try:
                sock, _ = server.accept()
            except OSError:
                # Out of file descriptors or memory, or a client that left before it was
                # taken: the next one may still get in. Only close() ends the listening.
                wait = min(wait * 2, _RETRY_MOST) if wait else _RETRY_FIRST
                time.sleep(wait)
                continue
            wait = 0.0
            if self._server is not server:
                # Taken as the bridge closed.
                with contextlib.suppress(OSError):
                    sock.close()
                return
            with self._lock:
                room = self._proving < _UNPROVEN
                self._proving += room
            if not room:
                # Enough clients are being heard that have proved nothing yet. The
                # extension dials again in a few seconds.
                with contextlib.suppress(OSError):
                    sock.close()
                continue
            try:
                threading.Thread(
                    target=self._serve, args=(server, sock), name="aseprite-window", daemon=True
                ).start()
            except RuntimeError:
                # No thread to hear it (the process is at its limit): it gives its place
                # back and is hung up on, as when the places are taken.
                with self._lock:
                    self._proving -= 1
                with contextlib.suppress(OSError):
                    sock.close()

    def _serve(self, server: socket.socket, sock: socket.socket) -> None:
        # The upgrade and the proof share one wait, counted from here.
        deadline = time.monotonic() + _PROOF_SECONDS
        try:
            hello = self._prove(sock, deadline) if self._handshake(sock, deadline) else None
            sock.settimeout(None)
        except (OSError, _Closed, ValueError):
            hello = None
        finally:
            with self._lock:
                self._proving -= 1
        if hello is None or not self._take(server, sock, hello):
            with contextlib.suppress(OSError):
                sock.close()
            return
        # The message being read: its kind, its parts (None once it is past the limit) and
        # its size so far. A report that says it has pixels waits in `pending` for them.
        kind, parts, size = _TEXT, [], 0
        pending: dict[str, Any] | None = None
        try:
            while True:
                # A frame that would take its message past the limit is read past, not
                # kept, and so is the rest of that message; the frames before it are let go.
                limit = _MAX_MESSAGE - size if parts is not None else _CONTROL
                try:
                    final, opcode, payload = _read_frame(sock, limit)
                    length = len(payload)
                except _TooLarge as frame:
                    _skip(sock, frame.left)
                    final, opcode, payload, length = frame.final, frame.opcode, None, frame.length
                if opcode == _CLOSE:
                    return
                if opcode == _PING:
                    if payload is not None:
                        self._send(sock, _PONG, payload)
                    continue
                if opcode == _PONG:
                    continue
                if opcode:
                    # A message's first frame says its kind; the rest say 0, continued.
                    kind = opcode
                size += length
                if payload is None:
                    parts = None
                elif parts is not None:
                    parts.append(payload)
                if final:
                    data = None if parts is None else b"".join(parts)
                    pending = self._message(sock, kind, data, size, pending)
                    kind, parts, size = _TEXT, [], 0
        except (OSError, _Closed):
            return
        finally:
            self._drop(sock)

    def _take(self, server: socket.socket, sock: socket.socket, hello: dict[str, Any]) -> bool:
        """Make a proved window the window, by the rule in the class's docstring. False
        when the bridge was closed meanwhile: it is not kept."""
        with self._lock:
            if self._server is not server:
                return False
            previous = self._window
            if previous is not None and outdated(hello) and not outdated(self._hello):
                self._aside[sock] = hello
                return True
            told = previous is not None and not outdated(self._hello)
            if previous is not None and not told:
                self._aside[previous] = self._hello
            self._window, self._hello = sock, hello
            self._sent[sock] = deque()
            if told:
                self.replaced = True
        if told:
            # A window that does not read is not waited for: it is hung up on anyway.
            with contextlib.suppress(OSError):
                previous.settimeout(1.0)
                self._send(previous, _TEXT, json.dumps({"kind": "replaced"}).encode("utf-8"))
            self._drop(previous, keep=sock)
        return True

    def _prove(self, sock: socket.socket, deadline: float) -> dict[str, Any] | None:
        """The window says hello with a nonce; the core answers with its proof and a nonce
        of its own; the window answers with its proof. Returns the hello, or None for a
        client that is not the extension."""
        hello = self._one_message(sock, deadline)
        nonce = hello.get("nonce")
        if not hello.get("hello") or not isinstance(nonce, str) or not 8 <= len(nonce) <= 128:
            return None
        mine = secrets.token_hex(16)
        answer = {"proof": proof(self._token, nonce, "core"), "nonce": mine}
        self._send(sock, _TEXT, json.dumps(answer).encode("utf-8"))
        theirs = self._one_message(sock, deadline).get("proof")
        expected = proof(self._token, mine, "window")
        # As bytes: compare_digest takes text only in ASCII, and the client picks the
        # letters. Text that is not UTF-8 is a ValueError, a refusal like the rest.
        if not isinstance(theirs, str) or not secrets.compare_digest(
            theirs.encode("utf-8"), expected.encode("utf-8")
        ):
            return None
        return hello

    def _one_message(self, sock: socket.socket, deadline: float) -> dict[str, Any]:
        """One small text message of the proof."""
        parts: list[bytes] = []
        while True:
            final, opcode, payload = _read_frame(sock, _HANDSHAKE, deadline)
            if opcode == _CLOSE:
                raise _Closed
            if opcode == _PING:
                self._send(sock, _PONG, payload)
                continue
            if opcode == _PONG:
                continue
            parts.append(payload)
            if sum(len(part) for part in parts) > _HANDSHAKE:
                raise _Closed
            if final:
                message = json.loads(b"".join(parts).decode("utf-8"))
                if not isinstance(message, dict):
                    raise ValueError("not an object")
                return message

    def _handshake(self, sock: socket.socket, deadline: float) -> bool:
        """The HTTP upgrade to a WebSocket."""
        request = bytearray()
        while b"\r\n\r\n" not in request:
            chunk = _recv(sock, 1024, deadline)
            if not chunk or len(request) > _HANDSHAKE:
                return False
            request += chunk
        head = request.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        lines = head.split("\r\n")
        parts = lines[0].split(" ")
        headers = {
            name.strip().lower(): value.strip()
            for name, _, value in (line.partition(":") for line in lines[1:])
        }
        origin = headers.get("origin")
        if origin is not None and not _own_origin(origin):
            sock.sendall(
                b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            )
            return False
        key = headers.get("sec-websocket-key", "")
        path_ok = len(parts) >= 2 and parts[1] == PATH
        upgrade = "websocket" in headers.get("upgrade", "").lower()
        if parts[0] != "GET" or not path_ok or not key or not upgrade:
            sock.sendall(
                b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            )
            return False
        accept = base64.b64encode(hashlib.sha1((key + _GUID).encode("ascii")).digest()).decode()
        sock.sendall(
            (
                "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode("ascii")
        )
        return True

    def _message(
        self, sock: socket.socket, kind: int, data: bytes | None, size: int,
        pending: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """One whole message from the window ``sock``, of ``size`` bytes; ``data`` is None
        when it was past the limit and let go. A report that says it has pixels (`pixels`,
        a number of bytes) waits for them: the window sends them next, in one binary
        message, and they take that number's place. Returns the report still waiting."""
        if kind == _BINARY:
            if pending is not None:
                if data is None:
                    del pending["pixels"]
                    pending["dropped"] = size
                else:
                    pending["pixels"] = data
                self._answer(sock, pending)
            # Pixels no report waits for are let be.
            return None
        if pending is not None:
            # Something else came in their place: the report goes without them.
            del pending["pixels"]
            self._answer(sock, pending)
        if data is None:
            # Its id cannot be read without keeping all of it: it answers the first request
            # this window has not answered yet (`_answer`).
            self._answer(sock, {
                "ok": False, "dropped": size,
                "error": f"the window's answer was {size:,} bytes, more than one message "
                f"from it may carry ({_MAX_MESSAGE:,}), and it was not read",
            }, unread=True)
            return None
        try:
            message = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(message, dict):
            return None
        count = message.get("pixels")
        if isinstance(count, int) and not isinstance(count, bool) and count > 0:
            if count <= _MAX_MESSAGE:
                return message
            # Past what one message may carry: the report goes now, and the pixels that
            # follow are let go like any message past the limit.
            del message["pixels"]
            message["dropped"] = count
        self._answer(sock, message)
        return None

    def _answer(
        self, sock: socket.socket, message: dict[str, Any], *, unread: bool = False
    ) -> None:
        """Give an answer from the window ``sock`` to the request waiting for it: the one
        with its id, or, ``unread`` (its id could not be read), the first request sent to
        that window that it has not answered. The window answers in the order it is
        asked, so an answer also says that every request sent before it was answered,
        or will not be."""
        with self._lock:
            sent = self._sent.get(sock, deque())
            if unread:
                ident = sent.popleft() if sent else None
            else:
                ident = message.get("id")
                if ident in sent:
                    while sent.popleft() != ident:
                        pass
            waiting = self._waiting.get(ident)
        if waiting is not None:
            waiting[1].append(message)
            waiting[0].set()

    def _send(
        self, sock: socket.socket, opcode: int, payload: bytes, ident: int | None = None
    ) -> None:
        """Send one frame. ``ident``, a request's id, is noted as sent to that window under
        the same lock as the frame, so the order noted is the order on the line."""
        with self._sending:
            if ident is not None:
                with self._lock:
                    if sock in self._sent:
                        self._sent[sock].append(ident)
            sock.sendall(_frame(opcode, payload))

    def _drop(self, sock: socket.socket | None, keep: socket.socket | None = None) -> None:
        if sock is None:
            return
        # Under the lock a new window is set under: a window set between the look and the
        # clearing would be cleared, and taken for gone while it stays on the line.
        with self._lock:
            if self._window is sock and keep is None:
                # The newest outdated window kept aside, if any, is the window now.
                newest = next(reversed(self._aside), None)
                self._window = newest
                if newest is not None:
                    self._hello = self._aside.pop(newest)
                    self._sent[newest] = deque()
            self._aside.pop(sock, None)
            self._sent.pop(sock, None)
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            sock.close()


_shared: dict[str, Bridge] = {}
_shared_lock = threading.Lock()


def shared(installed: Installed | None) -> Bridge | None:
    """The process's one bridge for the installed extension, started on first use. A core
    serves several conversations, and the window dials in once. None when the port could
    not be taken (another program, or another core, has it)."""
    if installed is None:
        return None
    with _shared_lock:
        bridge = _shared.get(installed.token)
        if bridge is None:
            # The extension was put back with a new token: the old token's bridge holds
            # the port, and no window runs its script any more.
            for token in list(_shared):
                _shared.pop(token).close()
            bridge = Bridge(installed.token, installed.ports)
            if bridge.start() is None:
                return None
            _shared[installed.token] = bridge
        return bridge
