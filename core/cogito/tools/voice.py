"""`voice_speak` and `voice_listen`: the model talks to the person and hears them.

App only, and only while the person has turned it on in the place Voz (`roles.toml`'s
``talk``): a definition sits in the window on every step, and a program that starts talking
unasked is a surprise. What is said uses the model and the voice chosen there, any of them;
what is heard is written down on this computer (`provider/media/ondevice.py`), and the
recording is kept nowhere. The window plays and records (`renderer/voice-io.js`), since it
has the speakers and the microphone; the two ask it through ``window``.

A service that charges per character is charged for what is said here too. Turning this on is
the yes to that, so `voice_speak` does not ask at each sentence; the window says so where it
is turned on.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
from typing import Any

from cogito.config import roles, voice
from cogito.provider.base import PayloadShape, Provenance, Reproducibility, Retention, ToolSpec
from cogito.provider.media import Media, MediaError, Order
from cogito.tools.base import ToolContext, ToolResult, parameters

SPEAK = "voice_speak"
LISTEN = "voice_listen"

#: ``(op, args, seconds) -> result``: one thing asked of the window. Raises an exception with
#: a ``kind`` when it cannot be done (`server.browsers.BrowserBridge.call`).
AskWindow = Callable[[str, Mapping[str, Any], float], Mapping[str, Any]]

_HEARD_ONCE = Provenance(
    reproducibility=Reproducibility.EPHEMERAL,
    retention=Retention.EVIDENCE,
    shape=PayloadShape.COMPACT,
)
_LONGEST = 120.0
#: A second of the microphone at 16 kHz and 16 bits, for the shortest recording worth reading.
_SECOND = 32_000


def _failed(exc: Exception) -> ToolResult:
    kind = str(getattr(exc, "kind", "") or "voice_error")
    text = {
        "cancelled": "Stopped.",
        "no_microphone": "There is no microphone, or the system does not let Cogito use it.",
    }.get(kind, str(exc))
    return ToolResult.error(text, kind)


class VoiceSpeakTool:
    def __init__(
        self,
        media: Media,
        window: AskWindow,
        *,
        chosen: Callable[[], roles.Roles] = roles.load,
        spent: Callable[[str, float], None] = lambda model, cost: None,
    ) -> None:
        self._media, self._window, self._chosen, self._spent = media, window, chosen, spent
        self.spec = ToolSpec(
            name=SPEAK,
            #: The person hears or is heard: a read-only run leaves it out.
            operates=True,
            provenance=_HEARD_ONCE,
            description=(
                "Say text out loud to the person, now, in the voice they chose. Keep it short "
                "and conversational: no Markdown, paths or code. To make a sound file, use "
                "`generate`."
            ),
            parameters=parameters(
                {"text": {"type": "string", "description": "What to say."}}, required=("text",)
            ),
            aliases={"text": ("message", "content", "say", "utterance")},
            budget_tokens=300,
            summary="Say something out loud to the person.",
        )

    def available(self) -> bool:
        held = self._chosen()
        return held.talk and bool(held.of(roles.VOICE))

    def run(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        text = str(arguments.get("text", "")).strip()
        if not text:
            return ToolResult.error("voice_speak needs `text`: what to say.", "bad_arguments")
        model = self._chosen().of(roles.VOICE)
        try:
            order = self._media.fit(Order(roles.VOICE, model, text))
            made = self._media.make(order, lambda: context.cancel.cancelled)
            if made.cost:
                self._spent(model, made.cost)
            self._window(
                "play",
                {"audio": base64.b64encode(made.data).decode(), "mime": made.mime},
                60.0 + len(text) / 8,
            )
        except Exception as exc:  # noqa: BLE001 - the model is told, whatever it was
            if not isinstance(exc, MediaError) and not hasattr(exc, "kind"):
                raise
            return _failed(exc)
        return ToolResult(content="Said it.", metadata={"voice": order.voice, "model": model})


class VoiceListenTool:
    def __init__(
        self,
        media: Media,
        window: AskWindow,
        *,
        chosen: Callable[[], roles.Roles] = roles.load,
        installed: Callable[[], bool] = lambda: voice.installed(voice.LISTEN_ID),
    ) -> None:
        self._media, self._window, self._chosen, self._installed = (
            media, window, chosen, installed
        )
        self.spec = ToolSpec(
            name=LISTEN,
            operates=True,
            provenance=_HEARD_ONCE,
            description=(
                "Listen to the person through the microphone and return what they said, once "
                "they stop talking. Use it when the conversation is by voice and you need "
                "their reply."
            ),
            parameters=parameters(
                {
                    "max_seconds": {
                        "type": "number",
                        "description": "Give up after this many seconds. Default 30.",
                    },
                }
            ),
            aliases={"max_seconds": ("timeout", "seconds", "duration")},
            budget_tokens=400,
            summary="Hear the person's spoken reply as text.",
        )

    def available(self) -> bool:
        return self._chosen().talk and self._installed()

    def run(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        try:
            seconds = float(arguments.get("max_seconds") or 30.0)
        except (TypeError, ValueError):
            return ToolResult.error("max_seconds must be a number of seconds.", "bad_arguments")
        seconds = max(3.0, min(_LONGEST, seconds))
        try:
            taken = self._window("record", {"max_seconds": seconds}, seconds + 20.0)
            wav = base64.b64decode(str(taken.get("audio") or ""))
            heard = self._media.hear(wav) if len(wav) > _SECOND // 4 else ""
        except Exception as exc:  # noqa: BLE001 - the model is told, whatever it was
            if not isinstance(exc, MediaError | ValueError) and not hasattr(exc, "kind"):
                raise
            return _failed(exc)
        if not heard:
            return ToolResult(content=f"Heard nothing in {seconds:g} s.")
        return ToolResult(
            content=f"The person said: {heard}",
            metadata={"seconds": round(len(wav) / _SECOND, 1)},
        )
