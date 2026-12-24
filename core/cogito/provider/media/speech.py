"""Text said aloud and kept as a file. A model has many voices and each line uses one, so a
dialogue is one request per line, joined here: every model can do it, not only the few that
take several speakers at once.

- OpenRouter (openrouter.ai/docs/guides/overview/multimodal/tts, read 2026-12-24):
  `/audio/speech/models` says each model's voices, speeds, formats and longest text, and
  `/models` its price; `/audio/speech` answers with the sound itself.
- A server on this machine that speaks OpenAI's `/v1/audio/speech` and lists its voices at
  `/v1/audio/voices`, as Kokoro-FastAPI does (github.com/remsky/Kokoro-FastAPI, Apache 2.0,
  port 8880). `roles.toml`: ``voice_url``.
"""

from __future__ import annotations

import contextlib
import io
import re
import wave
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from cogito.config import roles, secrets
from cogito.config.roles import VOICE
from cogito.provider.media.base import (
    LOCAL,
    Estimate,
    Held,
    Made,
    MediaError,
    Order,
    Web,
    mapping,
    number,
)
from cogito.provider.media.openrouter import API

_AFTER = "What was already said is charged."
#: What each asks for, best first: `pcm` is wrapped as WAV here.
_FORMATS = ("mp3", "wav", "pcm")
#: The rate of raw samples when the answer does not say it, which is what these models use.
_RATE = 24_000
#: The longest text sent at once where the service states no limit.
_PIECE = 3000


@dataclass(frozen=True, slots=True)
class Traits:
    """What a model lets one choose. ``voices`` empty when it publishes none."""

    voices: tuple[str, ...] = ()
    #: Whether a voice must be named.
    needs_voice: bool = False
    speed: tuple[float, float] | None = None
    instructions: bool = False
    languages: tuple[str, ...] = ()
    formats: tuple[str, ...] = ("mp3",)
    longest: int = _PIECE

    def as_dict(self) -> dict[str, Any]:
        return {
            "voices": list(self.voices), "speed": list(self.speed) if self.speed else None,
            "instructions": self.instructions, "languages": list(self.languages),
        }


def pieces(text: str, longest: int) -> list[str]:
    """``text`` in parts no longer than ``longest``, cut where a sentence ends."""
    out: list[str] = []
    for part in re.split(r"(?<=[.!?…])\s+|\n+", text.strip()):
        while len(part) > longest:
            cut = part.rfind(" ", 0, longest)
            cut = cut if cut > 0 else longest
            out.append(part[:cut])
            part = part[cut:].strip()
        if out and len(out[-1]) + len(part) < longest:
            out[-1] = f"{out[-1]} {part}"
        elif part:
            out.append(part)
    return [part for part in out if part.strip()]


def _samples(data: bytes, mime: str) -> tuple[bytes, int, int, int]:
    """Raw samples, their rate, channels and width, from `pcm` or a WAV file."""
    if data[:4] == b"RIFF":
        try:
            with wave.open(io.BytesIO(data)) as file:
                return (
                    file.readframes(file.getnframes()), file.getframerate(),
                    file.getnchannels(), file.getsampwidth(),
                )
        except (wave.Error, EOFError) as exc:
            raise MediaError("the sound that came back could not be read") from exc
    rate = re.search(r"rate=(\d+)", mime)
    channels = re.search(r"channels=(\d)", mime)
    return data, int(rate[1]) if rate else _RATE, int(channels[1]) if channels else 1, 2


def joined(parts: list[tuple[bytes, str]], form: str) -> tuple[bytes, str]:
    """The lines as one file. MP3 frames stand alone, so those files are put end to end."""
    if form == "mp3":
        return b"".join(data for data, _ in parts), "audio/mpeg"
    read = [_samples(data, mime) for data, mime in parts]
    shapes = {shape[1:] for shape in read}
    if len(shapes) != 1:
        raise MediaError("the lines came back in different formats")
    rate, channels, width = shapes.pop()
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setframerate(rate)
        file.setnchannels(channels)
        file.setsampwidth(width)
        file.writeframes(b"".join(samples for samples, *_ in read))
    return out.getvalue(), "audio/wav"


