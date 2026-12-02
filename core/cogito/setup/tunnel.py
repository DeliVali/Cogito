"""The Cloudflare Quick Tunnel behind internet sharing: start it, find its URL, stop it.

APP-ONLY: only a core the desktop started builds a `TunnelService`, and only the share
service calls it, after the person clicks to share (cogito-lab
research/2026-12-01-artifacts/TUNNEL.md, sections 2 and 3). `chat`, the suite holder and
every benchmark never start one.

What keeps it narrow:

- It is pointed only at the loopback listener the share service gives it. Nothing else on
  this machine is reachable through it.
- It runs in a folder of ours holding only the config file we write (`--config`, with
  `no-autoupdate: true` alone), with a home folder of ours and without `CFDPATH` or any
  `TUNNEL_*`, `CLOUDFLARED_*` or `TS_*` variable, so a person's own `~/.cloudflared` or
  `/etc/cloudflared` config, token or environment can never redirect it. cloudflared opens
  the file `--config` names instead of searching its default folders
  (`config/configuration.go`, `ReadConfigFile`, read 2026-12-01).
- Its URL is read from its own output, a pipe only this process reads, where cloudflared
  prints it before it serves the metrics (`cmd/cloudflared/tunnel/quick_tunnel.go`, read
  2026-12-01). Its metrics server on 127.0.0.1 must then name the same
  `*.trycloudflare.com` hostname: any local process could have taken that port, so what it
  says is never trusted alone. Its output is kept in memory (the last 40 lines), with every
  hostname, URL and token taken out, and is never written to a log. Nothing here logs the
  URL.
- It dies with the core: on Linux by PR_SET_PDEATHSIG, from a thread that lives as long as
  the process (as `provider/local/motoris.py` and MCP stdio servers do); on Windows by the
  core's kill-on-close job (`cogito.procs`); on macOS through a small watcher that stops it
  when the core goes away, and that the core replaces should the watcher die first. The
  registry stays until cloudflared itself is gone. One left by a core that died anyway is
  reaped at the next start, and only when the PID, its start time and its executable all
  match.
- No automatic restart: a new tunnel is a new URL, which the person has to see.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import logging
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from cogito import procs
from cogito.errors import CogitoError

log = logging.getLogger(__name__)

COMPONENT_ID = "cloudflared"
#: The pinned release (GitHub's asset digests for 2026.11.2, read 2026-12-01). Never
#: updated by itself: a new version comes with a new Cogito release.
VERSION = "2026.11.2"

#: A Quick Tunnel's hostname, scheme already stripped.
HOSTNAME = re.compile(r"^[a-z0-9-]{1,63}\.trycloudflare\.com$")

#: The registry a core that died would leave behind.
REGISTRY = "tunnel.json"

#: The config file cloudflared is given, in its working folder, and all it holds.
CONFIG = "config.yml"
CONFIG_TEXT = "no-autoupdate: true\n"

#: The URL cloudflared prints once the Quick Tunnel exists.
_ANNOUNCED = re.compile(r"https://([a-z0-9-]{1,63}\.trycloudflare\.com)(?![A-Za-z0-9.-])")

#: Lines of its output kept for an error.
_KEPT_LINES = 40
_LINE_CHARS = 400

#: Variables that could change what cloudflared does, by prefix. `NO_TLS_VERIFY` is the one
#: flag alias outside those prefixes that weakens it (`--no-tls-verify`); `CFDPATH` names
#: the folder it looks for a config in.
_DROPPED_PREFIXES = ("TUNNEL_", "CLOUDFLARED_", "TS_")
_DROPPED_NAMES = ("NO_TLS_VERIFY", "CFDPATH")

_PR_SET_PDEATHSIG = 1


class TunnelMissing(CogitoError):
    """cloudflared is not installed, or not the pinned build."""

    kind = "tunnel_missing"

    def __init__(self, message: str = "cloudflared is not installed") -> None:
        super().__init__(message)
        self.detail = ""


class TunnelFailed(CogitoError):
    """The tunnel did not come up, or went away while starting.

    ``reason`` is one of ``start_failed``, ``exited``, ``rate_limited`` (Cloudflare answered
    429 to the request for a tunnel), ``timeout``, ``bad_hostname`` or ``stopped``.
    ``detail`` holds its last output lines, already redacted. Neither ever carries the
    hostname or a URL.
    """

    kind = "tunnel_failed"

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"tunnel {reason}")
        self.reason = reason
        self.detail = detail


# -- redaction -------------------------------------------------------------------------------

#: cloudflared's line when Cloudflare refused to create a tunnel for now.
_RATE_LIMITED = re.compile(r"status 429|429 Too Many Requests", re.IGNORECASE)
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://\S+")
_HOST = re.compile(r"(?i)\b(?:[a-z0-9-]+\.)*trycloudflare\.com\b")
_UUID = re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_BASE64 = re.compile(r"[A-Za-z0-9+/]{32,}={0,2}")
_TOKENISH = re.compile(r"[A-Za-z0-9_-]{16,}")


def _token(match: re.Match[str]) -> str:
    text = match.group(0)
    has_digit = any(c.isdigit() for c in text)
    has_letter = any(c.isalpha() for c in text)
    return "<token>" if has_digit and has_letter else text


def redact(text: str) -> str:
    """``text`` without any URL, trycloudflare hostname, UUID or token-like run."""
    text = _URL.sub("<url>", text)
    text = _HOST.sub("<host>", text)
    text = _UUID.sub("<id>", text)
    text = _BASE64.sub(_token, text)
    return _TOKENISH.sub(_token, text)


def child_environment(home: Path, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The core's environment for cloudflared: no variable that configures it, and a home
    folder of ours so no config or token of the person's is found."""
    source = os.environ if environ is None else environ
    env = {
        key: value
        for key, value in source.items()
        if not key.upper().startswith(_DROPPED_PREFIXES) and key.upper() not in _DROPPED_NAMES
    }
    # go-homedir reads HOME first on every OS, then USERPROFILE on Windows.
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    return env


