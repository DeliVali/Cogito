"""Text said aloud and kept as a file. A model has many voices and each line uses one, so a
dialogue is one request per line, joined here: every model can do it, not only the few that
take several speakers at once.

- OpenRouter (openrouter.ai/docs/guides/overview/multimodal/tts, read 2026-12-24):
  `/audio/speech/models` says each model's voices, speeds, formats and longest text, and
  `/models` its price; `/audio/speech` answers with the sound itself.
- A server on this machine that speaks OpenAI's `/v1/audio/speech` and lists its voices at
  `/v1/audio/voices`, as Kokoro-FastAPI does (github.com/remsky/Kokoro-FastAPI, Apache 2.0,
  port 8880). `roles.toml`: ``voice_url``.
- ElevenLabs (elevenlabs.io/docs/api-reference/text-to-speech/convert, /voices/search and
  /pricing/api, read 2026-12-24), with the person's own voices, which it lists by account.
  No voice is named here: its default ones end on 2026-12-31.
- xAI (docs.grok.com/developers/model-capabilities/audio/text-to-speech, read 2026-12-24).
"""

from __future__ import annotations

import contextlib
import io
import re
import wave
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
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
    plain_name,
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

    def _said(self, order: Order, voice: str, piece: str, form: str) -> dict[str, Any]:
        """What is sent for one piece, as OpenAI's `/audio/speech` takes it."""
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
        return {"json": body}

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
                said = self._said(order, voice, piece, form)
                answer = self._web.long(stopped, _AFTER, lambda said=said: self._web.ask(
                    "POST", **{"url": url, "key": key, "timeout": 600.0, **said}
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
        row = (self._held.seen("/audio/speech/models") or {}).get(model)
        return plain_name(mapping(row).get("name"), model)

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
            return Estimate(None, "se cobra por duración; el total se conoce al terminar")
        return Estimate(None, "el costo se conoce al terminar")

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


class _ByCharacter(_Speech):
    """A service with one price for each character said. ``MODELS``: name and US dollars for
    a thousand characters. Voices are chosen by name and sent by id."""

    service = name = API = ""
    MODELS: Mapping[str, tuple[str, float]] = {}

    def _key(self) -> str | None:
        return secrets.get("services", self.service)

    def owns(self, kind: str, model: str) -> bool:
        return kind == VOICE and model.partition(":")[2] in self.MODELS and (
            model.startswith(f"{self.service}:")
        )

    def ready(self, kind: str) -> bool:
        return self._key() is not None

    def label(self, model: str) -> str:
        known = self.MODELS.get(model.partition(":")[2])
        return known[0] if known else model

    def models(self, kind: str) -> list[dict[str, Any]]:
        return [
            {"id": f"{self.service}:{model}", "label": label,
             "price": f"US${rate:.3f} por 1,000 caracteres"}
            for model, (label, rate) in self.MODELS.items()
        ]

    def _voices(self) -> dict[str, str]:
        """Each voice's name and id, the ones that speak Spanish first."""
        raise NotImplementedError

    def voices(self) -> dict[str, str]:
        return self._held.get("voices", self._voices)

    def _rate(self, model: str) -> float:
        return self.MODELS[model.partition(":")[2]][1] / 1000

    def estimate(self, order: Order) -> Estimate:
        said = sum(len(text) for _, text in order.lines)
        return Estimate(self._rate(order.model) * said, f"{said} caracteres")

    def _request(self, model: str) -> tuple[str, str | None]:
        key = self._key()
        if key is None:
            raise MediaError(f"{self.name} is not connected; the person connects it with /connect")
        return self.API, key

    def make(self, order: Order, stopped: Callable[[], bool]) -> Made:
        # Neither says in money what it charged; its price is by the character.
        return replace(super().make(order, stopped), cost=self.estimate(order).amount)


class ElevenLabsSpeech(_ByCharacter):
    service, name, API = "elevenlabs", "ElevenLabs", "https://api.elevenlabs.io"
    MODELS = {
        "eleven_v4": ("Eleven v4", 0.08), "eleven_v4_turbo": ("Eleven v4 Turbo", 0.04),
        "eleven_multilingual_v2": ("Eleven Multilingual v2", 0.08),
        "eleven_flash_v2_5": ("Eleven Flash v2.5", 0.04),
    }

    def _voices(self) -> dict[str, str]:
        found: list[Mapping[str, Any]] = []
        params: dict[str, Any] = {"page_size": 100}
        for _page in range(5):
            answer = self._web.json(
                "GET", f"{self.API}/v2/voices", params=params,
                headers={"xi-api-key": self._key() or ""},
            )
            found += [row for row in answer.get("voices") or [] if mapping(row).get("voice_id")]
            if not (answer.get("has_more") and answer.get("next_page_token")):
                break
            params["next_page_token"] = answer["next_page_token"]

        def spanish(row: Mapping[str, Any]) -> bool:
            spoken = [mapping(row.get("labels")).get("language"), *(
                mapping(one).get("language") for one in row.get("verified_languages") or []
            )]
            return any(str(one or "").lower().startswith("es") for one in spoken)

        names: dict[str, str] = {}
        for row in sorted(found, key=lambda row: not spanish(row)):
            name, n = str(row.get("name") or row["voice_id"]).strip(), 1
            while name in names:
                n += 1
                name = f"{row.get('name')} ({n})"
            names[name] = str(row["voice_id"])
        return names

    def traits(self, model: str) -> Traits:
        return Traits(
            voices=tuple(self.voices()), needs_voice=True, speed=(0.7, 1.2),
            languages=("es", "en"),
        )

    def fit(self, order: Order) -> Order:
        if not self.voices():
            raise MediaError(
                "this ElevenLabs account has no voices; the person adds one on its site"
            )
        return super().fit(order)

    def _said(self, order: Order, voice: str, piece: str, form: str) -> dict[str, Any]:
        body: dict[str, Any] = {"text": piece, "model_id": order.model.partition(":")[2]}
        if order.speed and order.speed != 1.0:
            body["voice_settings"] = {"speed": order.speed}
        return {
            "url": f"{self.API}/v1/text-to-speech/{self.voices()[voice]}", "json": body,
            "params": {"output_format": "mp3_44100_128"}, "key": None,
            "headers": {"xi-api-key": self._key() or ""},
        }


class XAISpeech(_ByCharacter):
    service, name, API = "xai", "xAI", "https://api.grok.com/v1/tts"
    MODELS = {"tts": ("Grok Voz", 0.015)}

    def _voices(self) -> dict[str, str]:
        rows = self._web.json("GET", f"{self.API}/voices", key=self._key()).get("voices") or []
        return {
            str(row.get("name") or row["voice_id"]): str(row["voice_id"])
            for row in rows if mapping(row).get("voice_id")
        }

    def traits(self, model: str) -> Traits:
        return Traits(
            voices=tuple(self.voices()), needs_voice=True, speed=(0.7, 1.5),
            languages=("es", "en"),
        )

    def _said(self, order: Order, voice: str, piece: str, form: str) -> dict[str, Any]:
        body: dict[str, Any] = {
            "text": piece, "language": "auto", "output_format": {"codec": "mp3"},
        }
        if voice:
            body["voice_id"] = self.voices()[voice]
        if order.speed and order.speed != 1.0:
            body["speed"] = order.speed
        return {"json": body}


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
        return Estimate(0.0, "sin costo, en este equipo")

    def _request(self, model: str) -> tuple[str, str | None]:
        return f"{self._url()}/v1/audio/speech", None
