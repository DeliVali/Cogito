"""Pictures, video, 3D models and sound by a server on this machine, that the person runs and Cogito
only finds. Free, on this machine's card.

- Pictures and video: stable-diffusion.cpp's API, `/v1/images/generations` and
  `/sdcpp/v1/vid_gen` (github.com/leejet/stable-diffusion.cpp examples/server/api.md, MIT,
  read 2026-12-24; port 8368).
- 3D: Hunyuan3D 2.1's `api_server.py`, `/generate` with a picture (github.com/
  Tencent-Hunyuan/Hunyuan3D-2.1 API_DOCUMENTATION.md, read 2026-12-24; port 8081). Its model
  has Tencent's own license, which leaves out some countries and uses: the person's to read.

- Music and effects: Stable Audio 3 behind sa3.cpp's `sa3-server` (github.com/
  pillopaus-project/sa3.cpp docs/SERVER.md, read 2026-12-24; port 8006). Its small models run
  on the CPU and the medium one peaks at 6.5 GB of card. Its weights have Stability AI's
  community license.
- Songs with words: ACE-Step 1.5's API (github.com/ace-step/ACE-Step-1.5 docs/en/API.md, MIT,
  read 2026-12-24; port 8001). With both up, music goes there and effects to the other.

`roles.toml` may give another address: ``media_url``, ``model3d_url``, ``audio_url``,
``songs_url``.
"""

from __future__ import annotations

import base64
import json
import re
import time
from collections.abc import Callable
from typing import Any

from cogito.config import roles
from cogito.config.roles import AUDIO, IMAGE, MODEL3D, VIDEO
from cogito.provider.media.base import (
    EFFECT,
    LOCAL,
    Estimate,
    Made,
    MediaError,
    Order,
    Web,
    decoded,
    mapping,
)

POLL = 1.0


