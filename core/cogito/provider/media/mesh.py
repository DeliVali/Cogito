"""3D models by Tripo and Meshy, from words or one picture, each with its own key.

- Tripo (developers.tripo3d.ai/en/docs, read 2026-12-24): `/v3/generation/text-to-model` and
  `/image-to-model`, a job to ask about, and a GLB at a signed address. 1 credit is US$0.01
  and a job that fails is not charged. H3.5 with standard texture is 40 credits.
- Meshy (docs.meshy.ai/en/api/v2, read 2026-12-24): `/openapi/v2/text-to-3d` and
  `/image-to-3d`. Its keys need a paid plan and it charges in that plan's credits, which have
  no single price in money, so the card says credits.
"""

from __future__ import annotations

import base64
import time
from collections.abc import Callable, Mapping
from typing import Any

from cogito.config import secrets
from cogito.config.roles import MODEL3D
from cogito.provider.media.base import Estimate, Made, MediaError, Order, Web, mapping, number

_GLB = "model/gltf-binary"
_IMAGES = ("image/png", "image/jpeg")


class _Mesh:
    """What the two share. Subclasses give ``service``, ``name``, ``MODELS`` (id: label and
    credits), and how a job starts and is read."""

    kinds = (MODEL3D,)
    service = ""
    name = ""
    MODELS: Mapping[str, tuple[str, int]] = {}
    #: Between two looks.
    POLL = 3.0
    #: A credit in US dollars, when it has one price.
    CREDIT: float | None = None

    def __init__(self, web: Web) -> None:
        self._web = web

    def _key(self) -> str | None:
        return secrets.get("services", self.service)

    def owns(self, kind: str, model: str) -> bool:
        return model.startswith(f"{self.service}:")

    def ready(self, kind: str) -> bool:
        return self._key() is not None

    def label(self, model: str) -> str:
        known = self.MODELS.get(model.partition(":")[2])
        return known[0] if known else model

    def _price(self, credits: int) -> str:
        if self.CREDIT is None:
            return f"{credits} créditos de {self.name}"
        return f"US${credits * self.CREDIT:.2f}"

    def models(self, kind: str) -> list[dict[str, Any]]:
        return [
            {"id": f"{self.service}:{model}", "label": label, "price": self._price(credits)}
            for model, (label, credits) in self.MODELS.items()
        ]

    def fit(self, order: Order) -> Order:
        if order.model.partition(":")[2] not in self.MODELS:
            raise MediaError(f"{self.name} no longer offers {order.model}")
        if order.image is not None and order.image_mime not in _IMAGES:
            raise MediaError(f"{self.name} takes a PNG or a JPEG picture")
        if order.image is None and len(order.prompt) > 600:
            return order.noting(
                f"{self.name} takes short descriptions; only the first 600 characters were sent",
                prompt=order.prompt[:600],
            )
        return order

    def estimate(self, order: Order) -> Estimate:
        credits = self.MODELS[order.model.partition(":")[2]][1]
        if self.CREDIT is None:
            return Estimate(None, f"{credits} créditos del plan de {self.name}", credits)
        return Estimate(credits * self.CREDIT, "por modelo", credits)

    def make(self, order: Order, stopped: Callable[[], bool]) -> Made:
        key = self._key()
        if key is None:
            raise MediaError(
                f"{self.name} is not connected; the person connects it with /connect"
            )
        job = self._start(order, key)
        since = time.monotonic()
        while True:
            try:
                self._web.wait(
                    self.POLL, stopped, since, job, f"{self.name} goes on with it and charges it."
                )
            except MediaError:
                if stopped() and self._cancel(job, key):
                    raise MediaError(
                        f"stopped before {self.name} began it, so it is not charged"
                    ) from None
                raise
            state, link, credits, why = self._web.again(
                stopped, lambda: self._look(job, key)
            )
            if state == "done":
                break
            if state == "failed":
                raise MediaError(f"{self.name} did not make it: {why or 'no reason'}. "
                                 "A failed one is not charged")
        data = self._web.download(link, stopped).content
        if data[:4] != b"glTF":
            raise MediaError(f"what {self.name} gave is not a GLB file")
        cost = None if credits is None or self.CREDIT is None else credits * self.CREDIT
        said = f"{credits:g} {self.name} credits" if credits and cost is None else ""
        return Made(data, _GLB, cost, said)

    def _cancel(self, job: str, key: str) -> bool:
        """Whether a job was taken back before it cost anything. Tripo has no way to."""
        return False

    def _start(self, order: Order, key: str) -> str:
        raise NotImplementedError

    def _look(self, job: str, key: str) -> tuple[str, Any, float | None, str]:
        """``(done | failed | working, address, credits, why)``."""
        raise NotImplementedError


