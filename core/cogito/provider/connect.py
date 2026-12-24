"""The connection screen's side of the core (design 1e, and «Conectar otro servicio…» in the
model menu): which services a person can connect, testing one, and what a new catalog entry
for it holds.

Nothing here comes from a model. The services are a hand-written table
(`config.services`). An API service is
tested with the one call that costs nothing (listing its models with the key the person
typed), and the list that comes back is what the person chooses from. Cogito Motoris is
checked without running it (`check_motoris_install`) or by asking the one that runs
(`check_motoris_running`). A server on this machine is asked the window it serves
(`local_context`).

A key is sent only to the service it was typed for, over https (or to this machine). It
never appears in anything this module returns or raises. A provider's own error message is
passed on, with the key and anything shaped like a key replaced by ``***``.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import re
import sys
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any
from pathlib import Path
from urllib.parse import urlparse

import httpx

from cogito.config.models import Price
from cogito.config.services import SERVICES, Service, get
from cogito.errors import ProviderError
from cogito.provider.effort import ordered

#: Seconds for an API service to answer its model list, and for a local server to answer at
#: all. A service that takes longer is shown as not answering, with what it did.
API_TIMEOUT = 15.0
LOCAL_TIMEOUT = 2.0

_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})

#: Where Cogito Motoris listens by default (its `serve/server.py`, port 8095).
MOTORIS_URL = "http://127.0.0.1:8095/v1"


#: The services with models, from `config.services`.
Provider = Service
PROVIDERS: tuple[Provider, ...] = tuple(s for s in SERVICES if s.kind == "models")


def provider(provider_id: str) -> Provider:
    for known in PROVIDERS:
        if known.id == provider_id:
            return known
    raise ProviderError(f"unknown service {provider_id!r}")


#: What a Claude model costs, per million tokens in USD, from the Claude API's price list
#: (platform.claude.com/docs/en/about-claude/pricing, "Model pricing", read 2026-12-24).
#: Cache writes are the list's 1.25x for every model (`config.models.CACHE_WRITE_FACTOR`). A
#: cache-read rate is written only where it is not the standard 0.1x. Any other model gets no
#: price, and the window marks its spend as not counted, never as ≈ 0.
ANTHROPIC_PRICES: Mapping[str, Price] = {
    "claude-fable-5-2": Price(8.0, 40.0, "USD", cache_read_per_mtok=0.20),
    "claude-mythos-5-2": Price(8.0, 40.0, "USD", cache_read_per_mtok=0.20),
    "claude-opus-5-6": Price(4.0, 20.0, "USD", cache_read_per_mtok=0.20),
    "claude-sonnet-5-6": Price(2.0, 10.0, "USD", cache_read_per_mtok=0.10),
    "claude-fable-5-1": Price(10.0, 50.0, "USD", cache_read_per_mtok=0.25),
    "claude-mythos-5-1": Price(10.0, 50.0, "USD", cache_read_per_mtok=0.25),
    "claude-fable-5": Price(10.0, 50.0, "USD"),
    "claude-mythos-5": Price(10.0, 50.0, "USD"),
    "claude-opus-5-5": Price(4.0, 20.0, "USD", cache_read_per_mtok=0.20),
    "claude-opus-5": Price(5.0, 25.0, "USD"),
    "claude-opus-4-8": Price(5.0, 25.0, "USD"),
    "claude-opus-4-7": Price(5.0, 25.0, "USD"),
    "claude-opus-4-6": Price(5.0, 25.0, "USD"),
    "claude-opus-4-5": Price(5.0, 25.0, "USD"),
    "claude-sonnet-5-5": Price(2.0, 10.0, "USD", cache_read_per_mtok=0.10),
    "claude-sonnet-5": Price(2.0, 10.0, "USD"),
    "claude-sonnet-4-6": Price(3.0, 15.0, "USD"),
    "claude-sonnet-4-5": Price(3.0, 15.0, "USD"),
    "claude-haiku-5-5": Price(
        0.10,
        0.50,
        "USD",
        above_tokens=100_000,
        above_input_per_mtok=0.50,
        above_output_per_mtok=2.50,
    ),
    "claude-haiku-4-5": Price(1.0, 5.0, "USD"),
}



def _openai(rate_in: float, rate_out: float, cached: float) -> Price:
    """OpenAI's standard rates: over 272,000 prompt tokens, input doubles and output is 1.5x."""
    return Price(rate_in, rate_out, "USD", cache_read_per_mtok=cached, above_tokens=272_000,
                 above_input_per_mtok=rate_in * 2, above_output_per_mtok=rate_out * 1.5)


def _deepseek(rate_in: float, rate_out: float, cached: float) -> Price:
    """DeepSeek's off-peak rates; at its peak hours they double."""
    return Price(rate_in, rate_out, "USD", cache_read_per_mtok=cached, peak_factor=2.0,
                 peak_utc="1-4 6-10")