def command(binary: Path, origin_port: int, metrics_port: int, config: Path) -> list[str]:
    return [
        str(binary),
        "tunnel",
        "--config",
        str(config),
        "--no-autoupdate",
        "--url",
        f"http://127.0.0.1:{origin_port}",
        "--metrics",
        f"127.0.0.1:{metrics_port}",
        "--loglevel",
        "info",
        "--protocol",
        "auto",
        "--edge-ip-version",
        "auto",
    ]


# -- the installed binary --------------------------------------------------------------------


def installed_binary(root: Path | None = None, platform: str | None = None) -> Path | None:
    """The pinned cloudflared the component installed, or None.

    None unless the install marker names this release and this platform's pinned digest.
    A build kept as downloaded is hashed again before it is run."""
    from cogito.config import paths
    from cogito.setup import catalog, components, install

    root = paths.components_dir() if root is None else root
    artifact = catalog.CLOUDFLARED.artifact(platform or components.platform_key())
    marker = install.read_marker(root, COMPONENT_ID)
    if artifact is None or not marker:
        return None
    if marker.get("version") != VERSION or marker.get("sha256") != artifact.sha256:
        return None
    home = (root / COMPONENT_ID).resolve()
    binary = (root / COMPONENT_ID / str(marker.get("entry", ""))).resolve()
    if home not in binary.parents or not binary.is_file():
        return None
    if artifact.archive == "file" and _sha256(binary) != artifact.sha256:
        return None
    return binary


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


# -- process identity ------------------------------------------------------------------------


def _identity(pid: int) -> tuple[str, str] | None:
    """(start time, executable path) of a live process, or None. Together with the PID they
    name one process, never a later one that reused the number."""
    if pid <= 0:
        return None
    if procs.IS_WINDOWS:
        return _windows_identity(pid)
    if sys.platform == "darwin":
        return _mac_identity(pid)
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        executable = os.readlink(f"/proc/{pid}/exe")
    except (OSError, IndexError):
        return None
    if fields[0] == "Z":
        return None
    return fields[19], executable.removesuffix(" (deleted)")


def _windows_identity(pid: int) -> tuple[str, str] | None:
    try:
        import psutil

        process = psutil.Process(pid)
        return f"{process.create_time():.3f}", process.exe()
    except Exception:  # noqa: BLE001 - gone, denied or no psutil: not ours to touch
        return None


