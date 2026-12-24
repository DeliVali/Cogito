"""APP ONLY: the composer's thinking level as the effort a service's model takes.

A model's levels come from its service's own list when it gives them (OpenRouter, xAI and
DeepSeek do) or from the table in `provider.connect`, and are kept in the entry's ``args``:
``efforts``, lowest first, and ``effort``, the one it uses when none is sent. A model with
neither is asked the usual ones, and what it refuses is remembered (`provider.responses_api`).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable

from cogito.config.models import ModelEntry

LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
#: For a model whose levels are not known, best first.
_USUAL = {
    "off": ("none", "minimal", "low"), "long": ("high",), "free": ("max", "xhigh", "high"),
}


def ordered(efforts: Iterable[object]) -> list[str]:
    said = {str(effort).lower() for effort in efforts}
    return [level for level in LEVELS if level in said]


def effort(entry: ModelEntry, level: str | None, refused: Collection[str] = ()) -> str | None:
    """What to send for ``level``, or None to send nothing: «Normal» is the model's own
    default. «No» is its lowest, «Más» one above its default and «Sin límite» its highest."""
    if level not in _USUAL:
        return None
    known = ordered(str(entry.args.get("efforts") or "").split())
    if known:
        own = str(entry.args.get("effort") or "")
        at = known.index(own) if own in known else len(known) - 2
        wanted = {
            "off": known, "long": known[max(0, at + 1):] or known[-1:], "free": known[::-1]
        }[level]
    else:
        wanted = _USUAL[level]
    return next((one for one in wanted if one not in refused), None)