class _Speech:
    kinds = (VOICE,)

    def __init__(self, web: Web) -> None:
        self._web = web
        self._held = Held()

    def traits(self, model: str) -> Traits:
        raise NotImplementedError

    def _request(self, model: str) -> tuple[str, str | None]:
        """The address, and the key to send there."""
        raise NotImplementedError

    def _after(self, answer: Any, key: str | None) -> float | None:
        return 0.0

    def fit(self, order: Order) -> Order:
        """Every line with a voice this model has."""
        has, notes, held = self.traits(order.model), [], roles.load()
        chosen = held.voice_name if held.of(VOICE) == order.model else ""
        usual = chosen or (has.voices[0] if has.voices and has.needs_voice else "")
        asked = order.lines or ((order.voice, order.prompt),)
        known = {name.lower(): name for name in has.voices}
        lines = []
        for name, text in asked:
            voice = known.get(name.lower(), "" if has.voices else name) if name else usual
            if name and not voice:
                raise MediaError(
                    f"this model has no voice {name}. It has: {', '.join(has.voices[:60])}"
                )
            lines.append((voice, text))
        speed = order.speed or (held.voice_speed if chosen else 0.0)
        if speed and speed != 1.0:
            if has.speed is None:
                speed = 0.0
                notes.append("this model has no speed to set")
            else:
                speed = max(has.speed[0], min(has.speed[1], speed))
        how = order.instructions
        if how and not has.instructions:
            how = ""
            notes.append("this model takes no directions on how to say it")
        return order.noting(
            *notes, lines=tuple(lines), speed=speed, instructions=how,
            voice=lines[0][0] if len({voice for voice, _ in lines}) == 1 else "",
        )

    def make(self, order: Order, stopped: Callable[[], bool]) -> Made:
        url, key = self._request(order.model)
        has = self.traits(order.model)
        form = next((form for form in _FORMATS if form in has.formats), "mp3")
        parts: list[tuple[bytes, str]] = []
        cost: float | None = 0.0
        for voice, text in order.lines:
            for piece in pieces(text, has.longest):
                body: dict[str, Any] = {
                    "model": "kokoro" if order.model == LOCAL else order.model,
                    "input": piece, "response_format": form,
                }
                if voice:
                    body["voice"] = voice
                if order.speed and order.speed != 1.0:
                    body["speed"] = order.speed
                if order.instructions:
                    body["instructions"] = order.instructions
                answer = self._web.long(stopped, _AFTER, lambda body=body: self._web.ask(
                    "POST", url, key=key, json=body, timeout=600.0
                ))
                mime = answer.headers.get("content-type", "")
                if not mime.startswith("audio/"):
                    raise MediaError("what came back is not sound")
                parts.append((answer.content, mime))
                paid = self._after(answer, key)
                cost = None if cost is None or paid is None else cost + paid
        if not parts:
            raise MediaError("there is nothing to say")
        data, mime = joined(parts, form)
        return Made(data, mime, cost)


