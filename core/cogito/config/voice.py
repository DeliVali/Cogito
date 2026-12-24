"""Where the voice on this computer lives once installed (`setup/voice.py` installs it,
`provider/media/ondevice.py` uses it).

Two models under one engine, sherpa-onnx (Apache 2.0, the processor alone, no torch):

- Speaking: Supertonic 3 (code MIT, weights OpenRAIL-M: free to use and sell, with a list of
  forbidden uses). 129 MB, ten voices, 31 languages, 44.1 kHz.
- Listening: NVIDIA Parakeet TDT 0.6B v3 (CC BY 4.0). 488 MB, 25 European languages, the
  language found by itself, with punctuation.

Chosen by measuring here, 2026-12-24, on two threads of a 4-core server: ten Spanish
sentences' worth of text said by each and heard back by Parakeet. Supertonic, every voice:
0 to 1 word wrong of 84, 3.1 times faster than speech. Kokoro 82M (its own runtime; three
Spanish voices, 354 MB): 2 of 84, 1.8 to 2.9 times. sherpa-onnx 2 has no Spanish front end
for Kokoro or Piper. Qwen3-TTS 0.6B reads best in a published Spanish test, at half the
speed of speech on a processor (github.com/5uck1ess/tts-bench, read 2026-12-24). Hearing the
same clips: Parakeet 0 of 336 words wrong; a Spanish-only model of 103 MB, 16.
"""

from __future__ import annotations

import os
from pathlib import Path

from cogito.config import paths

#: The components (`setup/catalog.py`), and the engine's folder, which both share.
SPEAK_ID = "voice"
LISTEN_ID = "voice-listen"
ENGINE = "voice-engine"
ENGINE_VERSION = "2.0.4"

#: The place Voz's id for it (`config.roles`).
MODEL = "supertonic-3"
LABEL = "Supertonic 3, en este equipo"
SPEAK_VERSION = "2026-05-11"
SPEAK_FOLDER = f"sherpa-onnx-supertonic-3-tts-int8-{SPEAK_VERSION}"
LISTEN_VERSION = "0.6b-v3"
LISTEN_FOLDER = f"sherpa-onnx-nemo-parakeet-tdt-{LISTEN_VERSION}-int8"

#: The model's speakers in its own order.
VOICES = tuple(f"{who} {n}" for who in ("Mujer", "Hombre") for n in range(1, 6))


def _root(components_dir: Path | None) -> Path:
    return components_dir or paths.components_dir()


def venv_dir(components_dir: Path | None = None) -> Path:
    return _root(components_dir) / ENGINE / ENGINE_VERSION


def python(components_dir: Path | None = None) -> Path:
    return venv_dir(components_dir) / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )


def marker(component: str, components_dir: Path | None = None) -> Path:
    """Written last, named by both versions, so an older install reads as not there."""
    version = SPEAK_VERSION if component == SPEAK_ID else LISTEN_VERSION
    return _root(components_dir) / component / f"ready-{version}-{ENGINE_VERSION}.json"


def model_dir(component: str, components_dir: Path | None = None) -> Path:
    version, folder = (
        (SPEAK_VERSION, SPEAK_FOLDER) if component == SPEAK_ID
        else (LISTEN_VERSION, LISTEN_FOLDER)
    )
    return _root(components_dir) / component / version / folder


def installed(component: str, components_dir: Path | None = None) -> bool:
    return marker(component, components_dir).is_file() and python(components_dir).is_file()
