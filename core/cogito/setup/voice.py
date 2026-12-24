"""The voice on this computer: one model that speaks and one that listens (`config/voice.py`
says which and why). Two components, so a person who only wants to be read to downloads
129 MB and not 617. Each is the model's own archive from sherpa-onnx's releases, pinned by
digest; its ``finish`` step builds the engine's venv from the hashed lock, once for both.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import date
from pathlib import Path

from cogito.config import voice
from cogito.setup.install import InstallFailed
from cogito.setup.voice_lock import LOCK

_RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
SPEAK_URL = f"{_RELEASES}/tts-models/{voice.SPEAK_FOLDER}.tar.bz2"
SPEAK_BYTES = 128_774_318
SPEAK_SHA256 = "82fa96f91c4ef8abaae3a14a3f4153facf88bed821d1f7331cec2700f432c427"
LISTEN_URL = f"{_RELEASES}/asr-models/{voice.LISTEN_FOLDER}.tar.bz2"
LISTEN_BYTES = 488_343_609
LISTEN_SHA256 = "daf34ca320386195087cf4a8fe1080b50cc3da2a5648a6a06291f69be5ca18e8"
#: The engine's two wheels, the largest platform's, rounded up.
ENGINE_BYTES = 30_000_000

_BUILDING = threading.Lock()


def _engine(
    components_dir: Path | None,
    *,
    run: Callable[..., subprocess.CompletedProcess],
    timeout: float,
) -> None:
    from cogito.setup.searxng import _fail

    venv, python = voice.venv_dir(components_dir), str(voice.python(components_dir))
    imports = [python, "-c", "import sherpa_onnx"]

    def step(name: str, argv: list[str]) -> None:
        try:
            result = run(argv, capture_output=True, text=True, timeout=timeout,
                         stdin=subprocess.DEVNULL, env={**os.environ, "PIP_NO_INPUT": "1",
                              "PYTHONDONTWRITEBYTECODE": "1"})
        except subprocess.TimeoutExpired as exc:
            raise InstallFailed("offline", f"{name} timed out after {int(timeout)} s") from exc
        except OSError as exc:
            raise InstallFailed("other", f"{name} could not run: {exc}") from exc
        if result.returncode != 0:
            raise _fail(name, result)

    if Path(python).is_file():
        try:
            return step("checking the voice engine", imports)
        except InstallFailed:
            pass  # half built, by an install that was cut: built again
    shutil.rmtree(venv, ignore_errors=True)
    try:
        step("creating the virtual environment", [sys.executable, "-m", "venv", str(venv)])
        lock = venv / "requirements.lock"
        lock.write_text(LOCK, encoding="utf-8")
        step(
            "installing the voice engine",
            [python, "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
             "--only-binary=:all:", "--require-hashes", "--no-deps", "-r", str(lock)],
        )
        step("checking the voice engine", imports)
    except BaseException:
        shutil.rmtree(venv, ignore_errors=True)
        raise


def _finish(component: str) -> Callable[..., None]:
    def finish(
        components_dir: Path | None = None,
        *,
        run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        today: Callable[[], date] = date.today,
        timeout: float = 900.0,
    ) -> None:
        if not voice.model_dir(component, components_dir).is_dir():
            raise InstallFailed("other", "the voice model is not downloaded")
        with _BUILDING:
            _engine(components_dir, run=run, timeout=timeout)
        voice.marker(component, components_dir).write_text(
            json.dumps({"installed_at": today().isoformat()}), encoding="utf-8"
        )

    return finish


finish_speak = _finish(voice.SPEAK_ID)
finish_listen = _finish(voice.LISTEN_ID)
