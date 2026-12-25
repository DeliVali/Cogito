"""What Tab and typing offer: commands and skills after ``/``, the project's files after
``@``."""

from __future__ import annotations

import os
import re
import subprocess
import time
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document

from . import words

if TYPE_CHECKING:
    from .session import Session

_AT = re.compile(r"(?:^|(?<=\s))@(?:\"([^\"]*)|([^\s\"]*))$")
_ATTACHED = re.compile(r"(?:^|(?<=\s))@(?:\"([^\"]+)\"|([^\s\"]+))")
#: How long a list of the project's files is good for, and how many it holds.
_FRESH_SECONDS = 5.0
_FILES = 20_000
_SHOWN = 30
_SKIPPED = {".git", "node_modules", ".venv", "__pycache__", ".cogito", "dist", "build", "target"}


def attached(text: str, root: Path) -> list[Path]:
    """The files a message names with ``@``. A word that is not a file stays a word."""
    found: list[Path] = []
    for match in _ATTACHED.finditer(text):
        name = match[1] or match[2]
        for tried in (name, name.rstrip(".,;:!?)")):
            path = Path(tried).expanduser()
            path = path if path.is_absolute() else root / path
            if path.is_file():
                if path not in found:
                    found.append(path)
                break
    return found


def project_files(root: Path) -> list[str]:
    """What git knows and does not ignore; without git, a walk that skips what is built."""
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-co", "--exclude-standard", "-z"],
            cwd=root,
            timeout=5,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8", "replace")
        return [name for name in listed.split("\0") if name][:_FILES]
    except (OSError, subprocess.SubprocessError):
        pass
    names: list[str] = []
    for folder, folders, files in os.walk(root):
        folders[:] = [name for name in folders if name not in _SKIPPED]
        names.extend(
            os.path.relpath(os.path.join(folder, name), root).replace(os.sep, "/") for name in files
        )
        if len(names) >= _FILES:
            break
    return names[:_FILES]


class Typed(Completer):
    def __init__(self, session: Session) -> None:
        self._session = session
        self._files: list[str] = []
        self._read_at = -_FRESH_SECONDS

    def get_completions(self, document: Document, complete_event: Any) -> Iterable[Completion]:
        before = document.text_before_cursor
        if before.startswith("/") and not re.search(r"\s", before):
            for name, argument, text in words.matches(before[1:], self._session.skills):
                yield Completion(
                    f"/{name}{' ' if argument else ''}",
                    -len(before),
                    display=f"/{name}{f' {argument}' if argument else ''}",
                    display_meta=text,
                )
            return
        if found := _AT.search(before):
            typed = found[1] if found[1] is not None else found[2]
            for name in self._named(typed):
                shown = f'@"{name}"' if " " in name else f"@{name}"
                yield Completion(f"{shown} ", -len(found[0]), display=name)

    def _named(self, typed: str) -> list[str]:
        now = time.monotonic()
        if now - self._read_at > _FRESH_SECONDS:
            self._files, self._read_at = project_files(self._session.root), now
        wanted = words.plain(typed)
        if not wanted:
            return sorted(self._files, key=lambda name: (name.count("/"), name))[:_SHOWN]
        ranked = []
        for name in self._files:
            whole = words.plain(name)
            at = whole.find(wanted)
            if at < 0:
                continue
            last = whole.rsplit("/", 1)[-1]
            ranked.append((not last.startswith(wanted), wanted not in last, len(name), name))
        return [name for *_, name in sorted(ranked)[:_SHOWN]]
