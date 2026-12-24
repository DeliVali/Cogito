"""What every maker of pictures, video and 3D models shares: an order, its price, what came
back, and asking a service over https without the key ever leaving for another address."""

from __future__ import annotations

import base64
import binascii
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

#: The local server's name in `roles.toml`.
LOCAL = "local"
#: What `Order.style` says of sound: a song or music, or an effect.
MUSIC, EFFECT = "music", "effect"
#: A list is asked again after this long: prices and models change by the day.
FRESH = 600.0
#: A job with no end by then is reported, with its id, instead of waited for.
MAX_SECONDS = 30 * 60
MAX_BYTES = 512 * 1024 * 1024
_EXTENSIONS = {
    "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/svg+xml": "svg",
    "image/gif": "gif", "video/mp4": "mp4", "video/webm": "webm", "video/x-msvideo": "avi",
    "model/gltf-binary": "glb", "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/wav": "wav",
    "audio/x-wav": "wav", "audio/wave": "wav", "audio/ogg": "ogg", "audio/flac": "flac",
}


class MediaError(Exception):
    """Why nothing was made, for the person and the model. ``passing``: asking the same again
    may work (no answer, too many requests, a service that is down)."""

    def __init__(self, message: str, *, passing: bool = False) -> None:
        super().__init__(message)
        self.passing = passing


@dataclass(frozen=True, slots=True)
class Estimate:
    """US dollars, and how they come out; ``amount`` None when it cannot be known before."""

    amount: float | None
    how: str = ""
    #: The same in the service's own credits, where it counts in those.
    credits: float | None = None

    def text(self) -> str:
        if self.amount is None:
            return self.how or "el costo se conoce al terminar"
        if not self.amount:
            return self.how or "gratis"
        return f"≈ US${self.amount:.2f}" if self.amount >= 0.005 else f"≈ US${self.amount:.4f}"


@dataclass(frozen=True, slots=True)
class Made:
    data: bytes
    mime: str
    #: US dollars, as the service reported them.
    cost: float | None = None
    #: What it cost in the service's own credits, where those have no price in money.
    credits: str = ""

    @property
    def extension(self) -> str:
        return _EXTENSIONS.get(self.mime, "bin")


@dataclass(frozen=True, slots=True)
class Order:
    """What is asked for, after `Media.fit` made it something the model takes."""

    kind: str
    model: str
    prompt: str
    aspect_ratio: str = ""
    resolution: str = ""
    seconds: int = 0
    audio: bool | None = None
    #: Sound: `MUSIC` or `EFFECT`, and a song's words.
    style: str = ""
    lyrics: str = ""
    #: Speech: who says it, how fast, how, and a dialogue's lines as ``(voice, text)``.
    voice: str = ""
    speed: float = 0.0
    instructions: str = ""
    lines: tuple[tuple[str, str], ...] = ()
    #: A picture to start from (3D), read from the project.
    image: bytes | None = None
    image_mime: str = ""
    notes: tuple[str, ...] = field(default=())

    def noting(self, *notes: str, **changes: Any) -> Order:
        return replace(self, notes=(*self.notes, *notes), **changes)


class Maker(Protocol):
    """One source of models. ``kinds`` are the places it can take."""

    kinds: tuple[str, ...]
    #: Whose key pays (`config.services`); "" for one on this computer.
    service: str

    def owns(self, kind: str, model: str) -> bool: ...
    def ready(self, kind: str) -> bool: ...
    def models(self, kind: str) -> list[dict[str, Any]]: ...
    def label(self, model: str) -> str: ...
    def fit(self, order: Order) -> Order: ...
    def estimate(self, order: Order) -> Estimate: ...
    def make(self, order: Order, stopped: Callable[[], bool]) -> Made: ...


