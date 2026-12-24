"""The voice on this computer (`config/voice.py`): the place Voz's own model, with no key,
no price and nothing sent anywhere, and the ear `voice_listen` uses.

The engine is a process of its own (`voice_worker.py`, run by the component's venv): it
works on the processor at a lower priority than the app, so the graphics card stays the chat
model's, and it is closed after `IDLE` seconds without work, which gives its memory back.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import os
import re
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cogito import procs
from cogito.config import voice
from cogito.config.roles import VOICE
from cogito.provider.media.base import Estimate, Made, MediaError, Order
from cogito.provider.media.speech import Traits, _Speech, joined, pieces

#: Seconds without work before the engine closes. A choice: reopening costs 1 to 2 s.
IDLE = 120.0
#: The longest one request may take: Supertonic says `_PIECE` characters in about 10 s here.
_LIMIT = 180.0
#: Text sent at once. Shorter is said sooner and can be stopped between two.
_PIECE = 300
_LANGUAGES = (
    "es", "en", "pt", "fr", "it", "de", "ar", "bg", "cs", "da", "el", "et", "fi", "hi", "hr",
    "hu", "id", "ja", "ko", "lt", "lv", "nl", "pl", "ro", "ru", "sk", "sl", "sv", "tr", "uk",
    "vi",
)
#: Words that settle which language a text is in, of those a person here is likely to write.
_COMMON = {
    "es": "el la los las de que y en un una es por con para no se su al del lo como más",
    "en": "the of and to in is that it for on with as you this be are was not or from",
    "pt": "o os as um uma do da não que em para com você é no na mais seu sua ao",
    "fr": "le les des et est une dans pour que qui sur pas vous je il au du avec ce",
    "it": "il gli che di è un una per non con sono del della al nel si questo ma",
    "de": "der die das und ist ein eine nicht mit zu auf für den von ich sie es im",
}


def language_of(text: str) -> str:
    """Spanish unless the text plainly reads as another: a sentence too short to tell is the
    person's own language."""
    if re.search(r"[ñ¿¡]", text.lower()):
        return "es"
    said = re.findall(r"[^\W\d_]+", text.lower())
    count = {
        tag: sum(word in known for word in said)
        for tag, known in ((tag, frozenset(words.split())) for tag, words in _COMMON.items())
    }
    best = max(count, key=lambda tag: (count[tag], tag == "es"))
    return best if count[best] > count["es"] + 1 else "es"


class Engine:
    """The worker process: started by the first request, one request at a time."""

    def __init__(self, idle: float = IDLE) -> None:
        self._idle = idle
        self._lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._timer: threading.Timer | None = None
        atexit.register(self.close)

    def _start(self) -> subprocess.Popen[str]:
        if self._process is not None and self._process.poll() is None:
            return self._process
        worker = Path(__file__).with_name("voice_worker.py")
        threads = str(max(1, min(4, (os.cpu_count() or 2) // 2)))
        try:
            self._process = subprocess.Popen(
                [str(voice.python()), "-I", str(worker), str(voice.model_dir(voice.SPEAK_ID)),
                 str(voice.model_dir(voice.LISTEN_ID)), threads],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8",
                creationflags=procs.NEW_GROUP | procs.BELOW_NORMAL,
            )
        except OSError as exc:
            raise MediaError(f"the voice engine did not start: {exc}") from exc
        if hasattr(os, "setpriority"):
            with contextlib.suppress(OSError):
                os.setpriority(os.PRIO_PROCESS, self._process.pid, 10)
        return self._process

    def ask(self, **asked: Any) -> dict[str, Any]:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            process = self._start()
            # A worker that never answers is ended, which ends the read below.
            limit = threading.Timer(_LIMIT, process.kill)
            limit.daemon = True
            limit.start()
            try:
                assert process.stdin is not None and process.stdout is not None
                process.stdin.write(json.dumps(asked) + "\n")
                process.stdin.flush()
                line = process.stdout.readline()
            except OSError:
                line = ""
            finally:
                limit.cancel()
            if not line:
                self._end()
                raise MediaError("the voice engine stopped before it answered")
            self._timer = threading.Timer(self._idle, self.close)
            self._timer.daemon = True
            self._timer.start()
        answer = json.loads(line)
        if not answer.get("ok"):
            raise MediaError(str(answer.get("error") or "the voice engine failed"))
        return answer

    def _end(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            process.kill()
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                process.communicate(timeout=5)

    def close(self) -> None:
        with self._lock:
            self._end()


class OnDevice(_Speech):
    """The place Voz's model on this computer, and `hear`."""

    def __init__(self, web: Any, engine: Engine | None = None) -> None:
        super().__init__(web)
        self._engine = engine if engine is not None else Engine()

    def owns(self, kind: str, model: str) -> bool:
        return kind == VOICE and model == voice.MODEL

    def ready(self, kind: str) -> bool:
        return True

    def missing(self, model: str) -> str | None:
        return None if voice.installed(voice.SPEAK_ID) else voice.SPEAK_ID

    def label(self, model: str) -> str:
        return voice.LABEL

    def models(self, kind: str) -> list[dict[str, Any]]:
        return [{
            "id": voice.MODEL, "label": voice.LABEL, "price": f"{len(voice.VOICES)} voces, gratis",
        }]

    def traits(self, model: str) -> Traits:
        return Traits(voice.VOICES, True, (0.7, 1.6), languages=_LANGUAGES, longest=_PIECE)

    def estimate(self, order: Order) -> Estimate:
        return Estimate(0.0, "sin costo, en este equipo")

    def make(self, order: Order, stopped: Callable[[], bool]) -> Made:
        if self.missing(order.model):
            raise MediaError("the voice is not downloaded yet; the person installs it in /roles")
        parts: list[tuple[bytes, str]] = []
        with tempfile.TemporaryDirectory(prefix="cogito-voice-") as folder:
            out = Path(folder, "said.wav")
            for name, text in order.lines:
                for piece in pieces(text, _PIECE):
                    if stopped():
                        raise MediaError("stopped")
                    self._engine.ask(
                        op="say", text=piece, speaker=voice.VOICES.index(name),
                        speed=order.speed or 1.0, lang=language_of(text), out=str(out),
                    )
                    parts.append((out.read_bytes(), "audio/wav"))
        if not parts:
            raise MediaError("there is nothing to say")
        data, mime = joined(parts, "wav")
        return Made(data, mime, 0.0)

    def hear(self, wav: bytes) -> str:
        """What is said in a recording of one channel and 16 bits."""
        if not voice.installed(voice.LISTEN_ID):
            raise MediaError("listening is not downloaded yet; the person installs it in /roles")
        with tempfile.TemporaryDirectory(prefix="cogito-voice-") as folder:
            path = Path(folder, "heard.wav")
            path.write_bytes(wav)
            return str(self._engine.ask(op="hear", wav=str(path))["text"])

    def close(self) -> None:
        self._engine.close()
