"""Music and sound effects by ElevenLabs (elevenlabs.io/docs/api-reference/music/compose and
/text-to-sound-effects/convert, elevenlabs.io/pricing/api; read 2026-12-24): one key, one
model for music and another for effects, each charged by the minute made. The answer is the
file itself and gives no price, so what it cost is worked out from its length."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from cogito.config import secrets
from cogito.config.roles import AUDIO
from cogito.provider.media.base import EFFECT, Estimate, Made, MediaError, Order, Web

API = "https://api.elevenlabs.io/v1"
ID = "elevenlabs:audio"
#: Per minute, in US dollars.
MUSIC_RATE, EFFECT_RATE = 0.15, 0.12
_AFTER = "ElevenLabs may still end it and charge it."


class ElevenLabs:
    kinds = (AUDIO,)
    service = "elevenlabs"

    def __init__(self, web: Web) -> None:
        self._web = web

    @staticmethod
    def _key() -> str | None:
        return secrets.get("services", "elevenlabs")

    def owns(self, kind: str, model: str) -> bool:
        return model == ID

    def ready(self, kind: str) -> bool:
        return self._key() is not None

    def label(self, model: str) -> str:
        return "ElevenLabs"

    def models(self, kind: str) -> list[dict[str, Any]]:
        price = f"US${MUSIC_RATE} por minuto de música, US${EFFECT_RATE} de efectos"
        return [{"id": ID, "label": "ElevenLabs", "price": price}]

    def fit(self, order: Order) -> Order:
        prompt, notes = order.prompt, []
        if order.lyrics:
            prompt = f"{prompt}\n\nLyrics:\n{order.lyrics}"
        least, most = (1, 30) if order.style == EFFECT else (3, 600)
        seconds = order.seconds or (0 if order.style == EFFECT else 30)
        fitted = seconds and max(least, min(most, seconds))
        if fitted != seconds:
            notes.append(f"{seconds} s is not made by this model; {fitted} s was used")
        return order.noting(*notes, prompt=prompt, lyrics="", seconds=fitted)

    def estimate(self, order: Order) -> Estimate:
        if order.style == EFFECT:
            # With no length asked it chooses one: said at the longest.
            return Estimate((order.seconds or 30) / 60 * EFFECT_RATE, "por minuto")
        return Estimate(order.seconds / 60 * MUSIC_RATE, "por minuto")

    def make(self, order: Order, stopped: Callable[[], bool]) -> Made:
        key = self._key()
        if key is None:
            raise MediaError("ElevenLabs is not connected; the person connects it with /connect")
        if order.style == EFFECT:
            path = "/sound-generation"
            body: dict[str, Any] = {"text": order.prompt, "model_id": "eleven_text_to_sound_v3"}
            if order.seconds:
                body["duration_seconds"] = order.seconds
        else:
            path = "/music"
            body = {
                "prompt": order.prompt, "model_id": "music_v2_5",
                "music_length_ms": order.seconds * 1000,
            }
        answer = self._web.long(stopped, _AFTER, lambda: self._web.ask(
            "POST", API + path, headers={"xi-api-key": key}, json=body, timeout=900.0
        ))
        mime = answer.headers.get("content-type", "audio/mpeg").split(";")[0].strip()
        if not mime.startswith("audio/"):
            raise MediaError("what ElevenLabs gave is not sound")
        return Made(answer.content, mime, self.estimate(order).amount)