def _mac_identity(pid: int) -> tuple[str, str] | None:
    try:
        out = subprocess.run(
            ["ps", "-o", "lstart=", "-o", "comm=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5, check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    # `lstart` is a fixed 24-character date, then the executable.
    if len(out) <= 25:
        return None
    return out[:24], out[24:].strip()


def _end_pid(pid: int, grace: float) -> None:
    if procs.IS_WINDOWS:
        procs.terminate_trees([pid], grace)
        return
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if _identity(pid) is None:
            return
        time.sleep(0.05)
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGKILL)


def reap(state_dir: Path, grace: float = 3.0) -> bool:
    """Stop the tunnel a core that is gone left running. True when one was stopped.

    It is stopped only when its PID, start time and executable all match the record, and
    the core that wrote the record is no longer running. The record is removed either way,
    unless that core is still running."""
    registry = state_dir / REGISTRY
    try:
        record = json.loads(registry.read_text(encoding="utf-8"))
        pid = int(record["pid"])
        owner = int(record.get("owner", 0))
    except (OSError, ValueError, KeyError, TypeError):
        with contextlib.suppress(OSError):
            registry.unlink()
        return False
    owner_now = _identity(owner)
    if owner_now is not None and list(owner_now) == [
        record.get("owner_started"), record.get("owner_executable")
    ]:
        return False
    stopped = False
    now = _identity(pid)
    if now is not None and list(now) == [record.get("started"), record.get("executable")]:
        _end_pid(pid, grace)
        stopped = True
    with contextlib.suppress(OSError):
        registry.unlink()
    return stopped


# -- starting the process --------------------------------------------------------------------


def _die_with_parent() -> None:
    """SIGKILL this process when the thread that started it goes away."""
    with contextlib.suppress(OSError, AttributeError):
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)


#: macOS has no PR_SET_PDEATHSIG. This runs under the core's own Python (`-I`), starts
#: cloudflared, reports its PID on a pipe, and stops it when the core goes away or when it
#: is told to stop.
_WATCH = """\
import os, signal, subprocess, sys, threading, time
parent, report = int(sys.argv[1]), int(sys.argv[2])
child = subprocess.Popen(sys.argv[3:], stdin=subprocess.DEVNULL)
os.write(report, str(child.pid).encode())
os.close(report)
def end(*_):
    try:
        child.terminate()
        child.wait(3)
    except Exception:
        child.kill()
    os._exit(0)
signal.signal(signal.SIGTERM, end)
def watch():
    while child.poll() is None:
        if os.getppid() != parent:
            end()
        time.sleep(0.5)
threading.Thread(target=watch, daemon=True).start()
sys.exit(child.wait())
"""


class _Run:
    """One tunnel process and what is known about it."""

    def __init__(self, origin_port: int) -> None:
        self.origin_port = origin_port
        self.process: subprocess.Popen[bytes] | None = None
        #: The PID of cloudflared itself (under the macOS watcher, not the watcher's).
        self.pid = 0
        self.url: str | None = None
        #: Whether the link was seen answering (`TunnelService.confirmed`).
        self.confirmed = False
        #: The hostname cloudflared printed, read before redaction; the first one only.
        self.announced: str | None = None
        #: (start time, executable) of cloudflared, once seen: a later process that reuses
        #: the PID is never stopped in its place.
        self.identity: tuple[str, str] | None = None
        self.stopped = False
        self.exited = False
        self.lines: deque[str] = deque(maxlen=_KEPT_LINES)
        self.lines_lock = threading.Lock()
        self.reader_done = threading.Event()

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None and not self.exited

    def detail(self) -> str:
        with self.lines_lock:
            return "\n".join(self.lines)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


#: Cloudflare's DNS-over-HTTPS JSON endpoint (developers.cloudflare.com/1.1.1.1, read
#: 2026-12-01). A new trycloudflare.com name does not exist until Cloudflare publishes it, and
#: the zone's negative TTL is 60 s (its SOA, read 2026-12-01): asking this computer's resolver
#: too early caches "no such name" for a minute, which also breaks the person's own first click
#: on the link. Asking 1.1.1.1 directly never touches that cache.
_DOH = "https://cloudflare-dns.com/dns-query"


