"""The files the core and the driver exchange for one call.

A job is a folder under Cogito's cache: `job.json` (what to do), `script.py` (the model's
Python, kept as a file so an error names its lines), and what the driver leaves:
`result.json`, then `images.json` and the views, or `api.json`. Under the cache and not
/tmp, which a Flatpak and the sandbox both hide.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: A view's name: a plain word, as the driver names them (`persp`, `front`, `window`).
_VIEW = re.compile(r"[a-z][a-z0-9_]{0,31}")
#: The most a drawn view may weigh: a tile is a few hundred kilobytes.
MAX_IMAGE_BYTES = 32 << 20


class Job:
    def __init__(self, cache: Path) -> None:
        jobs = cache / "jobs"
        jobs.mkdir(parents=True, exist_ok=True)
        self.folder = Path(tempfile.mkdtemp(prefix="job-", dir=jobs))

    def write(
        self,
        action: str,
        *,
        blend: Path | None = None,
        save_to: Path | None = None,
        options: Mapping[str, Any] | None = None,
        script: str | None = None,
    ) -> Path:
        """Write the job and return its file, which the driver is started with."""
        job: dict[str, Any] = {
            "action": action,
            "blend": str(blend) if blend is not None else None,
            "save_to": str(save_to) if save_to is not None else None,
            "out_dir": str(self.folder),
            "options": dict(options or {}),
        }
        if script is not None:
            source = self.folder / "script.py"
            source.write_text(script, encoding="utf-8")
            job["script"] = str(source)
        path = self.folder / "job.json"
        path.write_text(json.dumps(job), encoding="utf-8")
        return path

    def _read(self, name: str) -> dict[str, Any] | None:
        try:
            data = json.loads((self.folder / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def result(self) -> dict[str, Any] | None:
        return self._read("result.json")

    def images(self) -> dict[str, Any] | None:
        """What the driver drew. The job's folder is writable by the script, so a view is
        kept only when its name is a plain word and its file a regular file directly in
        the folder, not a link and not too large: a name like `/home/me/photo` would
        otherwise be joined into a path outside the project, and a link or a huge file
        read whole into the core."""
        data = self._read("images.json")
        if data is None:
            return None
        tiles = data.get("tiles")
        data["tiles"] = [
            tile for tile in (tiles if isinstance(tiles, list) else ())
            if isinstance(tile, dict) and self._drawn(tile.get("view"), tile.get("path"))
        ]
        return data

    def _drawn(self, view: object, path: object) -> bool:
        if not isinstance(view, str) or not _VIEW.fullmatch(view):
            return False
        if not isinstance(path, str) or Path(path).parent != self.folder:
            return False
        try:
            status = os.lstat(path)
        except OSError:
            return False
        return stat.S_ISREG(status.st_mode) and status.st_size <= MAX_IMAGE_BYTES

    def api(self) -> dict[str, Any] | None:
        return self._read("api.json")

    def close(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