#: Per million tokens in USD, for a service whose own list gives no price: OpenAI
#: (developers.openai.com/api/docs/pricing, "Standard"), DeepSeek (api-docs.deepseek.com/
#: quick_start/pricing) and Groq (console.groq.com/docs/models), all read 2026-12-24.
_PRICES: Mapping[str, Mapping[str, Price]] = {
    "anthropic": ANTHROPIC_PRICES,
    "openai": {
        "gpt-6.3-astra": _openai(8.0, 40.0, 0.40),
        "gpt-6.2-sol": _openai(2.0, 10.0, 0.10),
        "gpt-6.1-terra": _openai(1.0, 5.0, 0.05),
        "gpt-6-luna": _openai(0.10, 0.50, 0.01),
    },
    "deepseek": {
        "deepseek-flash": _deepseek(0.15, 0.60, 0.003),
        "deepseek-v4-pro": _deepseek(0.66, 1.98, 0.022),
    },
    "groq": {
        "openai/gpt-oss-120b": Price(0.33, 0.71, "USD", cache_read_per_mtok=0.165),
        "openai/gpt-oss-20b": Price(0.17, 0.36, "USD", cache_read_per_mtok=0.085),
        "qwen/qwen3.8-27b": Price(0.80, 4.0, "USD"),
    },
}

#: Context windows and output limits where the service's own list gives none (the same model
#: pages), by the start of the model's id, longest first. OpenAI's window is 1,050,000 with
#: the reply; 922,000 is the most a request may hold, which is what the loop fills.
_WINDOWS: Mapping[str, tuple[tuple[str, int, int], ...]] = {
    "openai": (("gpt-6", 922_000, 128_000), ("gpt-5.6", 922_000, 128_000)),
    "xai": (("grok-4.7", 500_000, 0),),
    "deepseek": (("deepseek-", 1_048_576, 393_216),),
}

#: The efforts a model takes and its own, where the list does not say (`provider.effort`):
#: developers.openai.com/api/docs/guides/reasoning, docs.grok.com/developers/
#: model-capabilities/text/reasoning and console.groq.com/docs/reasoning, read 2026-12-24.
_ALL = "low medium high xhigh max"
_EFFORTS: Mapping[str, tuple[tuple[str, str, str], ...]] = {
    "openai": (
        ("gpt-6.1-terra", f"none {_ALL}", "medium"), ("gpt-6-luna", f"none {_ALL}", "medium"),
        ("gpt-6", _ALL, "medium"),
    ),
    "xai": (
        ("grok-4.7", "low medium high xhigh", "high"),
        ("grok-4.6", "low medium high xhigh", "high"),
        ("grok-4.5", "low medium high", "high"), ("grok-4.3", "none low medium", "low"),
    ),
    "groq": (
        ("openai/gpt-oss", "low medium high", "medium"),
        ("qwen/qwen3.8", "none low medium high", "none"),
    ),
}

#: A dated snapshot's own id, as `GET /v1/models` lists it ("claude-haiku-4-5-20251001"):
#: the alias and an eight-digit date. It is priced as its alias (the reference's "Full ID"
#: column pairs each alias with its dated id).
_SNAPSHOT = re.compile(r"^(?P<alias>.+)-(?P<date>\d{8})$")


def curated_price(provider_id: str, model: str) -> Price | None:
    """The price from the table above (a dated snapshot's from its alias), or None: no
    price is ever guessed."""
    prices = _PRICES.get(provider_id, {})
    if model in prices:
        return prices[model]
    snapshot = _SNAPSHOT.match(model)
    return prices.get(snapshot.group("alias")) if snapshot else None


def price_fields(price: Price | None) -> dict[str, object] | None:
    """A price as the ``price`` table of a catalog entry."""
    if price is None:
        return None
    out: dict[str, object] = {
        "input_per_mtok": price.input_per_mtok,
        "output_per_mtok": price.output_per_mtok,
        "currency": price.currency,
    }
    if price.cache_read_per_mtok is not None:
        out["cache_read_per_mtok"] = price.cache_read_per_mtok
    if price.peak_factor is not None:
        out["peak_factor"], out["peak_utc"] = price.peak_factor, price.peak_utc
    if price.above_tokens is not None:
        out["above_tokens"] = price.above_tokens
        out["above_input_per_mtok"] = price.above_input_per_mtok
        out["above_output_per_mtok"] = price.above_output_per_mtok
    return out


