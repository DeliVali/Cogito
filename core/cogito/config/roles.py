"""APP ONLY: which model takes each place in the work.

Three are the roles every change goes through (`loop.crew`): the architect plans, the
implementer writes, the verifier audits. The researcher is the subagent the architect sends
to look into something (`delegate`), several at a time where the model allows it. The rest
make things (`provider.media`): pictures, video, 3D models, music and sound effects,
spoken text. A role with no model of its own uses the one served now (the picker's). A
maker has no such default, since a model that writes does not draw; 3D with none chosen stays with
`blender`'s own generator.
``~/.config/cogito/roles.toml``::

    architect = "openrouter-glm-5.2"
    video = "google/veo-3.1"
    model3d = "tripo:v3.5-20261108"
    returns = 2

A new place is one name here, its texts in the window (`roles-view.js`) and, when it makes
something, a source in `provider.media`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from cogito.config import paths
from cogito.config.tomlfile import quote, read, write_atomically
from cogito.errors import ConfigError

ARCHITECT = "architect"
RESEARCHER = "researcher"
IMPLEMENTER = "implementer"
VERIFIER = "verifier"
IMAGE = "image"
VIDEO = "video"
MODEL3D = "model3d"
AUDIO = "audio"
VOICE = "voice"
#: The order the window lists them in, which is the order they work in.
WORKING = (ARCHITECT, RESEARCHER, IMPLEMENTER, VERIFIER)
MAKING = (IMAGE, VIDEO, MODEL3D, AUDIO, VOICE)
PLACES = (*WORKING, *MAKING)

#: How many times the Verifier may send the work back in one turn. A choice: past it the
#: same model is usually failing the same way, and the person should see what is left.
RETURNS = 2
MAX_RETURNS = 20

#: Where the person's own servers listen unless told otherwise (`provider.media.local`).
MEDIA_URL = "http://127.0.0.1:8368"
MODEL3D_URL = "http://127.0.0.1:8081"
AUDIO_URL = "http://127.0.0.1:8006"
SONGS_URL = "http://127.0.0.1:8001"
VOICE_URL = "http://127.0.0.1:8880"
_URLS = {
    "media_url": MEDIA_URL, "model3d_url": MODEL3D_URL, "audio_url": AUDIO_URL,
    "songs_url": SONGS_URL, "voice_url": VOICE_URL,
}


@dataclass(frozen=True, slots=True)
class Roles:
    """Model ids by place: the catalog's for a working one, `provider.media`'s for a maker."""

    models: Mapping[str, str] = field(default_factory=dict)
    media_url: str = MEDIA_URL
    model3d_url: str = MODEL3D_URL
    audio_url: str = AUDIO_URL
    songs_url: str = SONGS_URL
    voice_url: str = VOICE_URL
    #: Of the voice model's many voices, the person's, and how fast it speaks.
    voice_name: str = ""
    voice_speed: float = 1.0
    #: Whether the model may talk to the person and listen to them (`tools/voice.py`).
    talk: bool = False
    returns: int = RETURNS

    def of(self, place: str) -> str:
        """"" is no choice."""
        return self.models.get(place, "")


def roles_file() -> Path:
    return paths.config_dir() / "roles.toml"


def load(path: Path | None = None) -> Roles:
    """The person's choices, or none when there is no file or it cannot be read."""
    try:
        document = read(path if path is not None else roles_file())
    except (ConfigError, OSError):
        return Roles()
    held = Roles({
        name: value.strip()
        for name in PLACES
        if isinstance(value := document.get(name), str) and value.strip()
    })
    for name in _URLS:
        url = document.get(name)
        if isinstance(url, str) and url.startswith(("http://", "https://")):
            held = replace(held, **{name: url.strip()})
    name, speed = document.get("voice_name"), document.get("voice_speed")
    if isinstance(name, str):
        held = replace(held, voice_name=name.strip())
    if isinstance(speed, int | float) and not isinstance(speed, bool) and 0.1 <= speed <= 5:
        held = replace(held, voice_speed=float(speed))
    held = replace(held, talk=document.get("talk") is True)
    returns = document.get("returns")
    if isinstance(returns, int) and not isinstance(returns, bool):
        held = replace(held, returns=max(0, min(MAX_RETURNS, returns)))
    return held


def assign(place: str, model_id: str, path: Path | None = None) -> Roles:
    """Give ``place`` a model; "" takes the choice back. Returns what was written."""
    if place not in PLACES:
        raise ConfigError(f"no such place: {place}")
    where = path if path is not None else roles_file()
    held = load(where)
    if place == VOICE and model_id != held.of(VOICE):
        held = replace(held, voice_name="", voice_speed=1.0)  # those were the other model's
    return _write(replace(held, models={**held.models, place: model_id}), where)


def choose_voice(name: str, speed: float, path: Path | None = None) -> Roles:
    """The voice, of those its model has, that speaks when none is asked for."""
    where = path if path is not None else roles_file()
    return _write(replace(load(where), voice_name=name, voice_speed=speed), where)


def let_talk(on: bool, path: Path | None = None) -> Roles:
    where = path if path is not None else roles_file()
    return _write(replace(load(where), talk=on), where)


def _write(held: Roles, where: Path) -> Roles:
    lines = ["# Which model takes each place in COGITO. Written by the app.\n"]
    lines += [f"{name} = {quote(held.of(name))}\n" for name in PLACES if held.of(name)]
    lines += [
        f"{name} = {quote(getattr(held, name))}\n"
        for name, usual in _URLS.items() if getattr(held, name) != usual
    ]
    if held.voice_name:
        lines.append(f"voice_name = {quote(held.voice_name)}\n")
    if held.voice_speed != 1.0:
        lines.append(f"voice_speed = {held.voice_speed}\n")
    if held.talk:
        lines.append("talk = true\n")
    if held.returns != RETURNS:
        lines.append(f"returns = {held.returns}\n")
    write_atomically(where, "".join(lines))
    return held
