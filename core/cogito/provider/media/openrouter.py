"""Pictures, video and sound (not speech: `speech`) by OpenRouter, with the key it is already
connected with: every model it lists for them, one request shape for each (openrouter.ai/docs/
guides/overview/multimodal/image-generation, /video-generation and /tts, read 2026-12-24).
It charges the person's account."""

from __future__ import annotations

import contextlib
import re
import time
import uuid
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlparse

from cogito.config import secrets
from cogito.config.roles import AUDIO, IMAGE, VIDEO
from cogito.provider.media.base import (
    EFFECT,
    Estimate,
    Held,
    Made,
    MediaError,
    Order,
    Web,
    decoded,
    mapping,
    number,
    plain_name,
)

API = "https://openrouter.ai/api/v1"
#: Between two looks at a video being made: its docs ask for 10 to 30 s.
POLL = 10.0
_AFTER = "OpenRouter goes on with it and charges it."


def _values(descriptor: Any) -> list[Any]:
    return list(mapping(descriptor).get("values") or [])


def video_rate(skus: Mapping[str, Any], resolution: str, audio: bool | None) -> tuple[float, str]:
    """The price of a second and the SKU it comes from: the most specific one that fits, and
    of those the dearest, so an estimate errs on the high side. A SKU that names no
    resolution is the one for those without their own. (0, "") when none is by the second."""
    found: list[tuple[bool, float, str]] = []
    wanted = resolution.lower()
    for name, raw in skus.items():
        key, value = name.lower(), number(raw)
        if value is None or "second" not in key or key.startswith("minimum"):
            continue
        if any(word in key for word in ("input", "reference")):
            continue
        said = re.search(r"(\d{3,4}p|\dk)", key)
        if said and said.group(1) != wanted:
            continue
        if audio is not None and "audio" in key and ("without_audio" in key) == audio:
            continue
        found.append((bool(said), value / 100 if "cents" in key else value, name))
    if not found:
        return 0.0, ""
    best = max(exact for exact, _, _ in found)
    return max((value, name) for exact, value, name in found if exact == best)


#: Of its speech models, the ones that read the words as a description of any sound instead
#: of saying them aloud (its /tts page, "Non-Speech Prompts").
_SOUND = re.compile(r"/seed-audio-")
#: The longest such a sound can be, by the model's own page.
_SOUND_SECONDS = {"bytedance-seed/seed-audio-1-5": 360}
_SOUND_USUAL = 120