class Tripo(_Mesh):
    service, name, CREDIT = "tripo", "Tripo", 0.01
    API = "https://openapi.tripo3d.ai/v3"
    MODELS = {"v3.5-20261108": ("Tripo H3.5", 40)}

    def _data(self, method: str, path: str, key: str, **request: Any) -> Mapping[str, Any]:
        answer = self._web.json(method, self.API + path, key=key, **request)
        if answer.get("code"):
            raise MediaError(f"Tripo: {answer.get('message') or answer['code']}")
        return mapping(answer.get("data"))

    def _start(self, order: Order, key: str) -> str:
        body: dict[str, Any] = {"model": order.model.partition(":")[2]}
        if order.image is None:
            path, body["prompt"] = "/generation/text-to-model", order.prompt
        else:
            name = "picture.png" if order.image_mime == "image/png" else "picture.jpg"
            token = self._data(
                "POST", "/files", key, timeout=120.0,
                files={"file": (name, order.image, order.image_mime)},
            ).get("file_token")
            path, body["input"] = "/generation/image-to-model", token
        return str(self._data("POST", path, key, json=body).get("task_id") or "")

    def _look(self, job: str, key: str) -> tuple[str, Any, float | None, str]:
        data = self._data("GET", f"/tasks/{job}", key)
        status = data.get("status")
        link = mapping(data.get("output")).get("model_url")
        credits = number(data.get("credits_consumed"))
        if status == "success":
            return "done", link, credits, ""
        if status in ("failed", "cancelled", "banned", "expired"):
            return "failed", None, credits, str(data.get("error_message") or status)
        return "working", None, credits, ""


class Meshy(_Mesh):
    service, name, POLL = "meshy", "Meshy", 5.0
    API = "https://api.meshy.ai/openapi/v2"
    MODELS = {"meshy-7.5": ("Meshy 7.5", 30), "meshy-6-lite": ("Meshy 6 Lite", 15)}

    def _start(self, order: Order, key: str) -> str:
        model = order.model.partition(":")[2]
        body: dict[str, Any] = {
            "ai_model": model, "should_texture": True, "target_formats": ["glb"],
            "texture_model": "meshy-7",
        }
        if order.image is None:
            path, body["prompt"] = "/text-to-3d", order.prompt
        else:
            data = base64.b64encode(order.image).decode()
            path, body["image_url"] = "/image-to-3d", f"data:{order.image_mime};base64,{data}"
        return str(self._web.json(
            "POST", self.API + path, key=key, json=body, timeout=120.0
        ).get("id") or "")

    def _cancel(self, job: str, key: str) -> bool:
        """Only one still waiting its turn, which gives its credits back (docs.meshy.ai/en/
        api/v2/tasks): a 409 says it had begun."""
        try:
            self._web.ask("DELETE", f"{self.API}/tasks/{job}", key=key)
        except MediaError:
            return False
        return True

    def _look(self, job: str, key: str) -> tuple[str, Any, float | None, str]:
        task = self._web.json("GET", f"{self.API}/tasks/{job}", key=key)
        status = task.get("status")
        credits = number(task.get("consumed_credits"))
        if status == "SUCCEEDED":
            links = mapping(mapping(task.get("output")).get("model_urls"))
            return "done", links.get("glb"), credits, ""
        if status in ("FAILED", "CANCELED"):
            why = mapping(task.get("task_error")).get("message") or status
            return "failed", None, credits, str(why)
        return "working", None, credits, ""
