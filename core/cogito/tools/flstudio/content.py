"""FL Studio's own sounds, found in the install: samples and presets.

A channel plays one of three things this tool can give it:

- a sample: a drum by its common name (`kick`, `snare`, `hat` ...), any file of FL
  Studio's packs by words of its name, or a file of the person's;
- a native synth by name (`3x Osc`, `Sytrus`, `FL Keys`), at its `Default` preset;
- a preset by name (`Sytrus/Bass 1`, or words of it): a plugin preset, or a channel
  preset saved from the rack. Both are `.fst` files in FL Studio's own format.

Where they are (FL Studio 2026.2's install, 2026-12-01): samples under
`Data/Patches/Packs` (5,190 files), plugin presets under
`Data/Patches/Plugin presets/Generators/PLUGIN` (38 synths), channel presets under
`Data/Patches/Channel presets`, and the person's own under
`Documents/Image-Line/FL Studio/Presets`. FL Studio stores a path to its own files as
`%FLStudioFactoryData%\\Data\\...`, as its templates do.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from cogito.tools import programs
from cogito.tools.project_writes import unlookable

from .install import Install

#: What FL Studio's sampler loads, among what this tool offers.
AUDIO = (".wav", ".wv", ".flac", ".mp3", ".ogg", ".aif", ".aiff")
#: A drum's common name, the folder of `Packs/Drums` it is in, and the files tried
#: first: the 909 and 808 hits FL Studio ships in every edition.
DRUMS: dict[str, tuple[str, tuple[str, ...]]] = {
    "kick": ("Kicks", ("909 Kick", "808 Kick")),
    "snare": ("Snares", ("909 Snare", "808 Snare")),
    "rim": ("Snares", ("909 Rim", "707 Rim")),
    "hat": ("Hats", ("909 CH 1", "808 CH")),
    "openhat": ("Hats", ("909 OH", "808 OH")),
    "clap": ("Percussion", ("909 Clap",)),
    "cowbell": ("Percussion", ("808 Cowbell",)),
    "clave": ("Percussion", ("808 Clav", "909 Clav")),
    "conga": ("Percussion", ("808 Conga",)),
    "ride": ("Cymbals", ("909 Ride", "707 Ride")),
    "crash": ("Cymbals", ("909 Crash", "808 Crash")),
    "tom": ("Toms", ("909 Tom", "808 Tom")),
}
_ALIASES = {
    "hihat": "hat", "hi-hat": "hat", "closedhat": "hat", "ch": "hat", "oh": "openhat",
    "open_hat": "openhat", "open-hat": "openhat", "bd": "kick", "bassdrum": "kick",
    "sd": "snare", "rimshot": "rim", "sidestick": "rim", "handclap": "clap",
}
#: Generators that are not a sound by themselves: controllers, a video player, a bridge to
#: another program, and ones that play a file they must be given first. Each was rendered
#: alone at its default by FL Studio 2026.2 on 2026-12-01 and came out silent or waited on
#: a dialog (Slicex was not tried: it is Fruity Slicer's kind). They are not offered.
NOT_INSTRUMENTS = frozenset({
    "dashboard", "fruity envelope controller", "fruity keyboard controller",
    "fruity video player", "midi out", "patcher", "rewired", "fruity granulizer",
    "fruity slicer 2", "fruity slicer", "slicex", "wave traveller",
})
_SHOWN = 40
_FACTORY = "%FLStudioFactoryData%"


class ContentError(ValueError):
    """What is wrong with a sound that was asked for, worded for the model."""


@dataclass(frozen=True, slots=True)
class Sound:
    #: "sample", "plugin" (a plugin's preset) or "channel" (a channel preset).
    kind: str
    path: Path
    #: How the model names it: `Kicks/909 Kick`, `Sytrus/Bass 1`.
    name: str


class Library:
    """The install's sounds, listed once and searched by words."""

    def __init__(self, install: Install | None, project_root: Path | None = None) -> None:
        self._install = install
        self._project = project_root
        self._samples: list[Sound] | None = None
        self._presets: list[Sound] | None = None

    # -- listing -------------------------------------------------------------------

    def samples(self) -> list[Sound]:
        if self._samples is None:
            found: list[Sound] = []
            packs = self._install.factory / "Patches" / "Packs" if self._install else None
            if packs is not None and packs.is_dir():
                for path in _files(packs, AUDIO):
                    found.append(Sound("sample", path, _named(path, packs)))
            self._samples = found
        return self._samples

    def presets(self) -> list[Sound]:
        if self._presets is None:
            found: list[Sound] = []
            for folder, kind in self._preset_folders():
                for path in _files(folder, (".fst",)):
                    name = _named(path, folder)
                    if kind == "plugin" and name.split("/", 1)[0].lower() in NOT_INSTRUMENTS:
                        continue
                    found.append(Sound(kind, path, name))
            self._presets = found
        return self._presets

    def _preset_folders(self) -> list[tuple[Path, str]]:
        if self._install is None:
            return []
        folders = []
        roots = [self._install.factory / "Patches"]
        if self._install.user_data is not None:
            roots.insert(0, self._install.user_data / "Presets")
        for root in roots:
            folders.append((root / "Plugin presets" / "Generators", "plugin"))
            folders.append((root / "Channel presets", "channel"))
        packs = self._install.factory / "Patches" / "Packs"
        folders.append((packs, "channel"))
        return [(folder, kind) for folder, kind in folders if folder.is_dir()]

    def plugins(self) -> list[str]:
        """The native synths that have presets here."""
        names = {
            sound.name.split("/", 1)[0] for sound in self.presets() if sound.kind == "plugin"
        }
        return sorted(names, key=str.lower)

    # -- finding -------------------------------------------------------------------

    def drum(self, name: str) -> Sound | None:
        key = name.strip().lower().replace(" ", "")
        key = _ALIASES.get(key, key)
        if key not in DRUMS or self._install is None:
            return None
        folder, wanted = DRUMS[key]
        base = self._install.factory / "Patches" / "Packs" / "Drums" / folder
        for stem in wanted:
            for suffix in (".wav", ".wv", ".flac"):
                if (path := base / f"{stem}{suffix}").is_file():
                    return Sound("sample", path, f"Drums/{folder}/{stem}")
        return next(
            (sound for sound in self.samples() if sound.name.startswith(f"Drums/{folder}/")),
            None,
        )

    def sound(self, asked: str) -> Sound:
        """The one sound ``asked`` names, or a `ContentError` saying what there is."""
        text = asked.strip()
        if not text:
            raise ContentError("`instrument` is empty.")
        # A synth's own name first: `BassDrum` is a synth, though `bassdrum` is also what
        # a kick is called.
        plugins = {name.lower(): name for name in self.plugins()}
        if text.lower() in plugins:
            return self._default_of(plugins[text.lower()])
        if (drum := self.drum(text)) is not None:
            return drum
        if (file := self._own_file(text)) is not None:
            return file
        matches = _matches(text, [*self.presets(), *self.samples()])
        if len(matches) == 1 or (matches and matches[0].name.lower() == text.lower()):
            return matches[0]
        # `Arp King` is one preset's own name, though its words are also inside others'.
        last = text.lower().rsplit("/", 1)[-1]
        named = [sound for sound in matches if sound.name.lower().rsplit("/", 1)[-1] == last]
        if len(named) == 1:
            return named[0]
        if matches:
            shown = ", ".join(f"`{sound.name}`" for sound in matches[:12])
            more = f" and {len(matches) - 12} more" if len(matches) > 12 else ""
            raise ContentError(f"`{asked}` matches several sounds: {shown}{more}. Name one.")
        close = difflib.get_close_matches(text.lower(), list(plugins), n=3, cutoff=0.6)
        hint = f" Did you mean {', '.join(plugins[name] for name in close)}?" if close else ""
        raise ContentError(
            f"No sound of FL Studio's matches `{asked}`.{hint} A drum is one of: "
            f"{', '.join(DRUMS)}. Call flstudio with action sounds and a `query` to find a "
            "synth, a preset or a sample."
        )

    def _default_of(self, plugin: str) -> Sound:
        mine = [s for s in self.presets() if s.kind == "plugin" and s.name.startswith(plugin + "/")]
        for sound in mine:
            if sound.path.stem.lower() == "default":
                return sound
        if mine:
            return mine[0]
        raise ContentError(f"`{plugin}` has no preset here to start from.")

    def _own_file(self, text: str) -> Sound | None:
        """A sample of the person's: a path inside the project folder, or anywhere."""
        if not text.lower().endswith(AUDIO):
            return None
        try:
            path = Path(text).expanduser()
        except RuntimeError:
            user = text.split("/", 1)[0]
            raise ContentError(
                f"{text}: {user} is not a user on this machine, so the path names no file. "
                "Give the sample's full path, or one inside the project folder."
            ) from None
        if not path.is_absolute() and self._project is not None:
            path = self._project / path
        # A closed folder, a NUL byte or a link to a name too long, in the shared words.
        if (unusable := unlookable(path)) is not None:
            raise ContentError(unusable.content)
        return Sound("sample", path, path.name) if path.is_file() else None

    # -- for the model -------------------------------------------------------------

    def listing(self, query: str = "") -> str:
        if self._install is None:
            return "FL Studio was not found, so its sounds cannot be listed."
        words = query.strip()
        if not words:
            groups: dict[str, int] = {}
            for sound in self.samples():
                group = "/".join(sound.name.split("/")[:2])
                groups[group] = groups.get(group, 0) + 1
            packs = ", ".join(f"{name} ({count})" for name, count in sorted(groups.items()))
            counts: dict[str, int] = {}
            for sound in self.presets():
                if sound.kind == "plugin":
                    plugin = sound.name.split("/", 1)[0]
                    counts[plugin] = counts.get(plugin, 0) + 1
            synths = ", ".join(f"{name} ({count})" for name, count in sorted(counts.items()))
            return (
                "A channel's `instrument` is one of:\n"
                f"- a drum: {', '.join(DRUMS)} (FL Studio's 909 and 808 hits);\n"
                "- a native synth at its default sound, or one of its presets as "
                f"`SYNTH/PRESET`. Synths and how many presets each has: {synths};\n"
                "- a sample of FL Studio's packs by words of its name, or an audio file of "
                f"the person's by its path. Packs: {packs}.\n"
                "Call sounds with a `query` (words) to see the names that match."
            )
        matches = _matches(words, [*self.presets(), *self.samples()])
        if not matches:
            return f"Nothing of FL Studio's matches `{query}`. Try one word of its name."
        lines = [f"{len(matches)} sounds match `{query}`:"]
        lines += [f"- {sound.name} ({_KIND[sound.kind]})" for sound in matches[:_SHOWN]]
        if len(matches) > _SHOWN:
            lines.append(f"... and {len(matches) - _SHOWN} more: add a word to narrow it.")
        return "\n".join(lines)

    def stored(self, path: Path) -> str:
        """``path`` as FL Studio writes it into a project."""
        install = self._install
        if install is not None:
            try:
                inside = path.resolve().relative_to(install.root.resolve())
            except (OSError, ValueError):
                inside = None
            if inside is not None:
                return str(PureWindowsPath(_FACTORY, *inside.parts))
            if install.prefix is not None:
                seen = programs.windows_path(install.prefix.path, path)
                if not seen:
                    raise ContentError(
                        f"{path} is not reachable from FL Studio's Wine prefix (no drive of "
                        "it leads there). Copy the file into the project folder."
                    )
                return seen
        return str(path)


_KIND = {"sample": "sample", "plugin": "synth preset", "channel": "channel preset"}


def _files(folder: Path, suffixes: Sequence[str]) -> list[Path]:
    try:
        return sorted(
            path for path in folder.rglob("*")
            if path.suffix.lower() in suffixes and path.is_file()
        )
    except OSError:
        return []


def _named(path: Path, base: Path) -> str:
    return "/".join(path.relative_to(base).with_suffix("").parts)


def _matches(text: str, sounds: Sequence[Sound]) -> list[Sound]:
    """Sounds whose name holds every word of ``text``; an exact name comes first."""
    wanted = text.strip().lower()
    words = [word for word in re.split(r"[\s/_\-]+", wanted) if word]
    found = [
        sound for sound in sounds
        if all(word in sound.name.lower() for word in words)
    ]
    found.sort(key=lambda sound: (
        sound.name.lower() != wanted,
        sound.name.lower().rsplit("/", 1)[-1] != wanted.rsplit("/", 1)[-1],
        len(sound.name),
    ))
    return found
