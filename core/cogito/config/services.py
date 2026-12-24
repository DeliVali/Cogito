"""The services a person connects with a key, and whose key a pasted one is.

A hand-written table, never written by a model. One key per service is kept
(`config.secrets`, ``[services]``), and every model of that service uses it.

`detect` reads only the key's own shape. A shape two services share is asked about, and a
key is never tried on one service after another to find out: that would hand it to
companies it does not belong to.

Sources, each read 2026-12-24 unless dated:

- OpenRouter: openrouter.ai/docs/api/reference/authentication (`sk-or-v1-` and 64 hex
  digits; management keys look the same). Its plain `/models` answers any key, so the list
  that tests one is `/models/user`.
- Claude: the `sk-ant-api03-` shape from its console; `sk-ant-admin01-` keys manage an
  organization and `sk-ant-oat01-` tokens are a Claude plan's sign-in, which other apps may
  not use (code.claude.com/docs/en/legal-and-compliance).
- OpenAI: `sk-proj-`, `sk-svcacct-` and the older `sk-` with `T3BlbkFJ` in the middle;
  `sk-admin-` keys cannot run a model. Tools need the Responses API (`provider.responses_api`).
- xAI: `xai-`; docs.x.ai (base URL `https://api.grok.com/v1`, Responses API).
- DeepSeek: `sk-` and 32 hex digits; api-docs.deepseek.com/guides/responses_api.
- Groq: `gsk_`; console.groq.com/docs/models (2026-09-29).
- Tavily: `tvly-`; docs.tavily.com/documentation/api-reference/endpoint/usage, a free call.
- Tripo: `tsk_`; developers.tripo3d.ai/en/docs/account and its Python SDK's reference.
  Meshy: `msy_`; docs.meshy.ai/en/api/v2/balance. Both make 3D models (`provider.media.mesh`).
- ElevenLabs: `sk_` and hex digits; elevenlabs.io/docs/api-reference/user/subscription/get. A
  key limited to some permissions needs `user_read` for it: without it the key is kept and its
  credits are not known. It makes music, effects and speech.
  These three are tested by asking the balance, which is free.
- The shapes, checked against the rules secret scanners publish (gitleaks, trufflehog,
  betterleaks, OpenRouter's secret-formats page). An OpenAI key always has `T3BlbkFJ` in it,
  so `sk-` and 32 hex digits is DeepSeek's or Qwen's (`sk-` and one key for each region:
  alibabacloud.com/help/en/model-studio/get-api-key), never OpenAI's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse


@dataclass(frozen=True, slots=True)
class Service:
    """One service. ``models_path`` is what a key is tested with: a list costs nothing."""

    id: str
    #: The section header the model menu shows for its models.
    name: str
    #: The name in a sentence and after a model's label.
    short: str
    #: The wire dialect of a new entry; "" for a service with no models.
    api: str
    base_url: str
    models_path: str
    #: Where its own console makes a key.
    key_page: str | None
    #: What its keys start with, shown as a hint.
    key_hint: str = ""
    #: ``models``, ``search`` (the web) or ``making`` (3D models or sound, `provider.media`).
    kind: str = "models"
    #: Its base URL is typed by the person.
    custom_url: bool = False


SERVICES: tuple[Service, ...] = (
    Service("openrouter", "OPENROUTER API", "OpenRouter", "openai-responses",
            "https://openrouter.ai/api/v1", "/models/user",
            "https://openrouter.ai/settings/keys", "sk-or-v1-"),
    Service("anthropic", "CLAUDE API", "Claude", "anthropic",
            "https://api.anthropic.com", "/v1/models",
            "https://platform.claude.com/settings/keys", "sk-ant-api03-"),
    Service("openai", "OPENAI API", "OpenAI", "openai-responses",
            "https://api.openai.com/v1", "/models",
            "https://platform.openai.com/api-keys", "sk-proj-"),
    Service("xai", "XAI API", "xAI", "openai-responses",
            "https://api.grok.com/v1", "/models", "https://console.x.ai", "xai-"),
    Service("deepseek", "DEEPSEEK API", "DeepSeek", "openai-responses",
            "https://api.deepseek.com", "/models",
            "https://platform.deepseek.com/api_keys", "sk-"),
    Service("groq", "GROQ API", "Groq", "openai",
            "https://api.groq.com/openai/v1", "/models",
            "https://console.groq.com/keys", "gsk_"),
    Service("tavily", "TAVILY", "Tavily", "", "https://api.tavily.com", "/usage",
            "https://app.tavily.com", "tvly-", kind="search"),
    Service("tripo", "TRIPO", "Tripo", "", "https://openapi.tripo3d.ai/v3", "/account/balance",
            "https://platform.tripo3d.ai/api-keys", "tsk_", kind="making"),
    Service("meshy", "MESHY", "Meshy", "", "https://api.meshy.ai/openapi", "/v2/balance",
            "https://www.meshy.ai/settings/api", "msy_", kind="making"),
    Service("elevenlabs", "ELEVENLABS", "ElevenLabs", "", "https://api.elevenlabs.io",
            "/v1/user/subscription", "https://elevenlabs.io/app/settings/api-keys", "sk_",
            kind="making"),
    Service("other", "Otro compatible con OpenAI", "API", "openai", "", "/models", None,
            custom_url=True),
)

_BY_ID = {service.id: service for service in SERVICES}


def get(service_id: str) -> Service | None:
    return _BY_ID.get(service_id)


def for_url(base_url: str) -> Service | None:
    """The service behind a catalog entry's address, or None for any other host."""
    host = urlparse(base_url).hostname or ""
    if host in ("api.x.ai", "x.ai"):
        return _BY_ID["xai"]
    return next(
        (s for s in SERVICES if s.base_url and urlparse(s.base_url).hostname == host), None
    )


