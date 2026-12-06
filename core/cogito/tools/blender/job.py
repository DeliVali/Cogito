"""The files the core and the driver exchange for one call.

A job is a folder under Cogito's cache: `job.json` (what to do), `script.py` (the model's
Python, kept as a file so an error names its lines), and what the driver leaves:
`result.json`, then `images.json` and the views, or `api.json`. Under the cache and not
/tmp, which a Flatpak and the sandbox both hide.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any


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
        return self._read("images.json")

    def api(self) -> dict[str, Any] | None:
        return self._read("api.json")

    def close(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
