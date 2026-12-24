"""APP ONLY: what a key may still spend, as its own service says it.

`generate` charges the person's account without asking each time as long as the key has a
ceiling of its own (the person's decision, 2026-12-24): the service stops at it, whatever
happens here. This reads that ceiling before a request, so one that does not fit is not sent
and the window can show what is left.

Read with the ordinary key, each checked in the service's documentation 2026-12-24:

- OpenRouter ``GET /key``: ``limit``, ``limit_remaining`` and ``limit_reset`` of the key, and
  ``effective_budget``, the budget that would stop it first (a workspace may set a lower one).
- Tripo ``/account/balance`` and Meshy ``/v2/balance``: prepaid credits. What is left is all
  there is to spend.
- ElevenLabs ``/v1/user/subscription``: the period's credits, plus what
  ``max_credit_limit_extension`` lets it charge past them (``"unlimited"``: no ceiling).

OpenAI and xAI make things too and do not tell an ordinary key what it may spend
(`_SILENT`): that is said as it is, never as "no limit", and asked about once a session.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from cogito.config import secrets

#: A ceiling is read again after this long, and right after something was charged.
FRESH = 60.0
#: One with no ceiling, sooner: the person may be putting it right now.
OPEN_FRESH = 2.0
_AGAIN = {"daily": "por día", "weekly": "por semana", "monthly": "por mes"}


@dataclass(frozen=True, slots=True)
class Allowance:
    service: str
    name: str
    #: Whether the service itself stops at a ceiling. False also when it could not be read.
    capped: bool
    left: float | None = None
    limit: float | None = None
    #: ``USD`` or ``credits``.
    unit: str = "USD"
    #: ``daily``, ``weekly``, ``monthly``, or "" for one that does not start again.
    again: str = ""
    #: Why it could not be read.
    problem: str = ""
    #: Where the person puts a ceiling on the key.
    page: str = ""
    #: The service never says it to an ordinary key.
    silent: bool = False

    def money(self, amount: float) -> str:
        return f"US${amount:,.2f}" if self.unit == "USD" else f"{amount:,.0f} créditos"

    def text(self) -> str:
        """For the person: «Quedan US$4.20 de US$5.00 por mes en OpenRouter»."""
        if self.silent:
            return f"{self.name} no informa el límite de gasto de la clave."
        if not self.capped or self.left is None:
            why = f"No se pudo leer el límite de gasto de {self.name}." if self.problem else (
                f"La clave de {self.name} no tiene límite de gasto. Puede usarse todo el saldo."
            )
            return why
        of = f" de {self.money(self.limit)}" if self.limit else ""
        again = f" {_AGAIN[self.again]}" if self.again in _AGAIN else ""
        return f"Quedan {self.money(self.left)}{of}{again} en {self.name}."

    def fits(self, amount: float | None, credits: float | None = None) -> bool:
        """Whether an estimate fits in what is left. One that cannot be compared is let
        through while anything is left: the service has the last word."""
        if not self.capped or self.left is None:
            return True
        asked = amount if self.unit == "USD" else credits
        return self.left > 0 if asked is None else asked <= self.left

    def as_dict(self) -> dict[str, Any]:
        return {
            "service": self.service, "name": self.name, "capped": self.capped,
            "left": self.left, "limit": self.limit, "unit": self.unit, "again": self.again,
            "text": self.text(), "page": self.page, "problem": self.problem,
            "silent": self.silent,
        }


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _inner(answer: Mapping[str, Any]) -> Mapping[str, Any]:
    found = answer.get("data")
    return found if isinstance(found, Mapping) else answer


def _openrouter(answer: Mapping[str, Any]) -> dict[str, Any]:
    key = _inner(answer)
    found = [(
        _number(key.get("limit_remaining")), _number(key.get("limit")), key.get("limit_reset"),
    )]
    first = key.get("effective_budget")
    if isinstance(first, Mapping):
        found.append((
            _number(first.get("remaining_usd")), _number(first.get("limit_usd")),
            first.get("reset_interval"),
        ))
    ceilings = [row for row in found if row[0] is not None]
    if not ceilings:
        return {"capped": False}
    left, limit, again = min(ceilings, key=lambda row: row[0])
    return {"capped": True, "left": max(0.0, left), "limit": limit, "again": again or ""}


def _prepaid(answer: Mapping[str, Any]) -> dict[str, Any]:
    left = _number(_inner(answer).get("balance"))
    if left is None:
        raise ValueError("no balance in the answer")
    return {"capped": True, "left": left, "unit": "credits"}


def _elevenlabs(answer: Mapping[str, Any]) -> dict[str, Any]:
    used, limit = _number(answer.get("character_count")), _number(answer.get("character_limit"))
    if used is None or limit is None:
        raise ValueError("no credits in the answer")
    more = answer.get("max_credit_limit_extension", 0)
    if isinstance(more, str) and more != "0":
        return {"capped": False}
    limit += _number(more) or 0.0
    return {
        "capped": True, "left": max(0.0, limit - used), "limit": limit, "unit": "credits",
        "again": "monthly" if answer.get("next_character_count_reset_unix") else "",
    }


#: Per service: its name, where it is read, how, and the page that sets the ceiling.
_READERS: dict[str, tuple[str, str, Callable[[Mapping[str, Any]], dict[str, Any]], str]] = {
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1/key", _openrouter,
                   "https://openrouter.ai/settings/keys"),
    "tripo": ("Tripo", "https://openapi.tripo3d.ai/v3/account/balance", _prepaid, ""),
    "meshy": ("Meshy", "https://api.meshy.ai/openapi/v2/balance", _prepaid, ""),
    "elevenlabs": ("ElevenLabs", "https://api.elevenlabs.io/v1/user/subscription", _elevenlabs,
                   "https://elevenlabs.io/app/subscription"),
}


#: The ones that do not say, and where a ceiling is set.
_SILENT = {
    "openai": ("OpenAI", "https://platform.openai.com/settings/organization/limits"),
    "xai": ("xAI", "https://console.x.ai"),
}


class Allowances:
    """One per core. `read` may ask the network; an answer is kept for `FRESH` seconds."""

    def __init__(
        self, ask: Callable[..., dict[str, Any]], clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._ask = ask
        self._clock = clock
        self._held: dict[str, tuple[float, str, Allowance]] = {}
        self._lock = threading.Lock()

    def read(self, service: str) -> Allowance | None:
        """None for a service that has no key here, or nothing to be read."""
        row, key = _READERS.get(service), secrets.get("services", service)
        if key and service in _SILENT:
            name, page = _SILENT[service]
            return Allowance(service, name, False, page=page, silent=True)
        if row is None or not key:
            return None
        name, url, understand, page = row
        with self._lock:
            held = self._held.get(service)
        if held is not None and held[1] == key and self._clock() - held[0] < (
            FRESH if held[2].capped else OPEN_FRESH
        ):
            return held[2]
        headers = {"xi-api-key": key} if service == "elevenlabs" else None
        try:
            answer = self._ask(
                "GET", url, key=None if headers else key, headers=headers, timeout=8.0
            )
            found = Allowance(service, name, page=page, **understand(answer))
        except Exception as exc:  # noqa: BLE001 - a ceiling that cannot be read is said to be so
            why = str(exc) or type(exc).__name__
            return Allowance(service, name, False, page=page, problem=why)
        with self._lock:
            self._held[service] = (self._clock(), key, found)
        return found

    def spent(self, service: str) -> None:
        """Something was charged: the next look asks again."""
        with self._lock:
            self._held.pop(service, None)


