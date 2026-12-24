"""APP ONLY: pictures, video, 3D models and sound, for the places that make things (`config.roles`).

Each source is a `Maker` of its own module and the person chooses among all that are ready:
OpenRouter (`openrouter`), OpenAI and xAI (`direct`), Tripo and Meshy (`mesh`), ElevenLabs
(`audio`), speech
(`speech`), the voice on this computer (`ondevice`), and a server on it (`local`). A new
source is a module here and its line in `Media`'s list; a new kind is also a place in `config.roles`.

What a request will cost is worked out before it is sent (`estimate`) from the service's own
price list, and what it did cost is read from its answer. A price that cannot be known before
is said to be so, never guessed.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

from cogito.config.roles import VOICE
from cogito.provider.allowance import Allowance, Allowances
from cogito.provider.media.audio import ElevenLabs
from cogito.provider.media.base import LOCAL, Estimate, Made, Maker, MediaError, Order, Web
from cogito.provider.media.direct import XAI, OpenAIImages
from cogito.provider.media.local import LocalServer
from cogito.provider.media.mesh import Meshy, Tripo
from cogito.provider.media.ondevice import OnDevice
from cogito.provider.media.openrouter import OpenRouter
from cogito.provider.media.speech import (
    ElevenLabsSpeech,
    LocalSpeech,
    OpenRouterSpeech,
    XAISpeech,
)

__all__ = ["LOCAL", "Estimate", "Made", "Media", "MediaError", "Order"]


class Media:
    """One per core. Every method may ask the network and is called off the event loop."""

    def __init__(
        self, *, client: httpx.Client | None = None, pause: Callable[[float], None] = time.sleep
    ) -> None:
        web = Web(client, pause)
        self._ondevice = OnDevice(web)
        self.allowances = Allowances(web.json)
        self._makers: tuple[Maker, ...] = (
            LocalServer(web), OpenRouter(web), OpenAIImages(web), XAI(web), Tripo(web),
            Meshy(web), ElevenLabs(web), self._ondevice, LocalSpeech(web),
            OpenRouterSpeech(web), ElevenLabsSpeech(web), XAISpeech(web),
        )

    def _of(self, kind: str) -> list[Maker]:
        return [maker for maker in self._makers if kind in maker.kinds]

    def _maker(self, kind: str, model: str) -> Maker:
        for maker in self._of(kind):
            if maker.owns(kind, model):
                return maker
        raise MediaError(f"nothing here makes {kind} with {model}")

    def models(self, kind: str) -> list[dict[str, Any]]:
        """What the person can choose for a place: ``{"id", "label", "price"}``. One source
        that fails hides only its own, unless it was the only one."""
        found: list[dict[str, Any]] = []
        failed: MediaError | None = None
        for maker in self._of(kind):
            if not maker.ready(kind):
                continue
            try:
                found += maker.models(kind)
            except MediaError as exc:
                failed = exc
        if failed is not None and not found:
            raise failed
        return found

    def available(self, kind: str) -> bool:
        return any(maker.ready(kind) for maker in self._of(kind))

    def usable(self, kind: str, model: str) -> bool:
        """Whether a chosen model could be asked: its key is there. A local server that is
        down now is only said when it is used."""
        try:
            return model == LOCAL or self._maker(kind, model).ready(kind)
        except MediaError:
            return False

    def missing(self, kind: str, model: str) -> str | None:
        """The component a chosen model still needs on this computer, or None."""
        try:
            maker = self._maker(kind, model)
        except MediaError:
            return None
        return maker.missing(model) if isinstance(maker, OnDevice) else None

    def free(self, kind: str, model: str) -> bool:
        """Whether it runs on this computer, so nothing is charged or sent."""
        return model == LOCAL or self._ondevice.owns(kind, model)

    def hear(self, wav: bytes) -> str:
        """What a recording says, written down on this computer."""
        return self._ondevice.hear(wav)

    def close(self) -> None:
        self._ondevice.close()

    def label(self, kind: str, model: str) -> str:
        try:
            return self._maker(kind, model).label(model)
        except MediaError:
            return model

    def voices(self, model: str) -> dict[str, Any]:
        """What a voice model lets one choose: its voices, its speeds, its languages."""
        return self._maker(VOICE, model).traits(model).as_dict()

    def fit(self, order: Order) -> Order:
        """The order as the model takes it: a length or a shape it does not make becomes the
        nearest one it does, and the notes say so."""
        return self._maker(order.kind, order.model).fit(order)

    def estimate(self, order: Order) -> Estimate:
        """What a fitted order will cost, before it is sent."""
        return self._maker(order.kind, order.model).estimate(order)

    def allowance(self, kind: str, model: str) -> Allowance | None:
        """What the key that pays for this model may still spend; None for one that is free."""
        if self.free(kind, model):
            return None
        try:
            service = getattr(self._maker(kind, model), "service", "")
        except MediaError:
            return None
        return self.allowances.read(service) if service else None

    def make(self, order: Order, stopped: Callable[[], bool] = lambda: False) -> Made:
        maker = self._maker(order.kind, order.model)
        held = self.allowance(order.kind, order.model)
        if held is not None:
            asked = maker.estimate(order)
            if not held.fits(asked.amount, asked.credits):
                raise MediaError(
                    f"it costs {asked.text()} and the key's ceiling has no room for it. "
                    f"{held.text()} The person can raise it on the service's site; tell them"
                )
        try:
            return maker.make(order, stopped)
        finally:
            if held is not None:
                self.allowances.spent(held.service)