def _doh_addresses(host: str) -> list[str]:
    """The host's IPv4 addresses from 1.1.1.1 over HTTPS, or [] before it has any."""
    import httpx

    try:
        response = httpx.get(
            _DOH, params={"name": host, "type": "A"},
            headers={"accept": "application/dns-json"}, timeout=3.0,
        )
        answers = response.json().get("Answer") or []
    except Exception:  # noqa: BLE001 - not published yet, or DoH unreachable
        return []
    return [
        a["data"] for a in answers
        if isinstance(a, dict) and a.get("type") == 1 and isinstance(a.get("data"), str)
    ]


#: The last lines of the listener's own robots.txt. On trycloudflare.com Cloudflare's edge
#: answers /robots.txt itself with its managed block when no tunnel is behind the name (seen
#: 2026-12-01 after a stop: 200 there, 530 everywhere else); with the tunnel up it adds the
#: origin's lines after that block. Only those lines show that the link reaches the listener.
_ORIGIN_ROBOTS = "User-agent: *\nDisallow: /"
_MANAGED_END = re.compile(r"#\s*END Cloudflare Managed Content", re.IGNORECASE)


def _reaches_origin(body: str) -> bool:
    """Whether a /robots.txt body ends with the listener's lines after Cloudflare's block."""
    return _MANAGED_END.split(body)[-1].strip().endswith(_ORIGIN_ROBOTS)


def _robots_ready(url: str, *, port: int = 443, verify: Any = True) -> bool:
    """Whether the tunnel reaches the listener: ``GET <url>/robots.txt``, sent to an address
    1.1.1.1 gave (TLS still checks the certificate against the host name), is a 200 that ends
    with the listener's own lines. ``port`` and ``verify`` are for tests."""
    import httpx

    host = url.removeprefix("https://")
    addresses = _doh_addresses(host)
    if not addresses:
        return False
    try:
        # A client, not `httpx.get`: in httpx 0.28 only a client's requests take
        # `extensions`, and `sni_hostname` makes TLS send and check the host name.
        with httpx.Client(timeout=5.0, follow_redirects=False, verify=verify) as client:
            response = client.get(
                f"https://{addresses[0]}:{port}/robots.txt", headers={"Host": host},
                extensions={"sni_hostname": host},
            )
    except Exception:  # noqa: BLE001 - not reachable yet
        return False
    return response.status_code == 200 and _reaches_origin(response.text)


def _quicktunnel(metrics_port: int) -> str | None:
    """What cloudflared's metrics server says its hostname is, or None before it says."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{metrics_port}/quicktunnel", timeout=1.0) as answer:
            body = answer.read(4096)
        value = json.loads(body).get("hostname")
    except (urllib.error.URLError, OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


def _clean_hostname(value: str) -> str:
    host = value.strip().lower()
    for scheme in ("https://", "http://"):
        host = host.removeprefix(scheme)
    return host.rstrip("/")


def _fresh_dir(path: Path) -> None:
    """``path`` as an empty folder of ours."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, mode=0o700)


def _write_config(folder: Path) -> Path:
    """The config file cloudflared reads, new in ``folder`` and holding only
    `CONFIG_TEXT`."""
    path = folder / CONFIG
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(CONFIG_TEXT)
    return path


