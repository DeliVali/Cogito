"""APP ONLY: notice a change to a configuration file while the app runs, and say so at once.

A change made in the window, by the model, by `cogito` in a terminal or in an editor all end
in the same few files, so watching the files is the one place that sees every one of them. A
file is compared by its modification time, size and inode (a replaced file has a new one):
a dozen `stat` calls a look, so looking often costs nothing that can be measured. The window's
own routes call `check` right after they write, so their change does not wait for a look.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

#: Seconds between two looks. A choice: below what a person switching from an editor to the
#: window can notice.
INTERVAL = 0.25


def _stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        found = path.stat()
    except OSError:
        return None
    return (found.st_mtime_ns, found.st_size, found.st_ino)


class ConfigWatch:
    """Calls ``on_change(areas)`` with the areas whose files changed since the last look."""

    def __init__(self, on_change: Callable[[frozenset[str]], None]) -> None:
        self._on_change = on_change
        self._files: dict[Path, tuple[str, tuple[int, int, int] | None]] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def add(self, area: str, path: Path) -> None:
        with self._lock:
            if path not in self._files:
                self._files[path] = (area, _stamp(path))

    def check(self) -> frozenset[str]:
        """Look now. Returns the areas that changed, after telling the listener."""
        changed: set[str] = set()
        with self._lock:
            for path, (area, before) in self._files.items():
                if (now := _stamp(path)) != before:
                    self._files[path] = (area, now)
                    changed.add(area)
        areas = frozenset(changed)
        if areas:
            try:
                self._on_change(areas)
            except Exception:
                log.exception("a configuration change could not be applied: %s", sorted(areas))
        return areas

    def start(self) -> None:
        def look() -> None:
            while not self._stop.wait(INTERVAL):
                self.check()

        self._thread = threading.Thread(target=look, name="cogito-config-watch", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
