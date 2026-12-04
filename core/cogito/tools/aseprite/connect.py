"""`aseprite_connect`: put Cogito's extension into the person's Aseprite.

A tool of its own, and not an action of `aseprite`, because the guard asks about a tool:
this one writes a script into another program's configuration, to run every time that
program starts, so the person is asked on every call, automatic mode included. It is
registered only while the extension is missing or older than this Cogito's, so in a
conversation that already has it the definition costs nothing.

What Aseprite itself asks the person the first time the script opens its socket is
theirs to answer (`script_access`); the result says what they will see.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from cogito.provider.base import PayloadShape, Provenance, Reproducibility, Retention, ToolSpec
from cogito.tools.base import ToolContext, ToolResult, parameters

from . import live, palettes

NAME = "aseprite_connect"


def wanted(user: Path | None) -> bool:
    """Whether the extension is missing from the person's Aseprite, or older than ours."""
    if user is None:
        return False
    installed = live.state(user)
    return installed is None or installed.version < live.VERSION


class AsepriteConnectTool:
    def __init__(
        self,
        *,
        user: Callable[[], Path | None] = palettes.user_folder,
        listen: Callable[[live.Installed], Any] = live.shared,
    ) -> None:
        self._user = user
        #: Starts the core's end of the socket once the extension is there, so the window
        #: finds it as soon as the person restarts Aseprite.
        self._listen = listen
        self.spec = ToolSpec(
            name=NAME,
            provenance=Provenance(
                reproducibility=Reproducibility.MUTABLE,
                retention=Retention.EVIDENCE,
                shape=PayloadShape.COMPACT,
            ),
            description=(
                "Install Cogito's extension in the person's Aseprite, so a sprite open in "
                "their window is changed there as you write it (and one Ctrl+Z of theirs "
                "undoes it) instead of only on disk. The person is asked first. Call it "
                "when they want to watch the drawing happen in Aseprite."
            ),
            parameters=parameters({}),
            budget_tokens=300,
            mutates=True,
            summary="show changes in the person's open Aseprite window",
        )

    def run(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        user = self._user()
        if user is None:
            return ToolResult.error(
                "Aseprite's configuration folder was not found, so the extension was not "
                "installed. Sprites are still changed on disk.",
                "no_config",
            )
        try:
            installed = live.install(user)
        except OSError as exc:
            return ToolResult.error(
                f"The extension could not be written to {live.extension_folder(user)}: {exc}. "
                "Sprites are still changed on disk.",
                "unwritable",
            )
        if self._listen(installed) is None:
            ports = ", ".join(str(port) for port in installed.ports)
            heard = (
                f" But this Cogito could not listen on port {ports}, where the extension "
                "dials: another program, or another Cogito, has it. Until it is free the "
                "window does not connect, and sprites are changed on disk."
            )
        else:
            heard = " From then on, a sprite that is open in their window is changed there."
        exposed = (
            f" Its {', '.join(installed.exposed)} could not be made private to the person, "
            "so another user of this computer may read the token Cogito wrote there: tell "
            "them."
            if installed.exposed else ""
        )
        return ToolResult(
            content=(
                f"Cogito's extension is in the person's Aseprite ({installed.folder}). "
                "Aseprite loads it when it starts: tell the person to restart Aseprite if "
                "it is open. The first time, Aseprite asks them whether the script may open "
                "a connection: they choose «Allow to Open Connections», with «Don't show "
                "this specific alert again for this script» ticked so it is not asked "
                f"again.{heard} They can remove the extension in Edit > Preferences > "
                "Extensions." + exposed
            ),
            metadata={"folder": str(installed.folder)},
        )