@dataclass(frozen=True, slots=True)
class Detection:
    """Whose a key is. ``service`` when its shape says; else ``candidates`` to ask about.
    ``problem`` names a key that cannot be used: ``empty``, ``not_a_key``, ``admin``
    (manages an account, runs no model), ``subscription`` (a plan's sign-in, which its
    company keeps to its own apps), ``google`` (a Gemini key: its models are reached through
    OpenRouter, since its tool calls need fields the OpenAI shape has no place for)."""

    service: str | None = None
    candidates: tuple[str, ...] = ()
    problem: str | None = None


_SHAPES: tuple[tuple[str, Detection], ...] = (
    (r"sk-ant-oat\d*-", Detection("anthropic", problem="subscription")),
    (r"sk-ant-admin\d*-", Detection("anthropic", problem="admin")),
    (r"sk-ant-", Detection("anthropic")),
    (r"sk-or-", Detection("openrouter")),
    (r"sk-admin-", Detection("openai", problem="admin")),
    (r"sk-(proj|svcacct|None)-", Detection("openai")),
    (r"sk-[A-Za-z0-9_-]*T3BlbkFJ", Detection("openai")),
    (r"xai-", Detection("xai")),
    (r"gsk_", Detection("groq")),
    (r"tvly-", Detection("tavily")),
    (r"tsk_", Detection("tripo")),
    (r"msy_", Detection("meshy")),
    (r"sk_[0-9a-f]{40,}$", Detection("elevenlabs")),
    (r"AIza[A-Za-z0-9_-]{35}$|AQ\.", Detection(problem="google")),
    # DeepSeek's shape and Qwen's, whose keys also need a region.
    (r"sk-[0-9a-f]{32}$", Detection(candidates=("deepseek", "other"))),
    (r"sk-(sp|api)-", Detection(candidates=("other",))),
    (r"sk-", Detection(candidates=("openai", "other"))),
)

#: What a person copies around a key: `OPENAI_API_KEY=...`, `export`, quotes, `Bearer`.
_WRAPPED = re.compile(r"^(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*\s*[=:]\s*|^bearer\s+", re.IGNORECASE)


def clean(text: str) -> str:
    """The key in what was pasted, without what often comes around it."""
    line = next((part.strip() for part in str(text or "").splitlines() if part.strip()), "")
    return _WRAPPED.sub("", line).strip().strip("'\"`,;").strip()


def _named(text: str) -> str | None:
    """The service a pasted `DEEPSEEK_API_KEY=...` names, or None."""
    found = re.search(r"([A-Za-z][A-Za-z0-9_]*)\s*[=:]", str(text or ""))
    name = found.group(1).lower() if found else ""
    return next((s.id for s in SERVICES if not s.custom_url and name.startswith(s.id)), None)


def detect(text: str) -> Detection:
    key = clean(text)
    if not key:
        return Detection(problem="empty")
    if re.search(r"\s", key) or not key.isascii() or len(key) < 16:
        return Detection(problem="not_a_key")
    for shape, found in _SHAPES:
        if re.match(shape, key):
            named = _named(text)
            return Detection(named) if named in found.candidates else found
    return Detection(candidates=("other",))


#: A key inside other text: only shapes no ordinary word has.
_IN_TEXT = re.compile(
    r"(?<![A-Za-z0-9_-])(?:sk-(?:ant|or|proj|svcacct|admin)-|xai-|gsk_|tvly-|tsk_|msy_|sk_[0-9a-f]|AIza)"
    r"[A-Za-z0-9_-]{20,}"
)


def find_key(text: str) -> str | None:
    """A key a person wrote in a message, so it can be kept out of the conversation."""
    found = _IN_TEXT.search(text or "")
    if found:
        return found.group(0)
    alone = clean(text)
    return alone if re.fullmatch(r"sk-[A-Za-z0-9_-]{24,}", alone) else None