def number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def decoded(data: Any, what: str) -> bytes:
    try:
        return base64.b64decode(str(data or ""), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise MediaError(f"the {what} that came back could not be read") from exc


class Web:
    """Requests to a maker's service, and waiting for its jobs."""

    def __init__(
        self, client: httpx.Client | None = None, pause: Callable[[float], None] = time.sleep
    ) -> None:
        self._client = client
        self._pause = pause

    def ask(
        self, method: str, url: str, *, key: str | None = None, timeout: float = 30.0,
        headers: Mapping[str, str] | None = None, **request: Any,
    ) -> httpx.Response:
        if self._client is None:
            self._client = httpx.Client(follow_redirects=False)
        sent = {**({"Authorization": f"Bearer {key}"} if key else {}), **(headers or {})}
        host = urlparse(url).netloc
        try:
            answer = self._client.request(
                method, url, headers=sent, timeout=timeout, **request
            )
        except httpx.HTTPError as exc:
            raise MediaError(
                f"{host} did not answer: {type(exc).__name__} {exc}", passing=True
            ) from exc
        if answer.status_code >= 400:
            from cogito.provider import connect

            said = connect.refused(urlparse(url).path, answer, None).failure.message
            raise MediaError(
                f"{host} answered {answer.status_code}: {said or 'no reason'}",
                passing=answer.status_code in (408, 429, 500, 502, 503, 504),
            )
        return answer

    def json(self, method: str, url: str, **request: Any) -> dict[str, Any]:
        try:
            found = self.ask(method, url, **request).json()
        except ValueError as exc:
            raise MediaError(f"{urlparse(url).netloc} gave an answer that is not JSON") from exc
        if not isinstance(found, dict):
            raise MediaError(f"{urlparse(url).netloc} gave an answer that could not be read")
        return found

    def answers(self, url: str) -> httpx.Response | None:
        """A quick look at a server on this machine."""
        try:
            return self.ask("GET", url, timeout=1.5)
        except MediaError:
            return None

    def long(
        self, stopped: Callable[[], bool], after: str, call: Callable[[], Any]
    ) -> Any:
        """``call``, one request that takes minutes, given up on as soon as the person stops."""
        got: list[Any] = []
        failed: list[Exception] = []

        def run() -> None:
            try:
                got.append(call())
            except Exception as exc:  # noqa: BLE001 - raised again below
                failed.append(exc)

        thread = threading.Thread(target=run, name="media", daemon=True)
        thread.start()
        while thread.is_alive():
            if stopped():
                raise MediaError(f"stopped. {after}".strip())
            thread.join(0.2)
        if failed:
            raise failed[0]
        return got[0]

    def again(self, stopped: Callable[[], bool], call: Callable[[], Any]) -> Any:
        """``call``, asked again for about a minute while what fails is passing. For what is
        safe to repeat: a job already paid for is not lost to one dropped request."""
        for tries in range(6):
            try:
                return call()
            except MediaError as exc:
                if not exc.passing or tries == 5 or stopped():
                    raise
            for _ in range(2**tries * 5):
                if stopped():
                    break
                self._pause(0.2)
        raise AssertionError("unreachable")

    def look(self, stopped: Callable[[], bool], url: str, **request: Any) -> dict[str, Any]:
        """How a job goes."""
        return self.again(stopped, lambda: self.json("GET", url, **request))

    def wait(
        self, seconds: float, stopped: Callable[[], bool], since: float, job: Any, after: str
    ) -> None:
        """Between two looks at a job."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if stopped():
                raise MediaError(f"stopped (job {job}). {after}".strip())
            self._pause(min(0.2, seconds))
        if time.monotonic() - since > MAX_SECONDS:
            raise MediaError(f"no end in {MAX_SECONDS // 60} minutes (job {job})")

    def download(
        self, url: Any, stopped: Callable[[], bool] = lambda: False, key: str | None = None
    ) -> httpx.Response:
        """A file at the address a service gave. ``key`` only for one that is its own."""
        if urlparse(str(url or "")).scheme != "https":
            raise MediaError("the service gave no address to download it from")
        answer = self.again(
            stopped, lambda: self.ask("GET", str(url), key=key, timeout=600.0)
        )
        if len(answer.content) > MAX_BYTES:
            raise MediaError("the file is too large to keep")
        return answer


class Held:
    """What a service listed, kept for `FRESH` seconds."""

    def __init__(self) -> None:
        self._held: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, name: str, ask: Callable[[], Any]) -> Any:
        with self._lock:
            held = self._held.get(name)
        if held is not None and time.monotonic() - held[0] < FRESH:
            return held[1]
        found = ask()
        with self._lock:
            self._held[name] = (time.monotonic(), found)
        return found

    def seen(self, name: str) -> Any:
        """What was kept, however old, without asking."""
        with self._lock:
            held = self._held.get(name)
        return held[1] if held is not None else None


def plain_name(name: Any, model: str) -> str:
    """«Seedream 5.5» for «ByteDance: Seedream 5.5», or the id of one with no name."""
    return str(name or "").partition(": ")[2] or str(name or "") or model


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