# -- errors ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Failure:
    """Why a test did not succeed, as the window shows it: a fixed title chosen by ``kind``
    and, under it, the real log (status, endpoint and the service's own message).

    ``kind``: ``no_key``, ``unauthorized`` (401/403), ``unreachable`` (no connection),
    ``timeout``, ``rate_limited`` (429), ``http`` (any other status), ``invalid`` (200, but
    not a model list), ``insecure`` (a key would go over plain http), ``bad_url``,
    ``not_local`` (a server that is not on this machine), ``no_server`` (nothing answers
    Cogito Motoris's `/health`), ``not_motoris`` (something else answers, or a folder or
    file is not a Cogito Motoris one), ``plain_http`` (Cogito Motoris on another machine
    over http).
    """

    kind: str
    endpoint: str = ""
    #: The HTTP method the endpoint was asked with ("GET", "POST"), when it was asked at all.
    method: str = ""
    status: int | None = None
    message: str = ""
    host: str = ""
    retry_after: str | None = None
    log: tuple[str, ...] = ()
    extra: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "endpoint": self.endpoint,
            "method": self.method,
            "status": self.status,
            "message": self.message,
            "host": self.host,
            "retry_after": self.retry_after,
            "log": list(self.log),
            **dict(self.extra),
        }


class ConnectFailed(ProviderError):
    def __init__(self, failure: Failure) -> None:
        super().__init__(failure.kind)
        self.failure = failure


#: Words that look like a key: a known prefix, then a long run of key characters. A service
#: that quotes back part of the key it refused («Incorrect API key provided: sk-proj-***1234»)
#: has it replaced too.
_KEYLIKE = re.compile(r"\b(?:sk-|sk_|gsk_|xai-|tvly-|tsk_|msy_|AIza)[-_A-Za-z0-9*.]{6,}")
_MAX_MESSAGE = 400


def redact(text: str, key: str | None) -> str:
    """``text`` with ``key`` and anything shaped like a key replaced by ``***``, clipped."""
    out = str(text or "")
    if key:
        out = out.replace(key, "***")
    out = _KEYLIKE.sub("***", out)
    return out[:_MAX_MESSAGE]


def _service_message(response: httpx.Response, key: str | None) -> str:
    """The service's own words for a refusal: ``error.message`` (or ``message``/``detail``)
    when the body is JSON, else the body's first line."""
    try:
        body = response.json()
    except ValueError:
        body = None
    message = ""
    if isinstance(body, Mapping):
        error = body.get("error")
        if isinstance(error, Mapping):
            parts = [str(error.get(k)) for k in ("type", "code") if error.get(k)]
            text = error.get("message")
            message = ": ".join([*parts[:1], str(text)]) if text else " ".join(parts)
        elif isinstance(error, str):
            message = error
        if not message:
            detail = body.get("detail")
            if isinstance(detail, Mapping) and isinstance(detail.get("error"), str):
                message = detail["error"]  # Tavily's
            elif isinstance(detail, Mapping) and isinstance(detail.get("message"), str):
                message = detail["message"]  # ElevenLabs'
            for key_name in () if message else ("message", "detail"):
                if isinstance(body.get(key_name), str):
                    message = body[key_name]
                    break
    if not message:
        message = (response.text or "").strip().splitlines()[0] if response.text.strip() else ""
    return redact(message, key)


def refused(endpoint: str, response: httpx.Response, key: str | None) -> ConnectFailed:
    """What a service that did not answer 200 said."""
    status, said = response.status_code, _service_message(response, key)
    kind = (
        "unauthorized"
        # xAI answers a wrong key with a 400.
        if status in (401, 403) or (status == 400 and "api key" in said.lower())
        else "rate_limited"
        if status == 429
        else "http"
    )
    return ConnectFailed(
        Failure(
            kind,
            endpoint=endpoint,
            method="GET",
            status=status,
            host=urlparse(endpoint).hostname or "",
            message=said,
            retry_after=response.headers.get("retry-after"),
        )
    )


# -- API services ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Listed:
    """A service's real model list, in its own order: ``{"id", "label"}`` and what it said
    of each, when it said it (`_described`): ``ctx``, ``max_output``, ``vision``,
    ``price``, ``created``."""

    endpoint: str
    models: tuple[Mapping[str, Any], ...]


#: OpenAI's list holds every model it has; these are the ones that hold a conversation with
#: tools, and what in an id says otherwise.
_OPENAI_CHAT = re.compile(r"^(gpt-(?:[5-9]|\d\d)|o\d|codex)")
_OPENAI_NOT = re.compile(r"audio|realtime|image|tts|transcribe|search|embed|moderation|live|instruct|chat")
#: What Groq and xAI list beside the models that talk.
_NOT_CHAT = re.compile(r"whisper|orpheus|guard|safeguard|tts|imagine|embed|voice|transcribe")