class LocalServer:
    kinds = (IMAGE, VIDEO, MODEL3D, AUDIO)

    def __init__(self, web: Web) -> None:
        self._web = web

    @staticmethod
    def _url(kind: str) -> str:
        held = roles.load()
        return (held.model3d_url if kind == MODEL3D else held.media_url).rstrip("/")

    def owns(self, kind: str, model: str) -> bool:
        return model == LOCAL

    def ready(self, kind: str) -> bool:
        if kind == AUDIO:
            return self._sounds() or self._songs()
        path = {IMAGE: "/v1/models", VIDEO: "/sdcpp/v1/capabilities", MODEL3D: "/health"}[kind]
        answer = self._web.answers(self._url(kind) + path)
        # 8081 is a common port: only its own word counts.
        return answer is not None and (kind != MODEL3D or '"healthy"' in answer.text[:500])

    def _sounds(self) -> bool:
        """`sa3-server` answers: it says which model it has."""
        answer = self._web.answers(roles.load().audio_url.rstrip("/") + "/health")
        return answer is not None and '"t5_encoding"' in answer.text[:1000]

    def _songs(self) -> bool:
        answer = self._web.answers(roles.load().songs_url.rstrip("/") + "/v1/models")
        return answer is not None and "acestep" in answer.text[:4000]

    def label(self, model: str) -> str:
        return "Servidor local"

    def models(self, kind: str) -> list[dict[str, Any]]:
        return [{"id": LOCAL, "label": self.label(LOCAL), "price": "gratis"}]

    def fit(self, order: Order) -> Order:
        if order.kind == MODEL3D and order.image is None:
            raise MediaError(
                "the local 3D server starts from a picture: make one first (kind image, one "
                "object on a plain background), then pass it as `image`"
            )
        if order.kind == AUDIO and order.style == EFFECT and not self._sounds():
            raise MediaError(
                "the local server that is up makes songs, not effects (Stable Audio's makes both)"
            )
        return order

    def estimate(self, order: Order) -> Estimate:
        return Estimate(0.0, "sin costo, en este equipo")

    def make(self, order: Order, stopped: Callable[[], bool]) -> Made:
        if order.kind == AUDIO:
            song = order.style != EFFECT and self._songs()
            return self._song(order, stopped) if song else self._sound(order, stopped)
        url = self._url(order.kind)
        if order.kind == MODEL3D:
            body: dict[str, Any] = {
                "image": base64.b64encode(order.image or b"").decode(), "texture": True,
                "type": "glb",
            }
            answer = self._web.long(stopped, "The local server ends it by itself.",
                lambda: self._web.ask("POST", f"{url}/generate", json=body, timeout=1800.0))
            return Made(answer.content, "model/gltf-binary", 0.0)
        width, height = pixels(order)
        if order.kind == IMAGE:
            body = {
                "prompt": order.prompt, "n": 1, "size": f"{width}x{height}",
                "output_format": "png",
            }
            found = self._web.long(stopped, "The local server ends it by itself.",
                lambda: self._web.json(
                    "POST", f"{url}/v1/images/generations", json=body, timeout=1800.0
                ))
            images = found.get("data") or []
            if not images:
                raise MediaError("no picture came back")
            return Made(decoded(images[0].get("b64_json"), "picture"), "image/png", 0.0)
        body = {
            "prompt": order.prompt, "width": width, "height": height,
            "video_frames": (order.seconds or 3) * 16 + 1, "fps": 16,
        }
        job = self._web.json("POST", f"{url}/sdcpp/v1/vid_gen", json=body)
        job_url, since = f"{url}/sdcpp/v1/jobs/{job.get('id')}", time.monotonic()
        while job.get("status") not in ("completed", "failed", "cancelled"):
            try:
                self._web.wait(POLL, stopped, since, job.get("id"), "")
            except MediaError:
                self._web.ask("POST", f"{job_url}/cancel", json={})  # the card is wanted back
                raise
            job = self._web.json("GET", job_url)
        result = mapping(job.get("result"))
        if job["status"] != "completed" or not result:
            raise MediaError(f"the video was not made: {job.get('error') or job['status']}")
        mime = str(result.get("mime_type") or "video/webm")
        return Made(decoded(result.get("b64_json"), "video"), mime, 0.0)


    def _sound(self, order: Order, stopped: Callable[[], bool]) -> Made:
        url = roles.load().audio_url.rstrip("/")
        body: dict[str, Any] = {
            "prompt": order.prompt,
            "duration": order.seconds or (5 if order.style == EFFECT else 30),
        }
        if order.style == EFFECT:
            body["duration_padding_sec"] = 0  # it ends instead of going on
        job = self._web.json("POST", f"{url}/generate", json=body).get("session_id")
        since = time.monotonic()
        while True:
            self._web.wait(POLL, stopped, since, job, "The local server ends it by itself.")
            said = self._web.json("GET", f"{url}/poll_status/{job}")
            if said.get("status") == "completed":
                return Made(decoded(said.get("audio_data"), "sound"), "audio/wav", 0.0)
            if said.get("status") == "failed" or said.get("success") is False:
                raise MediaError(f"the sound was not made: {said.get('error') or 'no reason'}")

    def _song(self, order: Order, stopped: Callable[[], bool]) -> Made:
        url = roles.load().songs_url.rstrip("/")
        body: dict[str, Any] = {
            "prompt": order.prompt, "lyrics": order.lyrics or "[Instrumental]",
            "audio_duration": max(10, order.seconds or 30), "batch_size": 1, "audio_format": "mp3",
        }
        started = mapping(self._web.json("POST", f"{url}/release_task", json=body).get("data"))
        job, since = started.get("task_id"), time.monotonic()
        while True:
            self._web.wait(POLL, stopped, since, job, "The local server ends it by itself.")
            said = self._web.json("POST", f"{url}/query_result", json={"task_id_list": [job]})
            row = mapping(next(iter(said.get("data") or []), None))
            if row.get("status") == 2:
                raise MediaError("the song was not made; the server's own log says why")
            if row.get("status") == 1:
                break
        try:
            made = json.loads(row.get("result") or "[]")
            file = str(made[0]["file"])
        except (ValueError, LookupError, TypeError) as exc:
            raise MediaError("the song is done and its file could not be found") from exc
        if not file.startswith("/v1/audio?"):
            raise MediaError("the server gave an address that is not its own")
        return Made(self._web.ask("GET", url + file, timeout=120.0).content, "audio/mpeg", 0.0)


def pixels(order: Order) -> tuple[int, int]:
    """A size for a server that takes pixels: about a megapixel for a picture and 480p for a
    video, in the shape asked, on multiples of 32."""
    area = 1024 * 1024 if order.kind == IMAGE else 832 * 480
    found = re.fullmatch(r"(\d{1,2}):(\d{1,2})", order.aspect_ratio)
    wide, tall = (int(found[1]), int(found[2])) if found else (0, 0)
    if not wide or not tall:
        wide, tall = (1, 1) if order.kind == IMAGE else (16, 9)
    height = (area * tall / wide) ** 0.5
    return max(64, round(height * wide / tall / 32) * 32), max(64, round(height / 32) * 32)