class TunnelService:
    """One Quick Tunnel at a time, to a loopback port the share service names.

    ``binary`` says where the pinned cloudflared is (None when it is not installed).
    ``state_dir`` holds its working folder, its home folder and the registry. ``probe``,
    ``clock``, ``sleep`` and the timeouts are injectable so this runs without the core.
    ``on_exit`` is called, with no arguments and on no lock, when a tunnel that had come up
    ends without `stop`.
    """

    def __init__(
        self,
        binary: Callable[[], Path | None],
        state_dir: Path,
        *,
        probe: Callable[[str], bool] = _robots_ready,
        hostname: Callable[[int], str | None] = _quicktunnel,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        start_timeout: float = 60.0,
        ready_timeout: float = 30.0,
        poll_interval: float = 0.25,
        ready_interval: float = 1.0,
        confirm_timeout: float = 180.0,
        confirm_interval: float = 2.0,
        stop_grace: float = 3.0,
        environ: Mapping[str, str] | None = None,
        launcher: str | None = None,
    ) -> None:
        self._binary = binary
        self._state_dir = Path(state_dir)
        self._probe = probe
        self._hostname = hostname
        self._clock = clock
        self._sleep = sleep
        self._start_timeout = start_timeout
        self._ready_timeout = ready_timeout
        self._poll_interval = poll_interval
        self._ready_interval = ready_interval
        # How long an unconfirmed link keeps being tried after `start` returned it (choices).
        self._confirm_timeout = confirm_timeout
        self._confirm_interval = confirm_interval
        self._stop_grace = stop_grace
        self._environ = environ
        if launcher is None:
            launcher = "watch" if sys.platform == "darwin" else "direct"
        self._launcher = launcher
        self._lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._run: _Run | None = None
        self.on_exit: Callable[[], None] | None = None

    # -- state --------------------------------------------------------------------------------

    @property
    def url(self) -> str | None:
        """``https://<host>`` while a tunnel is up, else None."""
        with self._lock:
            run = self._run
            if run is None or not run.running() or run.stopped:
                return None
            return run.url

    def alive(self) -> bool:
        return self.url is not None

    def lines(self) -> str:
        """The last output lines, redacted."""
        with self._lock:
            run = self._run
        return run.detail() if run is not None else ""

    def reap(self) -> bool:
        return reap(self._state_dir, self._stop_grace)

    # -- start --------------------------------------------------------------------------------

    def start(self, origin_port: int) -> str:
        """Start a tunnel to ``http://127.0.0.1:<origin_port>`` and return its base URL.

        Blocks until cloudflared names its host, at most ``start_timeout`` seconds, then
        waits up to ``ready_timeout`` for the link to answer; a link not seen answering by
        then is returned anyway and confirmed later (`confirmed`). A tunnel already up for
        this port is returned as it is; one up for another port is stopped first.
        Raises `TunnelMissing` or `TunnelFailed`.
        """
        with self._start_lock:
            with self._lock:
                current = self._run
            if (
                current is not None
                and current.running()
                and not current.stopped
                and current.url
                and current.origin_port == origin_port
            ):
                return current.url
            if current is not None:
                self.stop()
            binary = self._binary()
            if binary is None or not Path(binary).is_file():
                raise TunnelMissing()
            run = _Run(origin_port)
            with self._lock:
                self._run = run
            deadline = self._clock() + self._start_timeout
            try:
                metrics_port = self._launch(run, Path(binary), origin_port)
                self._write_registry(run)
                host = self._await_hostname(run, metrics_port, deadline)
                # Again, now that it has run: a launcher that execs reads differently at first.
                self._write_registry(run)
                url = f"https://{host}"
                # Cloudflare says a new tunnel "may take some time to be reachable": a link
                # not confirmed in time is still the tunnel's, so it is returned, marked
                # unconfirmed, and confirmed in the background.
                confirmed = self._await_ready(
                    run, url, min(deadline, self._clock() + self._ready_timeout)
                )
                with self._lock:
                    if run.stopped:
                        raise TunnelFailed("stopped", run.detail())
                    if run.exited or not run.running():
                        raise TunnelFailed(self._exit_reason(run), self._final_detail(run))
                    run.url = url
                    run.confirmed = confirmed
            except BaseException:
                self._end(run)
                raise
            if not confirmed:
                self._confirm_later(run, url)
            log.info("internet share tunnel is up%s", "" if confirmed else ", not answering yet")
            return url

    def confirmed(self) -> bool:
        """Whether the running tunnel's link was seen answering."""
        with self._lock:
            run = self._run
            return bool(run is not None and run.url and run.confirmed)

    def _confirm_later(self, run: _Run, url: str) -> None:
        def keep_trying() -> None:
            end = self._clock() + self._confirm_timeout
            while self._clock() < end:
                with self._lock:
                    if run.stopped or self._run is not run:
                        return
                if self._probe(url):
                    with self._lock:
                        run.confirmed = True
                    return
                self._sleep(self._confirm_interval)

        threading.Thread(target=keep_trying, name="cogito-tunnel-confirm", daemon=True).start()

    def _launch(self, run: _Run, binary: Path, origin_port: int) -> int:
        cwd = self._state_dir / "run"
        home = self._state_dir / "home"
        try:
            self._state_dir.mkdir(parents=True, exist_ok=True)
            _fresh_dir(cwd)
            _fresh_dir(home)
            config = _write_config(cwd)
        except OSError as exc:
            raise TunnelFailed("start_failed", redact(str(exc))) from exc
        metrics_port = _free_port()
        argv = command(binary, origin_port, metrics_port, config)
        env = child_environment(home, self._environ)
        started = threading.Event()
        box: dict[str, Any] = {}

        def keep() -> None:
            # This thread lives as long as the process: PR_SET_PDEATHSIG fires when the
            # thread that started it ends, not the core.
            try:
                process, pid = self._popen(argv, cwd, env)
            except BaseException as exc:  # noqa: BLE001 - raised again on the caller's thread
                box["error"] = exc
                started.set()
                return
            run.process, run.pid = process, pid
            started.set()
            self._follow(run, process)

        threading.Thread(target=keep, name="cogito-tunnel", daemon=True).start()
        started.wait()
        if "error" in box:
            raise TunnelFailed("start_failed", redact(str(box["error"]))) from box["error"]
        return metrics_port

    def _popen(
        self, argv: list[str], cwd: Path, env: dict[str, str]
    ) -> tuple[subprocess.Popen[bytes], int]:
        common: dict[str, Any] = {
            "cwd": str(cwd),
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
        }
        if procs.IS_WINDOWS:
            process = subprocess.Popen(argv, creationflags=procs.NEW_GROUP, **common)
            procs.bind_to_this_process(process)
            return process, process.pid
        if self._launcher == "watch":
            return self._popen_watched(argv, common)
        process = subprocess.Popen(
            argv, start_new_session=True, preexec_fn=_die_with_parent, **common
        )
        return process, process.pid

    def _popen_watched(
        self, argv: list[str], common: dict[str, Any]
    ) -> tuple[subprocess.Popen[bytes], int]:
        # No PR_SET_PDEATHSIG here: the watcher must outlive the core long enough to stop
        # cloudflared, which it does on its own.
        read_end, write_end = os.pipe()
        try:
            process = subprocess.Popen(
                [sys.executable, "-I", "-c", _WATCH, str(os.getpid()), str(write_end), *argv],
                pass_fds=(write_end,),
                start_new_session=True,
                **common,
            )
        except BaseException:
            os.close(read_end)
            raise
        finally:
            os.close(write_end)
        try:
            ready, _, _ = select.select([read_end], [], [], 10.0)
            raw = os.read(read_end, 32) if ready else b""
        finally:
            os.close(read_end)
        pid = int(raw) if raw.strip().isdigit() else process.pid
        return process, pid

    def _read(self, run: _Run, stream: Any) -> None:
        """Keep the last lines, redacted, and the hostname cloudflared announces."""
        if stream is not None:
            try:
                for raw in iter(lambda: stream.readline(8192), b""):
                    text = raw.decode("utf-8", "replace").rstrip()
                    if run.announced is None and (found := _ANNOUNCED.search(text)):
                        with run.lines_lock:
                            run.announced = found.group(1)
                    line = redact(text)[:_LINE_CHARS]
                    if line:
                        with run.lines_lock:
                            run.lines.append(line)
            except (OSError, ValueError):
                pass
            finally:
                with contextlib.suppress(OSError):
                    stream.close()
        run.reader_done.set()

    def _follow(self, run: _Run, process: subprocess.Popen[bytes]) -> None:
        """Read its output, wait for the end, make sure cloudflared itself is gone, and tell
        the share service."""
        threading.Thread(
            target=self._read, args=(run, process.stdout), name="cogito-tunnel-out", daemon=True
        ).start()
        with contextlib.suppress(Exception):
            process.wait()
        # Under the macOS watcher the process waited for is the watcher. Should it die
        # first, its cloudflared would keep serving with nobody to stop it.
        if run.pid and run.pid != process.pid:
            self._end_cloudflared(run)
        gone = self._cloudflared_gone(run)
        with self._lock:
            was_up = run.url is not None and not run.stopped
            run.exited = True
            run.url = None
            current = self._run is run
        if current and gone:
            self._remove_registry()
        if was_up:
            log.info("internet share tunnel exited by itself (code %s)", process.returncode)
            callback = self.on_exit
            if callback is not None:
                try:
                    callback()
                except Exception:  # noqa: BLE001 - the share service's own error, not ours
                    log.warning("tunnel exit callback failed", exc_info=False)

    def _await_hostname(self, run: _Run, metrics_port: int, deadline: float) -> str:
        """The hostname cloudflared printed, once its metrics server names the same one.

        The output is the source: a pipe only this process reads. The metrics port is open
        to every local process, so a different answer there ends the start."""
        while True:
            self._check(run)
            with run.lines_lock:
                announced = run.announced
            value = self._hostname(metrics_port)
            if value:
                host = _clean_hostname(value)
                if not HOSTNAME.match(host):
                    raise TunnelFailed("bad_hostname", run.detail())
                if announced is not None:
                    if host != announced:
                        raise TunnelFailed("bad_hostname", run.detail())
                    return host
            if self._clock() >= deadline:
                raise TunnelFailed("timeout", run.detail())
            self._sleep(self._poll_interval)

    def _await_ready(self, run: _Run, url: str, deadline: float) -> bool:
        """True once the link answers; False when the deadline passes first."""
        while True:
            self._check(run)
            if self._probe(url):
                return True
            if self._clock() >= deadline:
                return False
            self._sleep(self._ready_interval)

    def _check(self, run: _Run) -> None:
        with self._lock:
            stopped = run.stopped
        if stopped:
            raise TunnelFailed("stopped", run.detail())
        if not run.running():
            raise TunnelFailed(self._exit_reason(run), self._final_detail(run))

    def _exit_reason(self, run: _Run) -> str:
        """`rate_limited` when cloudflared said Cloudflare refused the tunnel with a 429
        (seen 2026-12-01 after three tunnels in two minutes: "quick tunnel provisioning
        failed with status 429"), else `exited`."""
        run.reader_done.wait(1.0)
        return "rate_limited" if _RATE_LIMITED.search(run.detail()) else "exited"

    def _final_detail(self, run: _Run) -> str:
        # The reader may still hold the last lines it read.
        run.reader_done.wait(1.0)
        return run.detail()

    # -- stop ---------------------------------------------------------------------------------

    def stop(self) -> None:
        """Stop the tunnel: terminate, wait ``stop_grace`` seconds, kill. Idempotent, and it
        ends a start that is still waiting."""
        with self._lock:
            run = self._run
        if run is not None:
            self._end(run)

    def _end(self, run: _Run) -> None:
        with self._lock:
            already = run.stopped
            run.stopped = True
            run.url = None
            current = self._run is run
        process = run.process
        if not already and process is not None:
            if process.poll() is None:
                with contextlib.suppress(OSError):
                    process.terminate()
                try:
                    process.wait(self._stop_grace)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(OSError):
                        process.kill()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        process.wait(self._stop_grace)
            if run.pid and run.pid != process.pid:
                # The macOS watcher's cloudflared, also when the watcher went first.
                self._end_cloudflared(run)
            log.info("internet share tunnel stopped")
        # The registry is what lets the next core stop a cloudflared this one could not.
        if current and self._cloudflared_gone(run):
            self._remove_registry()

    def _end_cloudflared(self, run: _Run) -> None:
        """Stop cloudflared by its PID, only while that PID is still the same process."""
        if self._cloudflared_gone(run):
            return
        _end_pid(run.pid, self._stop_grace)

    def _cloudflared_gone(self, run: _Run) -> bool:
        if not run.pid:
            return True
        now = _identity(run.pid)
        # The start time alone: the executable reads differently before a launcher execs.
        return now is None or (run.identity is not None and now[0] != run.identity[0])

    # -- registry -----------------------------------------------------------------------------

    def _write_registry(self, run: _Run) -> None:
        identity = _identity(run.pid)
        owner = _identity(os.getpid())
        if identity is None:
            # Gone already; the wait for its hostname reports why.
            return
        run.identity = identity
        record = {
            "pid": run.pid,
            "started": identity[0],
            "executable": identity[1],
            "owner": os.getpid(),
            "owner_started": owner[0] if owner else "",
            "owner_executable": owner[1] if owner else "",
        }
        target = self._state_dir / REGISTRY
        temporary = self._state_dir / f".{REGISTRY}.{os.getpid()}"
        try:
            temporary.write_text(json.dumps(record), encoding="utf-8")
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
        except OSError:
            with contextlib.suppress(OSError):
                temporary.unlink()

    def _remove_registry(self) -> None:
        with contextlib.suppress(OSError):
            (self._state_dir / REGISTRY).unlink()