def _described(service: Provider, row: Mapping[str, Any]) -> dict[str, Any] | None:
    """One row of a service's list as Cogito uses it; None for a model that cannot work here
    (no tools, or no text)."""
    model = str(row.get("id") or row.get("name") or "").strip()
    if not model:
        return None
    label = str(row.get("display_name") or row.get("name") or model).strip() or model
    out: dict[str, Any] = {"id": model, "label": label}
    if service.id == "openai" and (not _OPENAI_CHAT.match(model) or _OPENAI_NOT.search(model)):
        return None
    if service.id in ("groq", "xai") and (_NOT_CHAT.search(model) or row.get("active") is False):
        return None

    def whole(*names: str) -> int | None:
        for name in names:
            value = row.get(name)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
        return None

    ctx = whole("max_input_tokens", "context_length", "context_window", "max_model_len")
    most = whole("max_tokens", "max_completion_tokens", "max_output_tokens")
    efforts, own = _efforts(service.id, model, row)
    if efforts:
        out["efforts"] = " ".join(efforts)
        if own:
            out["effort"] = own
    takes_in = row.get("input_modalities")
    if service.id == "openrouter":
        takes = row.get("supported_parameters")
        if isinstance(takes, list) and "tools" not in takes:
            return None
        shape = row.get("architecture")
        shape = shape if isinstance(shape, Mapping) else {}
        if "text" not in (shape.get("output_modalities") or ["text"]) or model.endswith(":batch"):
            return None
        out["vision"] = "image" in (shape.get("input_modalities") or ())
        top = row.get("top_provider")
        most = top.get("max_completion_tokens") if isinstance(top, Mapping) else None
        if (price := _openrouter_price(row.get("pricing"))) is not None:
            out["price"] = price
    elif isinstance(takes_in, list):
        out["vision"] = "image" in takes_in
    elif service.id == "openai" or model == "qwen/qwen3.8-27b":
        out["vision"] = True
    if service.id == "xai" and (price := _xai_price(row)) is not None:
        out["price"] = price
    for start, window, limit in _WINDOWS.get(service.id, ()):
        if model.startswith(start):
            ctx, most = ctx or window, most or limit or None
            break
    if ctx:
        out["ctx"] = ctx
    if isinstance(most, int) and most > 0 and service.api == "openai-responses":
        out["max_output"] = most
    if "price" not in out and (known := curated_price(service.id, model)) is not None:
        out["price"] = price_fields(known)
    created = row.get("created") or row.get("created_at")
    if created:
        out["created"] = created
    return out


def _efforts(service: str, model: str, row: Mapping[str, Any]) -> tuple[list[str], str]:
    """The thinking levels a model takes, lowest first, and its own: as its row says
    (OpenRouter's ``reasoning``, xAI's ``capabilities``, DeepSeek's ``effort``) or from
    `_EFFORTS`."""
    said = row.get({"openrouter": "reasoning", "xai": "capabilities"}.get(service, "effort"))
    if isinstance(said, Mapping):
        levels = next(
            (said[k] for k in ("supported_efforts", "reasoning_effort", "supported_levels")
             if isinstance(said.get(k), list)), [],
        )
        own = next(
            (str(said[k]) for k in ("default_effort", "default_reasoning_effort", "default_level")
             if said.get(k)), "",
        )
        if levels:
            off = service == "deepseek" or (
                service == "openrouter" and said.get("mandatory") is not True
            )
            return ordered([*levels, *(["none"] if off else [])]), own
    for start, levels_text, own in _EFFORTS.get(service, ()):
        if model.startswith(start):
            return levels_text.split(), own
    return [], ""


def _xai_price(row: Mapping[str, Any]) -> dict[str, object] | None:
    """Its list counts in US cents for 100 million tokens; ours are dollars for one million
    (docs.grok.com/developers/rest-api-reference/inference/models, read 2026-12-24)."""

    def rate(name: str) -> float | None:
        value = row.get(name)
        return value / 10_000 if isinstance(value, int) and value > 0 else None

    into, out = rate("prompt_text_token_price"), rate("completion_text_token_price")
    if into is None or out is None:
        return None
    price: dict[str, object] = {"input_per_mtok": into, "output_per_mtok": out, "currency": "USD"}
    if (cached := rate("cached_prompt_text_token_price")) is not None:
        price["cache_read_per_mtok"] = cached
    above, more_in, more_out = (
        row.get("long_context_threshold"), rate("prompt_text_token_price_long_context"),
        rate("completion_text_token_price_long_context"),
    )
    if isinstance(above, int) and above > 0 and more_in and more_out:
        price["above_tokens"] = above
        price["above_input_per_mtok"], price["above_output_per_mtok"] = more_in, more_out
    return price


