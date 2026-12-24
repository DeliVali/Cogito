"""`generate`: a picture, a video, a 3D model, a sound or spoken text, made by the model in
that place (`config.roles`, `provider.media`) and saved in the project.

Shown to the model only while a place has one. It charges the person's account without
asking while the key that pays has a ceiling of its own (`provider.allowance`): the price and
what is left are shown (`shown`), and a call that does not fit is not sent. A key with no
ceiling could spend the whole balance, so the first call that uses it is asked about, once in
the session and in automatic mode too (`cli._generate_asked`). One on the person's own
computer costs nothing and is never asked about.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from cogito.config import roles
from cogito.config.roles import AUDIO, IMAGE, MAKING, MODEL3D, VIDEO, VOICE
from cogito.provider.base import PayloadShape, Provenance, Reproducibility, Retention, ToolSpec
from cogito.provider.media import LOCAL, Media, MediaError, Order
from cogito.provider.media.base import EFFECT, MUSIC
from cogito.tools.base import ToolContext, ToolResult, parameters

NAME = "generate"
_WORDS = {
    "picture": IMAGE, "photo": IMAGE, "clip": VIDEO, "3d": MODEL3D, "mesh": MODEL3D,
    "model": MODEL3D, "sound": AUDIO, "music": AUDIO, "song": AUDIO, "sfx": AUDIO,
    "speech": VOICE, "tts": VOICE, "narration": VOICE,
}
_WHAT = {IMAGE: "pictures", VIDEO: "video", MODEL3D: "3D models", AUDIO: "sound", VOICE: "speech"}
_CARD = {IMAGE: "Imagen", VIDEO: "Video", MODEL3D: "Modelo 3D", AUDIO: "Audio", VOICE: "Voz"}
#: A picture to start from: what the 3D services read.
_PICTURES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
_MAX_PICTURE = 20 * 1024 * 1024
_DESCRIPTION = (
    "Make a picture, a video, a 3D model (GLB), music and sound effects, or speech with "
    "the person's chosen model, and save it in the project. It "
    "may charge their account, up to the ceiling of their key, so make one, "
    "never several to choose from unless they asked. Write `prompt` in full: subject, setting, "
    "light, framing, style, and any text it must show in quotes."
)


def kind_of(arguments: Mapping[str, Any]) -> str:
    said = str(arguments.get("kind") or IMAGE).strip().lower()
    return _WORDS.get(said, said)


def _lines(said: Any) -> tuple[tuple[str, str], ...]:
    """A dialogue's lines, however the model wrote them."""
    if not isinstance(said, list):
        return ()
    rows = [row for row in said if isinstance(row, Mapping) and str(row.get("text") or "").strip()]
    return tuple((str(row.get("voice") or "").strip(), str(row["text"]).strip()) for row in rows)


def order_of(arguments: Mapping[str, Any], chosen: Callable[[], roles.Roles]) -> Order | str:
    """The call as an order for the model in place, or why it is not one."""
    kind = kind_of(arguments)
    if kind not in MAKING:
        return f"`kind` is one of {', '.join(MAKING)}"
    prompt = str(arguments.get("prompt") or "").strip()
    lines = _lines(arguments.get("lines")) if kind == VOICE else ()
    if not prompt and not lines and not (kind == MODEL3D and arguments.get("image")):
        return "`prompt` says what to make"
    model = chosen().of(kind)
    if not model:
        also = (
            ". Without one, `blender`'s generate makes a mesh from a picture on this machine"
            if kind == MODEL3D else ""
        )
        return (
            f"no model makes {_WHAT[kind]} yet. The person picks one with /roles; tell them so"
            + also
        )
    try:
        seconds = max(0, min(600, int(float(arguments.get("seconds") or 0))))
    except (TypeError, ValueError):
        seconds = 0
    try:
        speed = float(arguments.get("speed") or 0)
    except (TypeError, ValueError):
        speed = 0.0
    audio = arguments.get("audio")
    return Order(
        kind, model, prompt[:20000], str(arguments.get("aspect_ratio") or "").strip(),
        str(arguments.get("resolution") or "").strip(), seconds,
        audio if isinstance(audio, bool) else None,
        style=(EFFECT if arguments.get("style") == EFFECT else MUSIC) if kind == AUDIO else "",
        lyrics=str(arguments.get("lyrics") or "").strip()[:4000] if kind == AUDIO else "",
        voice=str(arguments.get("voice") or "").strip(), speed=speed, lines=lines,
        instructions=str(arguments.get("instructions") or "").strip()[:1000],
    )


def _slug(prompt: str) -> str:
    plain = unicodedata.normalize("NFKD", prompt).encode("ascii", "ignore").decode().lower()
    return "-".join(re.findall(r"[a-z0-9]+", plain)[:6]) or "generated"


