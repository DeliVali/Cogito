"""Connecting services with a key: paste one, Cogito says whose it is, tests it for free and
keeps it; then choose models, or take everything out again.

The window's «Claves» panel, the welcome and `/connect` all use this. A key goes only to the
service it is for (`config.services.detect`), is stored only once that service has accepted
it, and never comes back out: what is shown is its last four characters.

Connecting a service whose newest models are easy to tell (Claude, OpenAI, xAI, DeepSeek)
adds them at once; OpenRouter and Groq list what they have, the most used for programming
first, and the person picks. A model taken out is remembered, so the daily look for new
Claude models (`claude_models`) does not bring it back.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from cogito.config import models as catalog_config
from cogito.config import paths, secrets, services
from cogito.config.models import ModelEntry
from cogito.errors import CogitoError
from cogito.provider import connect

#: How long one opening of the panel may reuse a service's list.
_LIST_SECONDS = 600.0

_VERSIONED = re.compile(r"^gpt-(?P<v>\d+(?:\.\d+)?)-(?P<family>[a-z]+)$")
_GROK = re.compile(r"^grok-(?P<v>\d+(?:\.\d+)?)$")


def _removed_file() -> Path:
    return paths.config_dir() / "removed-models.json"


def removed_models() -> set[str]:
    """Models the person took out, by the service's id for them."""
    try:
        listed = json.loads(_removed_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {m for m in listed if isinstance(m, str)} if isinstance(listed, list) else set()


def _remember_removed(gone: Iterable[str], back: Iterable[str] = ()) -> None:
    kept = (removed_models() | set(gone)) - set(back)
    target = paths.ensure(paths.config_dir()) / _removed_file().name
    target.write_text(json.dumps(sorted(kept), indent=1) + "\n", encoding="utf-8")


def newest(service_id: str, listed: Sequence[Mapping[str, Any]]) -> list[str]:
    """The current model of each family, for a service where the names say so."""
    if service_id == "anthropic":
        from cogito.provider.claude_models import newest_per_family

        return [str(row["id"]) for row in newest_per_family(listed)]  # type: ignore[arg-type]
    if service_id == "deepseek":
        return [str(row["id"]) for row in listed][:2]
    shape = {"openai": _VERSIONED, "xai": _GROK}.get(service_id)
    if shape is None:
        return []
    best: dict[str, tuple[float, str]] = {}
    for row in listed:
        found = shape.match(str(row["id"]))
        if found is None:
            continue
        family = found.groupdict().get("family") or ""
        version = float(found["v"])
        if family not in best or version > best[family][0]:
            best[family] = (version, str(row["id"]))
    return [model for _, model in best.values()]


def _suggested(added: Sequence[ModelEntry]) -> str | None:
    """Of the models just added, the one to start with: each service's all-round model for
    long coding work (Opus, Sol), else the first."""
    for word in ("opus", "-sol"):
        for entry in added:
            if word in entry.model:
                return entry.model
    return added[0].model if added else None


def _hint(key: str | None) -> str | None:
    return f"…{key[-4:]}" if key and len(key) >= 12 else None


class Accounts:
    """The services connected and their models. Every method answers a plain dict for
    `server/connect.py`; none holds a key."""

    def __init__(
        self,
        catalog: Any,
        *,
        active: Callable[[], str | None] = lambda: None,
        describe: Callable[[ModelEntry], Mapping[str, Any]] | None = None,
        rekeyed: Callable[[ModelEntry], None] = lambda entry: None,
        models_path: Path | None = None,
        client: httpx.Client | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        import time

        self._catalog = catalog
        self._active = active
        self._describe = describe or (lambda entry: {"id": entry.id, "label": entry.label})
        #: Called with the entry being served when its key changed.
        self._rekeyed = rekeyed
        self._path = models_path
        self._client = client
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._lists: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    # -- what there is -----------------------------------------------------------------

    def _entries(self, service_id: str) -> list[ModelEntry]:
        return [
            entry
            for entry in self._catalog.entries
            if (found := services.for_url(entry.base_url)) is not None and found.id == service_id
        ]

    def _key(self, service: services.Service) -> tuple[str | None, str | None]:
        """The service's key and where it is: ``app`` (the panel can change it), or ``file``
        or ``env`` (a file or variable the person's models name)."""
        if key := secrets.get("services", service.id):
            return key, "app"
        for entry in self._entries(service.id):
            with contextlib.suppress(CogitoError):
                if key := secrets.model_key(entry):
                    where = "app"
                    if entry.api_key_file:
                        where = "file"
                    elif entry.api_key_env and not secrets.get("models", entry.id):
                        where = "env"
                    return key, where
        return None, None

    def view(self) -> dict[str, Any]:
        """``{"services": [...], "own": [...]}``: each service with whether it is connected,
        and the entries of servers the person set up themselves."""
        active = self._active()

        def row(entry: ModelEntry) -> dict[str, Any]:
            return {**self._describe(entry), "active": entry.id == active}

        listed = []
        known: set[str] = set()
        for service in services.SERVICES:
            if service.custom_url:
                continue
            key, where = self._key(service)
            entries = self._entries(service.id)
            known.update(entry.id for entry in entries)
            listed.append(
                {
                    "id": service.id,
                    "name": service.short,
                    "kind": service.kind,
                    "connected": key is not None,
                    "hint": _hint(key),
                    "where": where,
                    "looks": service.key_hint,
                    "key_page": bool(service.key_page),
                    "models": [row(entry) for entry in entries],
                }
            )
        own = [row(entry) for entry in self._catalog.entries if entry.id not in known]
        return {"services": listed, "own": own}

    @staticmethod
    def detect(body: Mapping[str, Any]) -> dict[str, Any]:
        found = services.detect(str(body.get("key") or ""))
        return {
            "service": found.service,
            "candidates": [
                {"id": s.id, "name": s.short if not s.custom_url else s.name}
                for c in found.candidates
                if (s := services.get(c)) is not None
            ],
            "problem": found.problem,
        }

    # -- connecting ----------------------------------------------------------------------

    def connect(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Test a pasted key with its service and keep it. ``service`` only when the key's
        shape could not say. Answers the service, its models and which were added."""
        text = body.get("key")
        if not isinstance(text, str):
            return {"error": "key must be text"}
        key = services.clean(text)
        found = services.detect(text)
        if found.problem is not None:
            return {"ok": False, "problem": found.problem, "service": found.service}
        chosen = body.get("service")
        if found.service is not None:
            chosen = found.service  # the key itself says; a wrong menu choice never sends it
        elif chosen not in found.candidates:
            return {**self.detect({"key": key}), "ok": False, "problem": "ambiguous"}
        service = services.get(str(chosen))
        if service is None or service.custom_url:
            return {"error": "unknown service"}
        try:
            if service.kind != "models":
                usage = self._usage(service, key)
            else:
                listed = self._list(service, key, fresh=True)
        except connect.ConnectFailed as exc:
            return {"ok": False, "service": service.id, "failure": exc.failure.as_dict()}
        with self._lock:
            entries = self._entries(service.id)
            secrets.store_service_key(
                service.id, key, [e.id for e in entries if not (e.api_key_env or e.api_key_file)]
            )
        for entry in entries:
            if entry.id == self._active():
                self._rekeyed(entry)
        answer = {"ok": True, "service": service.id, "name": service.short, "kind": service.kind}
        if service.kind != "models":
            return {**answer, "usage": usage}
        added = self._add(service, newest(service.id, listed), listed) if not entries else []
        return {
            **answer,
            "added": [dict(self._describe(entry)) for entry in added],
            "suggested": _suggested(added),
            "models": self._rows(service, listed),
        }

    def _usage(self, service: services.Service, key: str) -> dict[str, Any]:
        """Its usage or balance page: free, and refused for a wrong key."""
        endpoint = service.base_url + service.models_path
        host = urlparse(endpoint).hostname or ""
        own = self._client is None
        session = self._client or httpx.Client(timeout=connect.API_TIMEOUT)
        try:
            headers = (
                {"xi-api-key": key} if service.id == "elevenlabs"
                else {"Authorization": f"Bearer {key}"}
            )
            response = session.get(endpoint, headers=headers)
            if response.status_code in (401, 403) and "permission" in response.text.lower():
                # The service knows the key: it only may not read this page.
                return {"credits": None}
            if response.status_code != 200:
                raise connect.refused(endpoint, response, key)
            document = response.json()
        except httpx.TimeoutException:
            raise connect.ConnectFailed(
                connect.Failure("timeout", endpoint=endpoint, method="GET", host=host)
            ) from None
        except (httpx.HTTPError, ValueError) as exc:
            raise connect.ConnectFailed(
                connect.Failure(
                    "unreachable", endpoint=endpoint, method="GET", host=host,
                    message=connect.redact(f"{type(exc).__name__}: {exc}", key),
                )
            ) from None
        finally:
            if own:
                session.close()
        if service.kind == "making":
            held = document.get("data") if isinstance(document, Mapping) else None
            held = held if isinstance(held, Mapping) else document
            if not isinstance(held, Mapping):
                return {"credits": None}
            left = held.get("balance")
            if service.id == "elevenlabs":
                with contextlib.suppress(TypeError, KeyError):
                    left = held["character_limit"] - held["character_count"]
            return {"credits": left}
        account = document.get("account") if isinstance(document, Mapping) else None
        account = account if isinstance(account, Mapping) else {}
        return {
            "plan": account.get("current_plan"),
            "used": account.get("plan_usage"),
            "limit": account.get("plan_limit"),
        }

    # -- models ----------------------------------------------------------------------------

    def _list(
        self, service: services.Service, key: str, *, fresh: bool = False
    ) -> list[dict[str, Any]]:
        held = self._lists.get(service.id)
        if held is not None and not fresh and self._clock() - held[0] < _LIST_SECONDS:
            return held[1]
        listed = [dict(m) for m in connect.list_models(service, key, client=self._client).models]
        if service.id == "openrouter":
            rank = {m: n for n, m in enumerate(connect.popular_for_code(self._client))}
            for row in listed:
                if row["id"] in rank:
                    row["popular"] = rank[row["id"]] + 1
            listed.sort(key=lambda row: row.get("popular", len(rank) + 1))
        self._lists[service.id] = (self._clock(), listed)
        return listed

    def _rows(
        self, service: services.Service, listed: Sequence[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        have = {entry.model: entry.id for entry in self._entries(service.id)}
        first = set(newest(service.id, listed))
        return [
            {**row, "entry": have.get(row["id"]), "newest": row["id"] in first} for row in listed
        ]

    def models(self, service_id: str) -> dict[str, Any]:
        """What a connected service offers, each with the entry that has it, if any."""
        service = services.get(service_id)
        if service is None or service.kind != "models" or service.custom_url:
            return {"error": "unknown service"}
        key, _ = self._key(service)
        if key is None:
            return {"error": "not connected"}
        try:
            listed = self._list(service, key)
        except connect.ConnectFailed as exc:
            return {"ok": False, "service": service.id, "failure": exc.failure.as_dict()}
        return {"ok": True, "service": service.id, "models": self._rows(service, listed)}

    def _add(
        self,
        service: services.Service,
        wanted: Iterable[str],
        listed: Sequence[Mapping[str, Any]],
    ) -> list[ModelEntry]:
        rows = {row["id"]: row for row in listed}
        have = {entry.model for entry in self._entries(service.id)}
        added = []
        today = date.today().isoformat()
        for model in wanted:
            row = rows.get(model)
            if row is None or model in have:
                continue
            args = {
                name: row[name]
                for name in ("ctx", "max_output", "vision", "efforts", "effort")
                if row.get(name) and not (service.api == "anthropic" and name != "ctx")
            }
            added.append(
                catalog_config.append_entry(
                    {
                        "label": row["label"],
                        "api": service.api,
                        "base_url": service.base_url,
                        "model": model,
                        "args": args,
                        "price": row.get("price"),
                    },
                    comment=f"Added by COGITO on {today}. Its key is {service.short}'s, in "
                    "secrets.toml.",
                    path=self._path,
                    id_base=model if model.startswith(service.id) else f"{service.id}-{model}",
                    reserved=secrets.names("models"),
                )
            )
            have.add(model)
        if added:
            _remember_removed((), [entry.model for entry in added])
            self._catalog.reload()
        return added

    def add_model(self, service_id: str, body: Mapping[str, Any]) -> dict[str, Any]:
        service = services.get(service_id)
        model = body.get("model")
        if service is None or not isinstance(model, str) or not model:
            return {"error": "service and model are required"}
        for entry in self._entries(service.id):
            if entry.model == model:
                return {"model": dict(self._describe(entry))}
        listed = self.models(service_id)
        if not listed.get("ok"):
            return listed
        added = self._add(service, [model], listed["models"])
        if not added:
            return {"error": "unknown model"}
        return {"model": dict(self._describe(added[0]))}

    # -- taking out --------------------------------------------------------------------------

    def _in_use(self, entries: Iterable[ModelEntry]) -> dict[str, Any] | None:
        active = self._active()
        used = next((e for e in entries if e.id == active), None)
        if used is None:
            return None
        return {"ok": False, "problem": "in_use", "model": dict(self._describe(used))}

    def remove_model(self, entry_id: str) -> dict[str, Any]:
        """Take one model out of the list. Not the one being used: the window would be left
        on a model that is no longer there."""
        try:
            entry = self._catalog.get(entry_id)
        except CogitoError:
            return {"error": "unknown model"}
        if (used := self._in_use([entry])) is not None:
            return used
        catalog_config.remove_entries([entry_id], path=self._path)
        secrets.delete("models", entry_id)
        if services.for_url(entry.base_url) is not None:
            _remember_removed([entry.model])
        self._catalog.reload()
        return {"ok": True, "removed": entry_id}

    def disconnect(self, service_id: str) -> dict[str, Any]:
        """Forget a service's key and take its models out of the list."""
        service = services.get(service_id)
        if service is None:
            return {"error": "unknown service"}
        entries = self._entries(service_id)
        if (used := self._in_use(entries)) is not None:
            return used
        catalog_config.remove_entries([e.id for e in entries], path=self._path)
        secrets.forget_service(service_id, [e.id for e in entries])
        self._lists.pop(service_id, None)
        self._catalog.reload()
        return {"ok": True, "removed": service_id}

    def consolidate(self) -> None:
        """Older versions kept a copy of the key for each model. Where a service's copies are
        all the same key they become the service's one key; different ones stay as they are."""
        for service in services.SERVICES:
            if service.kind != "models" or service.custom_url:
                continue
            if secrets.get("services", service.id):
                continue
            held = {e.id: secrets.get("models", e.id) for e in self._entries(service.id)}
            keys = {key for key in held.values() if key}
            if len(keys) == 1:
                secrets.store_service_key(service.id, keys.pop(), held)