def _xai_sees(session: httpx.Client, key: str | None) -> dict[str, list[Any]]:
    """What each xAI model takes in, which only its other list says. Empty when that one
    does not answer: the models are still there, as models that see nothing."""
    try:
        answer = session.get(
            get("xai").base_url + "/language-models",  # type: ignore[union-attr]
            headers={"Authorization": f"Bearer {key}"},
        )
        return {str(row.get("id")): row.get("input_modalities") or [] for row in _rows(answer.json())}
    except (httpx.HTTPError, ValueError):
        return {}


def _openrouter_price(raw: object) -> dict[str, object] | None:
    """Its list's prices are strings of USD a token; ours are a million's."""
    if not isinstance(raw, Mapping):
        return None

    def rate(name: str) -> float | None:
        try:
            value = float(raw.get(name))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        return round(value * 1_000_000, 6) if value >= 0 else None  # -1: it varies

    into, out = rate("prompt"), rate("completion")
    if into is None or out is None:
        return None
    price: dict[str, object] = {
        "input_per_mtok": into, "output_per_mtok": out, "currency": "USD"
    }
    if (cached := rate("input_cache_read")) is not None:
        price["cache_read_per_mtok"] = cached
    if (written := rate("input_cache_write")) is not None:
        price["cache_write_per_mtok"] = written
    return price


def popular_for_code(client: httpx.Client | None = None) -> list[str]:
    """OpenRouter's most used models for programming, most used first (its public list by
    category, no key; "top 20 models in that category by past-week token usage",
    openrouter.ai/docs/api/api-reference/models/get-models, read 2026-12-24). Empty when it
    does not answer: the full list is still there."""
    own = client is None
    session = client or httpx.Client(timeout=6.0, follow_redirects=False)
    try:
        response = session.get(
            get("openrouter").base_url + "/models", params={"category": "programming"}  # type: ignore[union-attr]
        )
        return [str(row.get("id")) for row in _rows(response.json())]
    except (httpx.HTTPError, ValueError):
        return []
    finally:
        if own:
            session.close()

def _is_loopback(url: str) -> bool:
    """This machine: ``localhost`` or any loopback address (127.0.0.0/8, ::1)."""
    import ipaddress

    host = urlparse(url).hostname or ""
    if host in _LOOPBACK:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_local_url(url: str) -> bool:
    """A server a local entry may point at: exactly the hosts the catalog groups as local
    (`config.models`), so the entry lands among the local models with no key to ask for."""
    return (urlparse(url).hostname or "") in _LOOPBACK


def _safe_endpoint(text: str) -> str:
    """``text`` as scheme, host, port and path only. Anything that could hold a credential
    (userinfo, no host, no scheme, unparseable) gives a fixed placeholder, never the input."""
    try:
        parsed = urlparse(text)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return "(dirección no válida)"
    if parsed.scheme not in ("http", "https") or not host or "@" in parsed.netloc:
        return "(dirección no válida)"
    host = f"[{host}]" if ":" in host else host
    return f"{parsed.scheme}://{host}{f':{port}' if port else ''}{parsed.path}"[:200]


