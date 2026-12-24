"""Pictures and video with an OpenAI or xAI key, asked of each company's own API.

- OpenAI (developers.openai.com/api/docs/guides/image-generation and /pricing, read
  2026-12-24): pictures only. It charges by the token, so what one costs is worked out from
  the answer's ``usage`` and cannot be said before. Its video API ended on 2026-09-24 and its
  speech one ends on 2027-01-06, so neither is here.
- xAI (docs.grok.com/developers/rest-api-reference/inference/images and /videos,
  /developers/pricing, read 2026-12-24): each has one price and each answer says what it
  charged. A video is a job to ask about; there is no way to stop one, and one its rules
  block is charged too.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

from cogito.config import secrets
from cogito.config.roles import IMAGE, VIDEO
from cogito.provider.media.base import (
    Estimate,
    Made,
    MediaError,
    Order,
    Web,
    decoded,
    mapping,
    number,
)
from cogito.provider.responses_api import TICKS


def nearest(asked: str, offered: tuple[str, ...]) -> str:
    """The size asked for, or "" when it is not one of these."""
    return next((one for one in offered if one.lower() == asked.lower()), "")


class _Direct:
    kinds: tuple[str, ...] = ()
    service = name = API = ""
    #: By kind: the model's own id, its name, and its price in US dollars, if it has one.
    MODELS: Mapping[str, Mapping[str, tuple[str, float | None]]] = {}
    UNIT: Mapping[str, str] = {}

    def __init__(self, web: Web) -> None:
        self._web = web

    def _key(self) -> str | None:
        return secrets.get("services", self.service)

    def _need_key(self) -> str:
        if key := self._key():
            return key
        raise MediaError(f"{self.name} is not connected; the person connects it with /connect")

    def _of(self, order: Order) -> tuple[str, float | None]:
        try:
            return self.MODELS[order.kind][order.model.partition(":")[2]]
        except KeyError:
            raise MediaError(f"{self.name} no longer offers {order.model}") from None

    def owns(self, kind: str, model: str) -> bool:
        return kind in self.kinds and model.startswith(f"{self.service}:")

    def ready(self, kind: str) -> bool:
        return self._key() is not None

    def label(self, model: str) -> str:
        name = model.partition(":")[2]
        return next((rows[name][0] for rows in self.MODELS.values() if name in rows), model)

    def models(self, kind: str) -> list[dict[str, Any]]:
        return [
            {"id": f"{self.service}:{model}", "label": label,
             "price": f"US${price:.2f} {self.UNIT[kind]}" if price else "se cobra por tokens"}
            for model, (label, price) in self.MODELS[kind].items()
        ]


class OpenAIImages(_Direct):
    kinds = (IMAGE,)
    service, name, API = "openai", "OpenAI", "https://api.openai.com/v1"
    MODELS = {IMAGE: {
        "gpt-image-2.6-flare": ("GPT Image 2.6 Flare", None),
        "gpt-image-2.6-sunburst": ("GPT Image 2.6 Sunburst", None),
    }}
    #: US dollars for a million tokens: words in, pictures in, pictures out.
    RATES = (5.0, 8.0, 30.0)

    def fit(self, order: Order) -> Order:
        self._of(order)
        if order.resolution and order.resolution.lower() not in self._LONG:
            return order.noting(
                f"resolution {order.resolution} is not made by this model; its own was used",
                resolution="",
            )
        return order

    #: The long side of a picture. It takes any size on multiples of 16, up to 3840 a side,
    #: 8,294,400 pixels and 3:1.
    _LONG = {"": 1536, "1k": 1536, "1.5k": 1536, "2k": 2048, "4k": 3840}

    @classmethod
    def size(cls, order: Order) -> str:
        """``auto`` when neither a shape nor a size was asked for."""
        if not order.aspect_ratio and not order.resolution:
            return "auto"
        wide, _, tall = (order.aspect_ratio or "1:1").partition(":")
        w, h = number(wide) or 1.0, number(tall) or 1.0
        shape = max(1 / 3, min(3.0, w / h))
        long = cls._LONG[order.resolution.lower()]
        if shape == 1 and long == 1536:
            long = 1024
        width, height = (long, long / shape) if shape >= 1 else (long * shape, long)
        shrink = min(1.0, (8_294_400 / (width * height)) ** 0.5)
        grow = max(1.0, (655_360 / (width * height)) ** 0.5)
        sides = [int(side * shrink * grow) for side in (width, height)]
        return "x".join(str(side // 16 * 16 + (16 if grow > 1 else 0)) for side in sides)

    def estimate(self, order: Order) -> Estimate:
        return Estimate(
            None, f"se cobra por tokens (US${self.RATES[2]:.0f} por millón); "
            "el total se sabe al terminar",
        )

    def make(self, order: Order, stopped: Callable[[], bool]) -> Made:
        self._of(order)
        body = {
            "model": order.model.partition(":")[2], "prompt": order.prompt, "n": 1,
            "size": self.size(order), "output_format": "png",
        }
        answer = self._web.long(
            stopped, "OpenAI goes on with it and charges it.",
            lambda key=self._need_key(): self._web.json(
                "POST", f"{self.API}/images/generations", key=key, json=body, timeout=600.0
            ),
        )
        images = answer.get("data") or []
        if not images:
            raise MediaError("no picture came back")
        usage = mapping(answer.get("usage"))
        took = mapping(usage.get("input_tokens_details"))
        counts = (
            number(took.get("text_tokens", usage.get("input_tokens"))) or 0.0,
            number(took.get("image_tokens")) or 0.0, number(usage.get("output_tokens")) or 0.0,
        )
        cost = sum(n * rate for n, rate in zip(counts, self.RATES, strict=True)) / 1e6
        return Made(decoded(images[0].get("b64_json"), "picture"), "image/png", cost or None)


class XAI(_Direct):
    kinds = (IMAGE, VIDEO)
    service, name, API = "xai", "xAI", "https://api.grok.com/v1"
    MODELS = {
        IMAGE: {
            "grok-imagine-image-2.0": ("Grok Imagine 2.0", 0.04),
            "grok-imagine-image": ("Grok Imagine", 0.02),
        },
        VIDEO: {
            "grok-imagine-video-1.5": ("Grok Imagine Video 1.5", 0.08),
            "grok-imagine-video-1.5-lite": ("Grok Imagine Video 1.5 Lite", 0.02),
            "grok-imagine-video": ("Grok Imagine Video", 0.05),
        },
    }
    UNIT = {IMAGE: "por imagen", VIDEO: "por segundo"}
    POLL = 5.0
    _SHAPES = {
        IMAGE: ("1:1", "3:4", "4:3", "9:16", "16:9", "2:3", "3:2", "9:19.5", "19.5:9", "9:20",
                "20:9", "1:2", "2:1", "21:9", "5:2"),
        VIDEO: ("1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9", "5:2"),
    }
    _SIZES = {IMAGE: ("1k", "1.5k", "2k"), VIDEO: ("480p", "720p", "1080p")}

    def fit(self, order: Order) -> Order:
        self._of(order)
        notes = []
        shape = nearest(order.aspect_ratio, self._SHAPES[order.kind])
        if order.aspect_ratio and not shape:
            notes.append(f"aspect ratio {order.aspect_ratio} is not made by this model; "
                         "its own was used")
        sizes = self._SIZES[order.kind]
        if order.model == "xai:grok-imagine-video":
            sizes = sizes[:2]
        size = nearest(order.resolution, sizes)
        if order.resolution and not size:
            notes.append(f"resolution {order.resolution} is not made by this model; "
                         "its own was used")
        seconds = 0
        if order.kind == VIDEO:
            seconds = max(1, min(15, order.seconds or 8))
            if order.seconds and seconds != order.seconds:
                notes.append(f"{order.seconds} s is not made by this model; {seconds} s was used")
        return order.noting(
            *notes, aspect_ratio=shape, resolution=size, seconds=seconds, audio=None
        )

    def estimate(self, order: Order) -> Estimate:
        price = self._of(order)[1] or 0.0
        return Estimate(price * (order.seconds or 1), self.UNIT[order.kind])

    def make(self, order: Order, stopped: Callable[[], bool]) -> Made:
        self._of(order)
        key = self._need_key()
        body: dict[str, Any] = {
            "model": order.model.partition(":")[2], "prompt": order.prompt,
            **({"aspect_ratio": order.aspect_ratio} if order.aspect_ratio else {}),
            **({"resolution": order.resolution} if order.resolution else {}),
        }
        after = "xAI goes on with it and charges it."
        if order.kind == IMAGE:
            body["response_format"] = "b64_json"
            answer = self._web.long(stopped, after, lambda: self._web.json(
                "POST", f"{self.API}/images/generations", key=key, json=body, timeout=600.0
            ))
            images = answer.get("data") or []
            if not images:
                raise MediaError("no picture came back")
            mime = str(images[0].get("mime_type") or "image/jpeg")
            return Made(decoded(images[0].get("b64_json"), "picture"), mime, _cost(answer))
        body["duration"] = order.seconds
        job = str(self._web.json(
            "POST", f"{self.API}/videos/generations", key=key, json=body, timeout=120.0
        ).get("request_id") or "")
        if not job.replace("-", "").isalnum():
            raise MediaError("xAI gave no job to ask about")
        since = time.monotonic()
        while True:
            self._web.wait(self.POLL, stopped, since, job, after)
            said = self._web.look(stopped, f"{self.API}/videos/{job}", key=key)
            if said.get("status") == "failed":
                why = mapping(said.get("error")).get("message") or "no reason"
                raise MediaError(f"the video was not made: {why}")
            if said.get("status") == "done":
                break
        video = mapping(said.get("video"))
        if video.get("respect_moderation") is False or not video.get("url"):
            cost = _cost(said)
            raise MediaError(
                "xAI's rules blocked the video, which it charges all the same"
                + (f" (US${cost:.2f})" if cost else "")
            )
        return Made(self._web.download(video["url"], stopped).content, "video/mp4", _cost(said))


def _cost(answer: Mapping[str, Any]) -> float | None:
    ticks = number(mapping(answer.get("usage")).get("cost_in_usd_ticks"))
    return None if ticks is None else ticks / TICKS