class OpenRouterSpeech(_Speech):
    service = "openrouter"

    @staticmethod
    def _key() -> str | None:
        return secrets.get("services", "openrouter")

    def owns(self, kind: str, model: str) -> bool:
        return kind == VOICE and "/" in model

    def ready(self, kind: str) -> bool:
        return self._key() is not None

    def label(self, model: str) -> str:
        return model

    def _rows(self, path: str, **params: str) -> dict[str, Mapping[str, Any]]:
        def ask() -> dict[str, Mapping[str, Any]]:
            rows = self._web.json("GET", API + path, params=params).get("data")
            return {str(row["id"]): row for row in rows or [] if mapping(row).get("id")}

        return self._held.get(path, ask)

    def _prices(self, model: str) -> tuple[float, float]:
        """Per character (or token) of what is said, and per unit of what comes out."""
        row = self._rows("/models", output_modalities="speech").get(model)
        price = mapping(mapping(row).get("pricing"))
        return number(price.get("prompt")) or 0.0, number(price.get("completion")) or 0.0

    def models(self, kind: str) -> list[dict[str, Any]]:
        found = []
        for model, row in self._rows("/audio/speech/models").items():
            count, (into, out) = len(self.traits(model).voices), self._prices(model)
            price = f"US${into * 1000:.3f} por 1,000 caracteres" if into and not out else ""
            facts = [f"{count} voces" if count > 1 else "", price]
            found.append({
                "id": model, "label": str(row.get("name") or model),
                "price": ", ".join(fact for fact in facts if fact),
            })
        return found

    def traits(self, model: str) -> Traits:
        row = self._rows("/audio/speech/models").get(model)
        if row is None:
            raise MediaError(f"OpenRouter no longer offers {model}")
        out = next(
            (one for one in row.get("output_modalities") or [] if mapping(one).get("type")
             == "speech"), {},
        )
        takes = mapping(mapping(out).get("supported_parameters"))
        voice, speed = mapping(takes.get("voice")), mapping(takes.get("speed"))
        least, most = number(speed.get("min")), number(speed.get("max"))
        text = next(
            (one for one in row.get("input_modalities") or [] if mapping(one).get("type")
             == "text"), {},
        )
        names = tuple(str(name) for name in voice.get("values") or [])
        return Traits(
            voices=names, needs_voice=bool(names),
            speed=(least, most) if least and most else None,
            instructions="instructions" in takes,
            languages=tuple(str(one) for one in mapping(out).get("languages") or []),
            formats=tuple(mapping(takes.get("response_format")).get("values") or ("mp3",)),
            longest=min(_PIECE, int(number(mapping(text).get("max_characters")) or _PIECE)),
        )

    def estimate(self, order: Order) -> Estimate:
        said = sum(len(text) for _, text in order.lines)
        into, out = self._prices(order.model)
        if into and not out:
            # Where it is charged by the token this is above it, never under.
            return Estimate(into * said, f"{said} caracteres")
        if into or out:
            return Estimate(None, "se cobra por lo que dure; el total se sabe al terminar")
        return Estimate(None, "OpenRouter no dice cuánto cuesta antes de generar")

    def _request(self, model: str) -> tuple[str, str | None]:
        key = self._key()
        if key is None:
            raise MediaError("OpenRouter is not connected; the person connects it with /connect")
        return f"{API}/audio/speech", key

    def _after(self, answer: Any, key: str | None) -> float | None:
        made = answer.headers.get("x-generation-id")
        with contextlib.suppress(MediaError):
            said = self._web.json("GET", f"{API}/generation", key=key, params={"id": made})
            return number(mapping(said.get("data")).get("total_cost"))
        return None


class LocalSpeech(_Speech):
    @staticmethod
    def _url() -> str:
        return roles.load().voice_url.rstrip("/")

    def owns(self, kind: str, model: str) -> bool:
        return kind == VOICE and model == LOCAL

    def ready(self, kind: str) -> bool:
        answer = self._web.answers(self._url() + "/v1/audio/voices")
        return answer is not None and '"voices"' in answer.text[:200]

    def label(self, model: str) -> str:
        return "Servidor local"

    def models(self, kind: str) -> list[dict[str, Any]]:
        count = len(self.traits(LOCAL).voices)
        return [{"id": LOCAL, "label": "Servidor local", "price": f"{count} voces, gratis"}]

    def traits(self, model: str) -> Traits:
        def ask() -> Traits:
            rows = self._web.json("GET", self._url() + "/v1/audio/voices").get("voices") or []
            names = tuple(
                str(mapping(row).get("id") or mapping(row).get("name") or row) for row in rows
            )
            return Traits(names, bool(names), (0.25, 4.0), formats=("mp3", "wav"))

        return self._held.get(self._url(), ask)

    def estimate(self, order: Order) -> Estimate:
        return Estimate(0.0, "gratis, en tu equipo")

    def _request(self, model: str) -> tuple[str, str | None]:
        return f"{self._url()}/v1/audio/speech", None
