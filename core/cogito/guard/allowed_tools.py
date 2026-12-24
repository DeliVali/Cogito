"""The MCP server tools the person allowed, remembered.

An MCP tool that may change something is asked about before it runs (`policy.Guard`). In
the app, «Permitir» is an answer for that tool from then on, in every project and every
later session, so the same question is never asked twice (2026-10-30: "cuando acepto un
permiso, que debería ser global, me lo vuelve a pedir luego"). Without a file the answers
last as long as the guard, which is what `chat` and every benchmark task get.

What was allowed is the tool as its server described it then. A server can change what a tool
says it does after it was allowed, which the model reads as instructions, so a definition that
changed is asked about again (OWASP's MCP Security Cheat Sheet and
modelcontextprotocol.io/docs/tutorials/security/local-server-security, read 2026-12-24). An
answer kept from before definitions were written takes the first one seen.

Only tools are remembered, by how the person knows them ("server · tool"). A deletion or a
system package is never remembered here: those are asked every time.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path


class AllowedTools:
    """A set of tool labels, kept in ``path`` when one is given.

    The file is read again when it changed, so a tool allowed in one window's session is
    allowed in another's without a restart."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._labels: set[str] = set()
        #: The definition each was allowed with, hashed (`ExternalTool.definition`).
        self._definitions: dict[str, str] = {}
        self._stamp: tuple[int, int] | None = None

    def __contains__(self, label: object) -> bool:
        with self._lock:
            self._reload()
            return label in self._labels

    def allows(self, label: str, definition: str) -> bool:
        with self._lock:
            self._reload()
            if label not in self._labels:
                return False
            if not definition:
                return True
            if label not in self._definitions:
                self._definitions[label] = definition
                self._save()
            return self._definitions[label] == definition

    def add(self, label: str, definition: str = "") -> None:
        with self._lock:
            self._reload()
            if label in self._labels and (
                not definition or self._definitions.get(label) == definition
            ):
                return
            self._labels.add(label)
            if definition:
                self._definitions[label] = definition
            self._save()

    def _reload(self) -> None:
        if self._path is None:
            return
        try:
            stat = self._path.stat()
        except OSError:
            return
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp == self._stamp:
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # A file that cannot be read allows nothing more; the person is asked again.
            return
        tools = data.get("tools") if isinstance(data, dict) else None
        if isinstance(tools, list):
            self._labels |= {label for label in tools if isinstance(label, str)}
        definitions = data.get("definitions") if isinstance(data, dict) else None
        if isinstance(definitions, dict):
            self._definitions.update({str(k): str(v) for k, v in definitions.items()})
        self._stamp = stamp

    def _save(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            spare = self._path.with_name(self._path.name + ".tmp")
            spare.write_text(
                json.dumps(
                    {"tools": sorted(self._labels), "definitions": self._definitions},
                    ensure_ascii=False, indent=2, sort_keys=True,
                ) + "\n",
                encoding="utf-8",
            )
            os.replace(spare, self._path)
            stat = self._path.stat()
            self._stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            # Not saved: the tool stays allowed for this guard, and is asked again later.
            pass
