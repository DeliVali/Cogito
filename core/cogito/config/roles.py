"""APP ONLY: which model takes each place in the work.

Three are the roles every change goes through (`loop.crew`): the architect plans, the
implementer writes, the verifier audits. The researcher is the subagent the architect sends
to look into something (`delegate`), several at a time where the model allows it. Two make
pictures and video (`provider.media`). A role with no model of its own uses the one served
now (the picker's); the last two have no default, since a model that writes does not draw.
``~/.config/cogito/roles.toml``::

    architect = "openrouter-glm-5.2"
    video = "openrouter-veo-3.1"
    returns = 2
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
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
#: The order the window lists them in, which is the order they work in.
WORKING = (ARCHITECT, RESEARCHER, IMPLEMENTER, VERIFIER)
PLACES = (*WORKING, IMAGE, VIDEO)

#: How many times the Verifier may send the work back in one turn. A choice: past it the
#: same model is usually failing the same way, and the person should see what is left.
RETURNS = 2
MAX_RETURNS = 20


@dataclass(frozen=True, slots=True)
class Roles:
    """Model ids from the catalog; "" is no choice."""

    architect: str = ""
    researcher: str = ""
    implementer: str = ""
    verifier: str = ""
    image: str = ""
    video: str = ""
    returns: int = RETURNS

    def of(self, place: str) -> str:
        return getattr(self, place) if place in PLACES else ""


def roles_file() -> Path:
    return paths.config_dir() / "roles.toml"


def load(path: Path | None = None) -> Roles:
    """The person's choices, or none when there is no file or it cannot be read."""
    try:
        document = read(path if path is not None else roles_file())
    except (ConfigError, OSError):
        return Roles()
    chosen = {
        name: value.strip()
        for name in PLACES
        if isinstance(value := document.get(name), str)
    }
    returns = document.get("returns")
    if isinstance(returns, int) and not isinstance(returns, bool):
        chosen["returns"] = max(0, min(MAX_RETURNS, returns))
    return Roles(**chosen)


def assign(place: str, model_id: str, path: Path | None = None) -> Roles:
    """Give ``place`` a model; "" takes the choice back. Returns what was written."""
    if place not in PLACES:
        raise ConfigError(f"no such place: {place}")
    where = path if path is not None else roles_file()
    held = replace(load(where), **{place: model_id})
    lines = ["# Which model takes each place in COGITO. Written by the app.\n"]
    for field in fields(held):
        value = getattr(held, field.name)
        if field.name == "returns":
            if value != RETURNS:
                lines.append(f"returns = {value}\n")
        elif value:
            lines.append(f"{field.name} = {quote(value)}\n")
    write_atomically(where, "".join(lines))
    return held