class GenerateTool:
    def __init__(
        self,
        media: Media,
        *,
        chosen: Callable[[], roles.Roles] = roles.load,
        free_gpu: Callable[[float], str | None] | None = None,
        spent: Callable[[str, float], None] = lambda model, cost: None,
        shown: Callable[[dict[str, Any]], None] = lambda event: None,
    ) -> None:
        self._media = media
        self._chosen = chosen
        self._free_gpu = free_gpu
        self._spent = spent
        self._shown = shown
        #: The services with no ceiling the person already said yes to, in this session.
        self._agreed: set[str] = set()
        self.spec = ToolSpec(
            name=NAME,
            description=_DESCRIPTION,
            parameters=parameters(
                {
                    "kind": {"type": "string", "enum": list(MAKING)},
                    "prompt": {"type": "string", "description": (
                        "What to make, in full; voice: the words to say."
                    )},
                    "path": {
                        "type": "string",
                        "description": (
                            "Where to save it, in the project; media/<name> when left out. "
                            "The extension follows what the model makes."
                        ),
                    },
                    "aspect_ratio": {"type": "string", "description": "Such as 1:1, 16:9, 9:16."},
                    "resolution": {"type": "string", "description": "Such as 1K, 2K, 720p, 1080p."},
                    "image": {
                        "type": "string",
                        "description": (
                            "model3d: a picture in the project to build from, one object on a "
                            "plain background. Truer to a design than words alone."
                        ),
                    },
                    "seconds": {"type": "integer", "description": "video and audio: how long."},
                    "style": {
                        "type": "string", "enum": [MUSIC, EFFECT],
                        "description": "audio: music (songs too) or a sound effect.",
                    },
                    "lyrics": {"type": "string", "description": "audio: a song's words."},
                    "voice": {
                        "type": "string",
                        "description": "voice: one of the model's; the person's when left out.",
                    },
                    "lines": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "voice": {"type": "string"}, "text": {"type": "string"},
                            },
                        },
                        "description": "voice: a dialogue, one voice per line, not `prompt`.",
                    },
                    "speed": {"type": "number", "description": "voice: 1 is normal."},
                    "instructions": {"type": "string", "description": "voice: how to say it."},
                    "audio": {"type": "boolean", "description": "video: with sound."},
                },
                ("kind",),
            ),
            aliases={
                "prompt": ("description", "text"), "path": ("output", "filename", "file"),
                "aspect_ratio": ("ratio", "aspect"), "resolution": ("size", "quality"),
                "seconds": ("duration", "length"),
            },
            operates=True,
            summary="make a picture, a video, a 3D model, sound or speech",
            provenance=Provenance(
                reproducibility=Reproducibility.MUTABLE,
                retention=Retention.ACKNOWLEDGEMENT,
                shape=PayloadShape.COMPACT,
            ),
            verbatim=("prompt",),
        )

    def available(self) -> bool:
        held = self._chosen()
        return any(held.of(place) for place in MAKING)

    # -- the card ---------------------------------------------------------------------------------

    def asks(self, arguments: Mapping[str, Any]) -> bool:
        """Only what nothing would stop: a paid model whose key has no ceiling, once."""
        order = order_of(arguments, self._chosen)
        if isinstance(order, str) or self._media.free(order.kind, order.model):
            return False
        held = self._media.allowance(order.kind, order.model)
        if held is None:
            return self._payer(order) not in self._agreed
        return not held.capped and held.service not in self._agreed

    @staticmethod
    def _payer(order: Order) -> str:
        return f"{order.kind}:{order.model}"

    def _tell(self, order: Order, stage: str, **more: Any) -> None:
        """What the window draws: the place, the model, the price and what is left."""
        held = self._media.allowance(order.kind, order.model)
        self._shown({
            "type": "generation", "stage": stage, "place": order.kind,
            "model": self._media.label(order.kind, order.model),
            "allowance": held.as_dict() if held is not None else None, **more,
        })

    def describe(self, arguments: Mapping[str, Any]) -> str:
        """The card's text: what will be made, by whom, and what it costs."""
        order = order_of(arguments, self._chosen)
        if isinstance(order, str):
            return order
        try:
            order = self._media.fit(order)
            cost = self._media.estimate(order).text()
        except MediaError as exc:
            cost = f"no se pudo leer el precio ({exc})"
        facts = [
            _CARD[order.kind], self._media.label(order.kind, order.model),
            {EFFECT: "efecto", MUSIC: "música"}.get(order.style, ""),
            f"{order.seconds} s" if order.seconds else "", order.resolution, order.aspect_ratio,
            " y ".join(dict.fromkeys(voice for voice, _ in order.lines if voice)),
        ]
        spoken = "\n".join(f"{voice}: {text}" if voice else text for voice, text in order.lines)
        said = spoken or order.prompt or f"A partir de {arguments.get('image')}"
        held = self._media.allowance(order.kind, order.model)
        ceiling = ""
        if held is not None:
            ceiling = f"\n{held.text()}"
            if not held.capped:
                ceiling += " Si aceptas, no se vuelve a preguntar en esta sesión."
        return f"{' · '.join(fact for fact in facts if fact)}\nCosto: {cost}{ceiling}\n{said}"

    # -- the call ---------------------------------------------------------------------------------

    @staticmethod
    def _start(arguments: Mapping[str, Any], root: Path) -> tuple[bytes, str] | str | None:
        """The picture to build from: its bytes and type, why it cannot be used, or None."""
        asked = str(arguments.get("image") or "").strip()
        if not asked:
            return None
        found = (root / asked).resolve()
        if not found.is_relative_to(root.resolve()):
            return "`image` is outside the project; copy it in first"
        mime = _PICTURES.get(found.suffix.lower())
        if mime is None:
            return "`image` is a PNG or a JPEG"
        try:
            if found.stat().st_size > _MAX_PICTURE:
                return "`image` is over 20 MB"
            return found.read_bytes(), mime
        except OSError as exc:
            return f"`image` could not be read: {exc.strerror or exc}"

    def _target(self, arguments: Mapping[str, Any], order: Order, root: Path) -> Path | None:
        asked = str(arguments.get("path") or "").strip()
        image = Path(str(arguments.get("image") or ""))
        name = order.prompt or (order.lines[0][1] if order.lines else "") or image.stem
        target_name = Path("media") / _slug(name)
        base = Path(asked) if asked else target_name
        target = (root / base).resolve()
        return target if target.is_relative_to(root.resolve()) else None

    def run(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        order = order_of(arguments, self._chosen)
        if isinstance(order, str):
            return ToolResult.error(f"generate: {order}.", "bad_arguments")
        root = Path(context.project_root)
        target = self._target(arguments, order, root)
        if target is None:
            return ToolResult.error("generate: `path` is outside the project.", "outside_project")
        if order.kind == MODEL3D:
            started = self._start(arguments, root)
            if isinstance(started, str):
                return ToolResult.error(f"generate: {started}.", "bad_arguments")
            if started is not None:
                order = order.noting(image=started[0], image_mime=started[1])
        try:
            order = self._media.fit(order)
            freed = (
                self._free_gpu(60.0)
                if order.model == LOCAL and self._free_gpu is not None else None
            )
            held = self._media.allowance(order.kind, order.model)
            # Here only after a yes, where one was asked for.
            if held is None or not held.capped:
                self._agreed.add(held.service if held is not None else self._payer(order))
            self._tell(order, "start", call_id=context.call_id,
                       price=self._media.estimate(order).text())
            made = self._media.make(order, lambda: context.cancel.cancelled)
        except MediaError as exc:
            kind = "cancelled" if context.cancel.cancelled else "generation_failed"
            return ToolResult.error(f"generate: {exc}. Nothing was saved.", kind)
        if made.cost:
            self._spent(order.model, made.cost)
        # Its real extension, and never over a file that is there.
        stem = target.with_suffix("") if target.suffix else target
        final, n = stem.with_suffix(f".{made.extension}"), 1
        while final.exists():
            n += 1
            final = stem.with_name(f"{stem.name}-{n}").with_suffix(f".{made.extension}")
        try:
            final.parent.mkdir(parents=True, exist_ok=True)
            final.write_bytes(made.data)
        except OSError as exc:
            return ToolResult.error(f"generate: it was made and could not be saved: {exc}", "io")
        shown, by = final.relative_to(root.resolve()).as_posix(), order.model
        size = max(1, len(made.data) // 1024)
        said = [f"Saved {shown} ({size} KB, {made.mime}), made by {by}."]
        if made.cost is not None:
            said.append(f"It cost US${made.cost:.4f}." if made.cost else "It cost nothing.")
        elif made.credits:
            said.append(f"It cost {made.credits}.")
        left = self._media.allowance(order.kind, order.model)
        if left is not None and left.capped:
            said.append(left.text())
        self._tell(
            order, "end", call_id=context.call_id, path=shown,
            price=made.credits if made.cost is None else f"US${made.cost:.2f}" if made.cost >= 0.005
            else f"US${made.cost:.4f}" if made.cost else "gratis",
        )
        said += [f"Note: {note}." for note in order.notes]
        if order.voice:
            said.append(f"Voice: {order.voice}.")
        if order.kind == MODEL3D:
            said.append("`blender` import brings it into a scene, to measure, fix or render it.")
        if freed:
            said.append(freed)
        return ToolResult(
            content="\n".join(said),
            files_touched=(str(final),),
            metadata={"saved": shown, "cost_usd": made.cost or 0.0, "source_changed": False},
        )