class OpenRouter:
    kinds = (IMAGE, VIDEO, AUDIO)
    service = "openrouter"

    def __init__(self, web: Web) -> None:
        self._web = web
        self._held = Held()

    @staticmethod
    def _key() -> str | None:
        return secrets.get("services", "openrouter")

    def owns(self, kind: str, model: str) -> bool:
        return kind in self.kinds and "/" in model

    def ready(self, kind: str) -> bool:
        return self._key() is not None

    def _rows(self, kind: str) -> list[dict[str, Any]]:
        def ask() -> list[dict[str, Any]]:
            if kind == AUDIO:
                rows = self._web.json(
                    "GET", API + "/models", params={"output_modalities": "speech"}
                ).get("data")
                return [
                    row for row in rows or []
                    if isinstance(row, dict) and _SOUND.search(str(row.get("id")))
                ]
            # The lists are public; the key is not sent for them.
            path = "/images/models" if kind == IMAGE else "/videos/models"
            rows = [
                row for row in self._web.json("GET", API + path).get("data") or []
                if isinstance(row, dict) and row.get("id")
            ]
            # One that needs a picture or a clip to start from cannot be asked with words.
            return [
                row for row in rows
                if set(row.get("required_input_modalities") or ["text"]) <= {"text"}
            ]

        return self._held.get(kind, ask)

    def _row(self, kind: str, model: str) -> dict[str, Any]:
        for row in self._rows(kind):
            if row["id"] == model:
                return row
        raise MediaError(f"OpenRouter no longer offers {model}")

    def label(self, model: str) -> str:
        """Its name in the lists already read: `fit` read them before anything is shown."""
        rows = (row for kind in self.kinds for row in self._held.seen(kind) or [])
        return next(
            (plain_name(row.get("name"), model) for row in rows if row.get("id") == model), model
        )

    def models(self, kind: str) -> list[dict[str, Any]]:
        found = []
        for row in self._rows(kind):
            price = ""
            if kind == VIDEO:
                rate, _ = video_rate(mapping(row.get("pricing_skus")), "", None)
                price = f"US${rate:.2f} por segundo" if rate else ""
            elif kind == AUDIO:
                rate = self._second(row)
                price = f"US${rate:.4f} por segundo" if rate else ""
            elif str(row["id"]).endswith(":free"):
                price = "gratis"
            found.append({
                "id": row["id"], "label": str(row.get("name") or row["id"]), "price": price
            })
        return found

    @staticmethod
    def _second(row: Mapping[str, Any]) -> float:
        """A sound model's price for a second of what it makes."""
        return number(mapping(row.get("pricing")).get("completion")) or 0.0

    def fit(self, order: Order) -> Order:
        row, notes = self._row(order.kind, order.model), []
        if order.kind == AUDIO:
            said = [order.prompt]
            if order.style == EFFECT:
                said.append("Only the sound: no voices, no music.")
            if order.lyrics:
                said.append(f"Sung words:\n{order.lyrics}")
            seconds = min(order.seconds or 30, _SOUND_SECONDS.get(order.model, _SOUND_USUAL))
            said.append(f"About {seconds} seconds long.")
            return order.noting(prompt="\n".join(said), lyrics="", seconds=seconds)
        takes = mapping(row.get("supported_parameters"))
        video = order.kind == VIDEO
        shapes = (
            row.get("supported_aspect_ratios") or [] if video
            else _values(takes.get("aspect_ratio"))
        )
        sizes = (
            row.get("supported_resolutions") or [] if video else _values(takes.get("resolution"))
        )
        shape = order.aspect_ratio
        if shape and shape not in shapes:
            notes.append(f"aspect ratio {shape} is not made by this model; its own was used")
            shape = ""
        wanted = order.resolution.lower()
        size = next((str(size) for size in sizes if str(size).lower() == wanted), "")
        if wanted and not size:
            notes.append(f"resolution {wanted} is not made by this model; its own was used")
        seconds = order.seconds if video else 0
        lengths = sorted(int(n) for n in row.get("supported_durations") or [] if number(n))
        if video and lengths:
            asked = seconds or lengths[0]
            seconds = min(lengths, key=lambda n: (abs(n - asked), n))
            if order.seconds and seconds != order.seconds:
                notes.append(f"{order.seconds} s is not made by this model; {seconds} s was used")
        return order.noting(
            *notes, aspect_ratio=shape, resolution=size, seconds=seconds,
            audio=order.audio if row.get("generate_audio") is not None else None,
        )

    def estimate(self, order: Order) -> Estimate:
        if order.kind == AUDIO:
            rate = self._second(self._row(AUDIO, order.model))
            if not rate:
                return Estimate(None, "el costo se conoce al terminar")
            return Estimate(rate * order.seconds, "por segundo")
        if order.kind == VIDEO:
            row = self._row(VIDEO, order.model)
            skus = mapping(row.get("pricing_skus"))
            sizes = row.get("supported_resolutions") or [""]
            # With no size asked, the dearest it may choose.
            rate, name = max(
                video_rate(skus, str(size), order.audio)
                for size in ([order.resolution] if order.resolution else sizes)
            )
            if not rate or not order.seconds:
                return Estimate(None, "el costo se conoce al terminar")
            amount = rate * order.seconds
            for key, raw in skus.items():
                least = number(raw)
                if "minimum" in key and least is not None:
                    amount = max(amount, least / 100 if "cents" in key else least)
            return Estimate(amount, name)
        lines = self._held.get(f"price {order.model}", lambda: self._image_prices(order.model))
        by = lambda unit: [x for x in lines if x.get("unit") == unit]  # noqa: E731
        size = order.resolution.lower()
        exact = [x for x in by("image") if str(x.get("variant") or "").lower() == size]
        costs = [cost for x in exact or by("image") if (cost := number(x.get("cost_usd")))]
        if costs:
            return Estimate(max(costs), "por imagen")
        costs = [cost for x in by("megapixel") if (cost := number(x.get("cost_usd")))]
        if costs:
            pixels = {"512": 0.26, "1k": 1.05, "1.5k": 2.4, "2k": 4.2, "4k": 16.8}
            return Estimate(max(costs) * pixels.get(size, 1.05), "por megapixel")
        if order.model.endswith(":free"):
            return Estimate(0.0)
        rates = [cost for x in lines if (cost := number(x.get("cost_usd")))]
        if rates:
            return Estimate(
                None, f"se cobra por tokens (US${max(rates) * 1e6:.2f} por millón); "
                "el total se sabe al terminar",
            )
        return Estimate(None, "el costo se conoce al terminar")

    def _image_prices(self, model: str) -> list[Mapping[str, Any]]:
        answer = self._web.json("GET", f"{API}/images/models/{model}/endpoints")
        return [
            line
            for endpoint in answer.get("endpoints") or []
            for line in mapping(endpoint).get("pricing") or []
            if str(mapping(line).get("billable", "")).startswith("output")
        ]

    def make(self, order: Order, stopped: Callable[[], bool]) -> Made:
        key = self._key()
        if key is None:
            raise MediaError("OpenRouter is not connected; the person connects it with /connect")
        if order.kind == AUDIO:
            return self._sound(order, key, stopped)
        body: dict[str, Any] = {"model": order.model, "prompt": order.prompt}
        if order.aspect_ratio:
            body["aspect_ratio"] = order.aspect_ratio
        if order.resolution:
            body["resolution"] = order.resolution
        if order.kind == IMAGE:
            answer = self._web.long(stopped, _AFTER, lambda: self._web.json(
                "POST", f"{API}/images", key=key, json=body, timeout=600.0
            ))
            images = answer.get("data") or []
            if not images:
                raise MediaError("no picture came back")
            mime = str(images[0].get("media_type") or "image/png")
            return Made(
                decoded(images[0].get("b64_json"), "picture"), mime,
                number(mapping(answer.get("usage")).get("cost")),
            )
        if order.seconds:
            body["duration"] = order.seconds
        if order.audio is not None:
            body["generate_audio"] = order.audio
        # The same id makes a second try the same order, never another charge.
        order_id = {"Idempotency-Key": str(uuid.uuid4())}
        job = self._web.again(stopped, lambda: self._web.json(
            "POST", f"{API}/videos", key=key, json=body, headers=order_id, timeout=120.0
        ))
        where, since = _own(job.get("polling_url")), time.monotonic()
        while job.get("status") not in ("completed", "failed", "cancelled", "expired"):
            self._web.wait(POLL, stopped, since, job.get("id"), _AFTER)
            job = self._web.look(stopped, where, key=key)
        if job["status"] != "completed":
            raise MediaError(f"the video was not made ({job['status']}): {job.get('error') or ''}")
        links = job.get("unsigned_urls") or []
        if not links:
            raise MediaError("the video is done and this key may not download it")
        answer = self._web.download(_own(links[0]), stopped, key)
        mime = answer.headers.get("content-type", "video/mp4").split(";")[0].strip()
        return Made(answer.content, mime, number(mapping(job.get("usage")).get("cost")))


    def _sound(self, order: Order, key: str, stopped: Callable[[], bool]) -> Made:
        body = {"model": order.model, "input": order.prompt, "response_format": "mp3"}
        answer = self._web.long(stopped, _AFTER, lambda: self._web.ask(
            "POST", f"{API}/audio/speech", key=key, json=body, timeout=600.0
        ))
        mime = answer.headers.get("content-type", "audio/mpeg").split(";")[0].strip()
        if not mime.startswith("audio/"):
            raise MediaError("what OpenRouter gave is not sound")
        cost = None
        if made := answer.headers.get("x-generation-id"):
            # The file comes alone; what it cost is asked for apart.
            with contextlib.suppress(MediaError):
                said = self._web.json("GET", f"{API}/generation", key=key, params={"id": made})
                cost = number(mapping(said.get("data")).get("total_cost"))
        return Made(answer.content, mime, cost)


def _own(url: Any) -> str:
    """An address OpenRouter gave, only when it is its own: the key goes there."""
    found = urlparse(str(url or ""))
    host = found.hostname or ""
    if found.scheme != "https" or not (
        host == "openrouter.ai" or host.endswith(".openrouter.ai")
    ):
        raise MediaError("OpenRouter gave an address that is not its own")
    return str(url)
