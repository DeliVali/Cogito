"""The core behind the terminal: `cogito serve`, started and stopped as the desktop app does
(`desktop/src/main/core.js`), and its loopback API over the standard library's HTTP client.

httpx would work and takes 20 MB and 80 ms for requests to this machine.
"""

from __future__ import annotations

import collections
import contextlib
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

#: The first start may load a local model.
START_SECONDS = 300.0
#: How long a core has to close its sessions and its model before its group is killed.
STOP_SECONDS = 15.0
#: Opening a project; a request that only waits on a person is never sent this way.
REQUEST_SECONDS = 90.0
#: Switching or loading a model, folding a conversation, a side question.
LONG_SECONDS = 900.0


class CoreFailed(Exception):
    """The core did not start or is gone. `tail` is the last it printed."""

    def __init__(self, reason: str, tail: str = "") -> None:
        super().__init__(reason)
        self.tail = tail


def cli_command(*arguments: str) -> list[str]:
    """This same Python and Cogito, with its isolation flags: the app's bundle runs with
    ``-I -B`` and its core must too."""
    flags = [
        flag for flag, on in (("-I", sys.flags.isolated), ("-B", sys.dont_write_bytecode)) if on
    ]
    return [sys.executable, *flags, "-m", "cogito.cli", *arguments]


class Core:
    """One core process and the requests made to it. Safe to use from several threads."""

    def __init__(self) -> None:
        self.process: subprocess.Popen[str] | None = None
        self.port = 0
        self.token = ""
        self.model = ""
        self._tail: collections.deque[str] = collections.deque(maxlen=40)
        self._stopping = False
        self._listening: set[http.client.HTTPConnection] = set()

    def start(self, model: str = "") -> None:
        """Start the core and wait until it listens."""
        arguments = ["serve", "--port", "0"]
        if model:
            arguments += ["--model", model]
        env = {
            **os.environ,
            # The core ends when this process does, however it ends.
            "COGITO_PARENT_PID": str(os.getpid()),
            "COGITO_SURFACE": "terminal",
        }
        # Its own group: Ctrl+C in this terminal is for this process to read.
        apart: dict[str, Any] = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
            if os.name == "nt"
            else {"start_new_session": True}
        )
        self.process = process = subprocess.Popen(
            cli_command(*arguments),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **apart,
        )
        ready = threading.Event()

        def read_out() -> None:
            for line in process.stdout or ():
                if not ready.is_set():
                    with contextlib.suppress(ValueError):
                        said = json.loads(line)
                        if isinstance(said, dict) and isinstance(said.get("port"), int):
                            self.port, self.token = said["port"], str(said.get("token") or "")
                            self.model = str(said.get("model") or "")
                            ready.set()
                            continue
                self._tail.append(line.rstrip())
            ready.set()

        def read_err() -> None:
            for line in process.stderr or ():
                self._tail.append(line.rstrip())

        for reader in (read_out, read_err):
            threading.Thread(target=reader, daemon=True).start()
        if not ready.wait(START_SECONDS) or not self.port:
            self.stop()
            raise CoreFailed("the core did not start", self.tail())

    def tail(self) -> str:
        return "\n".join(line for line in self._tail if line.strip())

    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def stop(self) -> None:
        """Ask it to close, then make sure. It closes its shells and its model server."""
        process, self._stopping = self.process, True
        if process is None or process.poll() is not None:
            return
        # A Ctrl+C pressed once too often must not leave the core and its shells behind.
        with contextlib.suppress(ValueError):
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        # An open stream of events is what the core's server would wait seconds for.
        for connection in tuple(self._listening):
            with contextlib.suppress(OSError):
                if connection.sock is not None:
                    connection.sock.shutdown(socket.SHUT_RDWR)
        if self.port:
            self.call("POST", "/shutdown", timeout=2.0)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(STOP_SECONDS if self.port else 1.0)
            return
        with contextlib.suppress(OSError):
            if os.name == "nt":
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)

    # -- requests -----------------------------------------------------------------------------

    def call(
        self, method: str, path: str, body: Any = None, *, timeout: float = REQUEST_SECONDS
    ) -> dict[str, Any]:
        """The answer's JSON. A refusal has ``error`` and ``status``; a core that does not
        answer is ``{"error": "offline", "status": 0}``. Never raises."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers = {"Authorization": f"Bearer {self.token}"}
        sent = None
        if body is not None:
            sent = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, path, body=sent, headers=headers)
            response = connection.getresponse()
            try:
                answer = json.loads(response.read() or b"{}")
            except ValueError:
                answer = {}
            if not isinstance(answer, dict):
                answer = {"value": answer}
            if response.status >= 400:
                answer.setdefault("error", answer.get("detail") or f"HTTP {response.status}")
                answer["status"] = response.status
            return answer
        except (OSError, http.client.HTTPException):
            return {"error": "offline", "status": 0}
        finally:
            connection.close()

    def events(
        self, session: str, each: Callable[[Mapping[str, Any]], None], ended: Callable[[], None]
    ) -> None:
        """Read a session's events until it closes. Blocks: run it on its own thread."""
        # The core says something every few seconds at least (`: ka`); silence is its end.
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60.0)
        self._listening.add(connection)
        try:
            connection.request(
                "GET",
                f"/sessions/{quote(session)}/events",
                headers={"Authorization": f"Bearer {self.token}"},
            )
            response = connection.getresponse()
            if response.status != 200:
                return
            for raw in response:
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line == "event: close":
                    return
                if not line.startswith("data: "):
                    continue
                with contextlib.suppress(ValueError):
                    event = json.loads(line[6:])
                    if isinstance(event, dict) and event.get("type"):
                        each(event)
        except (OSError, http.client.HTTPException, ValueError):
            return
        finally:
            self._listening.discard(connection)
            connection.close()
            if not self._stopping:
                ended()


def start_store() -> str:
    """`cogito graph up`: the context store the app installed, started when it is down. Its
    state: ``up``, ``started``, ``absent``, ``unmanaged`` or ``failed``."""
    if os.environ.get("COGITO_NO_AUTO_GRAPH", "").strip() == "1":
        return "absent"
    try:
        done = subprocess.run(
            cli_command("graph", "up", "--json"),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=150,
            **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}),
        )
    except (OSError, subprocess.TimeoutExpired):
        return "failed"
    for line in reversed(done.stdout.splitlines()):
        with contextlib.suppress(ValueError):
            said = json.loads(line)
            if isinstance(said, dict) and isinstance(said.get("state"), str):
                return said["state"]
    return "failed"


def wait_until(ready: Callable[[], bool], seconds: float, every: float = 0.05) -> bool:
    end = time.monotonic() + seconds
    while not ready():
        if time.monotonic() > end:
            return False
        time.sleep(every)
    return True