def check_base_url(url: str, *, with_key: bool) -> str:
    """A base URL a person typed, cleaned: http(s) with a host, no query or fragment, no
    trailing slash. A key is only ever sent over https, or to this machine. No failure
    carries the URL's userinfo, query or fragment."""
    cleaned = str(url or "").strip().rstrip("/")
    try:
        parsed = urlparse(cleaned)
        parsed.port  # noqa: B018 - raises on a bad port
    except ValueError:
        raise ConnectFailed(Failure("bad_url")) from None
    shown = _safe_endpoint(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ConnectFailed(Failure("bad_url", endpoint=shown))
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ConnectFailed(Failure("bad_url", endpoint=shown))
    if with_key and parsed.scheme != "https" and not _is_loopback(cleaned):
        raise ConnectFailed(Failure("insecure", endpoint=shown, host=parsed.hostname))
    return cleaned


def motoris_url(url: str, *, with_key: bool) -> str:
    """The base URL a Cogito Motoris is reached at, ending in ``/v1``. The one place that
    normalises it, for the check, the route and the saved entry."""
    cleaned = check_base_url(url or MOTORIS_URL, with_key=with_key)
    return cleaned if cleaned.endswith("/v1") else cleaned + "/v1"


def _headers(service: Provider, key: str | None) -> dict[str, str]:
    if service.api == "anthropic":
        return {"x-api-key": key or "", "anthropic-version": "2023-06-01"}
    return {"Authorization": f"Bearer {key}"} if key else {}


def _rows(document: object) -> list[Mapping[str, Any]]:
    rows = document.get("data") if isinstance(document, Mapping) else None
    if rows is None and isinstance(document, Mapping):
        rows = document.get("models")
    if not isinstance(rows, list):
        raise ValueError("no data list")
    return [row for row in rows if isinstance(row, Mapping)]


def list_models(
    service: Provider,
    key: str | None,
    *,
    base_url: str | None = None,
    client: httpx.Client | None = None,
    timeout: float = API_TIMEOUT,
) -> Listed:
    """Ask ``service`` for its models with ``key``: the connection test. Free (a list is
    not a request to a model) and real: a key the service refuses is refused here.

    Raises `ConnectFailed` with what happened, never with the key in it.
    """
    key = (key or "").strip() or None
    if service.custom_url:
        root = check_base_url(base_url or "", with_key=key is not None)
        # The rule saving applies (`cli._Connect.save`): off this machine, an entry with no
        # key could never be used. A test that passes must be one that can be saved.
        if key is None and not is_local_url(root):
            raise ConnectFailed(Failure("no_key", endpoint=root + service.models_path))
    else:
        root = service.base_url
        if key is None:
            raise ConnectFailed(Failure("no_key", endpoint=root + service.models_path))
    endpoint = root + service.models_path
    host = urlparse(endpoint).hostname or ""
    own = client is None
    session = client or httpx.Client(timeout=timeout, follow_redirects=False)
    models: list[dict[str, Any]] = []
    seen: set[str] = set()
    sees: dict[str, list[Any]] | None = None
    try:
        params: dict[str, Any] | None = None
        for _page in range(20):
            try:
                response = session.get(endpoint, headers=_headers(service, key), params=params)
            except httpx.TimeoutException:
                raise ConnectFailed(
                    Failure("timeout", endpoint=endpoint, method="GET", host=host)
                ) from None
            except httpx.HTTPError as exc:
                raise ConnectFailed(
                    Failure(
                        "unreachable",
                        endpoint=endpoint,
                        method="GET",
                        host=host,
                        message=redact(type(exc).__name__ + ": " + str(exc), key),
                    )
                ) from None
            if response.status_code != 200:
                raise refused(endpoint, response, key)
            try:
                document = response.json()
                rows = _rows(document)
            except ValueError:
                raise ConnectFailed(
                    Failure(
                        "invalid",
                        endpoint=endpoint,
                        method="GET",
                        status=200,
                        host=host,
                        message=redact((response.text or "")[:200], key),
                    )
                ) from None
            if service.id == "xai" and sees is None:
                sees = _xai_sees(session, key)
            for row in rows:
                if sees and row.get("id") in sees:
                    row = {**row, "input_modalities": sees[row["id"]]}
                described = _described(service, row)
                if described is None or described["id"] in seen:
                    continue
                seen.add(described["id"])
                models.append(described)
            document = document if isinstance(document, Mapping) else {}
            links = document.get("links")
            if document.get("has_more") is True and document.get("last_id"):  # Claude's
                params = {"after_id": str(document["last_id"])}
            elif isinstance(links, Mapping) and links.get("next") and rows:  # OpenRouter's
                params = {"limit": 1000, "offset": (params or {}).get("offset", 0) + len(rows)}
            else:
                break
    finally:
        if own:
            session.close()
    return Listed(endpoint=endpoint, models=tuple(models))


# -- Cogito Motoris -------------------------------------------------------------------------


def check_motoris_running(
    url: str,
    key: str | None,
    *,
    client: httpx.Client | None = None,
    timeout: float = API_TIMEOUT,
) -> list[str]:
    """The model ids a Cogito Motoris at ``url`` serves. It must answer `/health` as
    ``service = "strata"`` (cogito-motoris serve/server.py). The key goes to that address
    only, as a bearer. Raises `ConnectFailed`: ``plain_http``, ``no_server``,
    ``not_motoris``."""
    key = (key or "").strip() or None
    # Plain http off this machine is refused for Cogito Motoris whether or not a key is
    # typed, with its own words.
    base = motoris_url(url, with_key=False)
    parsed = urlparse(base)
    root = base[: -len("/v1")]
    host = parsed.hostname or ""
    if parsed.scheme != "https" and not _is_loopback(root):
        raise ConnectFailed(
            Failure(
                "plain_http",
                endpoint=root,
                host=host,
                message="Cogito Motoris en otra máquina necesita https; sin él la clave "
                "viaja sin cifrar.",
            )
        )
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    own = client is None
    session = client or httpx.Client(timeout=timeout, follow_redirects=False)

    def no_server(status: int | None = None, detail: str = "") -> ConnectFailed:
        return ConnectFailed(
            Failure(
                "no_server",
                endpoint=root + "/health",
                method="GET",
                status=status,
                host=host,
                message="No responde en esa dirección.",
                log=(redact(detail, key),) if detail else (),
            )
        )

    try:
        try:
            response = session.get(root + "/health", headers=headers)
        except httpx.HTTPError as exc:
            raise no_server(detail=type(exc).__name__ + ": " + str(exc)) from None
        if response.status_code != 200:
            raise no_server(response.status_code)
        try:
            document = response.json()
        except ValueError:
            document = None
        if not isinstance(document, Mapping) or document.get("service") != "strata":
            raise ConnectFailed(
                Failure(
                    "not_motoris",
                    endpoint=root + "/health",
                    method="GET",
                    status=200,
                    host=host,
                    message="Ahí responde otro servidor, no Cogito Motoris.",
                )
            )
        endpoint = root + "/v1/models"
        try:
            listed = session.get(endpoint, headers=headers)
            if listed.status_code != 200:
                raise no_server(listed.status_code)
            rows = _rows(listed.json())
        except httpx.HTTPError as exc:
            raise no_server(detail=type(exc).__name__ + ": " + str(exc)) from None
        except ValueError:
            raise ConnectFailed(
                Failure("invalid", endpoint=endpoint, method="GET", status=200, host=host)
            ) from None
    finally:
        if own:
            session.close()
    ids: list[str] = []
    for row in rows:
        model_id = str(row.get("id") or row.get("name") or "").strip()
        if model_id and model_id not in ids:
            ids.append(model_id)
    return ids


def check_motoris_install(checkout: str, config: str) -> dict[str, Any]:
    """Read a Cogito Motoris install without running it: the checkout has its own Python
    and `serve/server.py`, and the engine config names an ``exe``. Returns the checkout,
    the config as given, the model's name and the window (``--max-context``, or None)."""
    from cogito.config.models import ModelEntry, max_context_arg
    from cogito.provider.local import motoris

    folder_message = "Esa carpeta no tiene Cogito Motoris preparado."
    file_message = "Ese archivo no es una configuración de Cogito Motoris."
    root = Path(str(checkout or "").strip()).expanduser()
    path = Path(str(config or "").strip()).expanduser()
    if not path.is_absolute():
        path = root / path

    def refuse(message: str, target: Path) -> ConnectFailed:
        return ConnectFailed(Failure("not_motoris", endpoint=str(target)[:200], message=message))

    probe = ModelEntry(
        id="motoris", label="", api="openai", base_url=MOTORIS_URL, model="",
        serve="motoris", args={"motoris": str(root)},
    )
    try:
        motoris.python_for(probe)
    except ProviderError:
        raise refuse(folder_message, root) from None
    if not (root / "serve" / "server.py").is_file():
        raise refuse(folder_message, root)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise refuse(file_message, path) from None
    exe = document.get("exe") if isinstance(document, Mapping) else None
    if not isinstance(exe, str) or not exe.strip():
        raise refuse(file_message, path)
    name = document.get("model_name")
    model = name.strip() if isinstance(name, str) and name.strip() else path.stem
    ctx = max_context_arg(document.get("args"))
    return {"checkout": str(checkout).strip(), "config": str(config).strip(), "model": model, "ctx": ctx}


# -- a server on this machine ---------------------------------------------------------------


def _root_of(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ConnectFailed(Failure("bad_url", endpoint=url.strip()[:200]))
    if parsed.hostname not in _LOOPBACK:
        raise ConnectFailed(Failure("not_local", endpoint=url.strip()[:200], host=parsed.hostname))
    return f"{parsed.scheme}://{parsed.netloc}"


def local_context(
    base_url: str,
    model: str | None = None,
    *,
    client: httpx.Client | None = None,
    timeout: float = LOCAL_TIMEOUT,
) -> int | None:
    """How many tokens one request may hold on the llama.cpp server at ``base_url``: its
    `GET /props` ``default_generation_settings.n_ctx`` (tools/server/README.md, read
    2026-10-11). ``model`` is asked for as ``?model=`` (what router mode wants for its other
    per-model routes), and an answer that names another model (``model_alias`` and the
    file in ``model_path``) is not taken: a server with several models says one window.

    None for a server off this machine, one that does not say (Ollama has no such field:
    its `/api/show` gives the model's trained length, not the window it serves), or any
    failure. Never raises."""
    try:
        root = _root_of(base_url)
    except ConnectFailed:
        return None
    own = client is None
    session = client or httpx.Client(timeout=timeout, follow_redirects=False)
    try:
        response = session.get(f"{root}/props", params={"model": model} if model else None)
        document = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None
    finally:
        if own:
            session.close()
    if not isinstance(document, Mapping):
        return None
    if model and not _props_name(document, model):
        return None
    settings = document.get("default_generation_settings")
    value = settings.get("n_ctx") if isinstance(settings, Mapping) else None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


#: Where a model server on this machine listens unless told otherwise, by its own docs.
LOCAL_SERVERS = (
    ("Cogito Motoris", 8095), ("Ollama", 11434), ("LM Studio", 1234), ("llama.cpp", 8080),
)


def find_local(*, client: httpx.Client | None = None, timeout: float = 0.6) -> list[dict[str, Any]]:
    """The model servers running on this machine now: ``[{"name", "base_url", "models"}]``.
    Asks each usual address for its model list and nothing else. Another program on one of
    those ports answers something that is not a list, and is left out."""

    def ask(place: tuple[str, int]) -> dict[str, Any] | None:
        name, port = place
        base = f"http://127.0.0.1:{port}/v1"
        try:
            with contextlib.nullcontext(client) if client else httpx.Client(
                timeout=timeout, follow_redirects=False, trust_env=False
            ) as session:
                answer = session.get(f"{base}/models")
                rows = answer.json().get("data") if answer.status_code == 200 else None
        except (httpx.HTTPError, ValueError, AttributeError):
            return None
        if not isinstance(rows, list):
            return None
        ids = [
            row["id"] for row in rows
            if isinstance(row, Mapping) and isinstance(row.get("id"), str) and row["id"].strip()
        ]
        # An embedding model answers no conversation.
        chat = [model for model in ids if "embed" not in model.lower()]
        return {"name": name, "base_url": base, "models": chat[:50]} if chat else None

    with ThreadPoolExecutor(len(LOCAL_SERVERS)) as pool:
        return [found for found in pool.map(ask, LOCAL_SERVERS) if found]


#: Folders people keep checkouts in, under their home. On a Mac the last ones ask for
#: permission when read, so they are left out there.
_CHECKOUTS = (
    "", "projects", "Projects", "proyectos", "Proyectos", "repos", "code", "dev", "src", "git",
    "GitHub", "Developer", "workspace", "Documents/GitHub",
    "Documents", "Documentos", "Desktop", "Escritorio", "Downloads", "Descargas",
)
_ASKS_ON_MAC = 7
#: How many entries of one folder are looked at.
_LOOK = 400


def _motoris_places() -> list[Path]:
    home = Path.home()
    names = _CHECKOUTS[:-_ASKS_ON_MAC] if sys.platform == "darwin" else _CHECKOUTS
    places = [home / name for name in names]
    if os.name == "nt":
        import ctypes

        drive_type = ctypes.windll.kernel32.GetDriveTypeW
        # 3 is a fixed disk: a network drive that is away would hold the answer for seconds.
        places += [Path(drive) for drive in os.listdrives() if drive_type(drive) == 3]
    return places


def find_motoris(extra: Iterable[Path] = ()) -> list[dict[str, Any]]:
    """The Cogito Motoris installs on this machine that are set up: what
    `check_motoris_install` answers for each engine config its setup wrote. Looks in the
    folders its own setup remembers, in the usual places for checkouts and beside ``extra``,
    one level down; runs nothing."""
    base = os.environ.get("APPDATA") if os.name == "nt" else os.environ.get("XDG_CONFIG_HOME")
    settings = Path(base or Path.home() / ".config") / ("Strata" if os.name == "nt" else "strata")
    roots: list[Path] = []
    with contextlib.suppress(OSError, ValueError, AttributeError, TypeError):
        known = json.loads((settings / "settings.json").read_text(encoding="utf-8"))
        roots += [Path(p) for p in known.get("installs") or [] if isinstance(p, str)]
    for place in dict.fromkeys([*_motoris_places(), *extra]):
        with contextlib.suppress(OSError):
            roots.append(place)
            with os.scandir(place) as entries:
                roots += [Path(e.path) for e in itertools.islice(entries, _LOOK) if e.is_dir()]
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for root in roots:
        with contextlib.suppress(OSError):
            if not (root / "serve" / "server.py").is_file():
                continue
            real = os.path.normcase(root.resolve())
            if real in seen:
                continue
            seen.add(real)
            for config in sorted(root.glob("*.json")):
                if config.name.endswith(".shared-settings.json"):
                    continue
                with contextlib.suppress(ConnectFailed):
                    found.append(check_motoris_install(str(root), str(config)))
    return found


def _props_name(document: Mapping[str, Any], model: str) -> bool:
    """Whether a `/props` answer may be about ``model``: it names none, or names it as its
    alias or its file (with or without `.gguf`)."""
    alias = document.get("model_alias")
    path = document.get("model_path")
    names = set()
    if isinstance(alias, str) and alias.strip():
        names.add(alias.strip())
    if isinstance(path, str) and path.strip():
        stem = path.strip().replace("\\", "/").rsplit("/", 1)[-1]
        names.update({stem, stem.removesuffix(".gguf")})
    return not names or model in names


def providers_view() -> list[dict[str, Any]]:
    """The services, as the window's «SERVICIO» menu lists them."""
    return [
        {
            "id": known.id,
            "name": known.name,
            "api": known.api,
            "custom_url": known.custom_url,
            "base_url": known.base_url,
            "key_page": bool(known.key_page),
        }
        for known in PROVIDERS
    ]
