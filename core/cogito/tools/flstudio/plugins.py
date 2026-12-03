"""`fl_plugins`: the plugins FL Studio has, and open-source ones installed from a registry.

    installed   what FL Studio's plugin database lists, and plugin files it has not scanned
    search      the registry by words: name, what it is, licence, formats, size
    install     one registry package: its zip is downloaded, its size and SHA-256 checked,
                and only its plugin files copied into the system's plugin folder
    remove      what `install` put there, to the trash

The registry is Open Audio Stack's (open-audio-stack.github.io; its data is CC0-1.0),
read on 2026-12-01: 641 packages of open-source plugins, every file with a URL, a size and
a SHA-256, 413 of them with a zip for 64-bit Windows that holds a VST3, CLAP or VST2 file.
Nothing outside the registry is installed (the person's choice, 2026-12-01), and an
installer is never run: a package with no zip is answered with its page.

Where a plugin goes is where FL Studio looks (its manual: VST3 and CLAP are found only in
the system folders): `Program Files\\Common Files\\VST3`, `...\\CLAP` and, for VST2, the
folder FL Studio's installer names (`...\\VST2`), inside the Wine prefix on Linux. FL
Studio lists a new plugin after the person runs "Find installed plugins".

`install` and `remove` are asked about every time, automatic mode included
(`guard.policy.ExternalTool.actions`): a plugin is a program that runs inside FL Studio.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urljoin, urlsplit

from cogito import oslocks
from cogito.cancel import CancelToken
from cogito.config import paths
from cogito.errors import CogitoError
from cogito.provider.base import PayloadShape, Provenance, Reproducibility, Retention, ToolSpec
from cogito.tools.base import ToolContext, ToolResult, parameters

from . import install as fl_install
from .untrusted import ABOUT, NAME, NOTE, one_line

REGISTRY_URL = "https://open-audio-stack.github.io/open-audio-stack-registry/index.json"
#: The registry's index was 2.4 MB on 2026-12-01.
MAX_INDEX = 32 * 1024 * 1024
#: The largest plugin zip taken. Sample-based instruments run to gigabytes; a synth or an
#: effect is a few megabytes.
MAX_DOWNLOAD = 512 * 1024 * 1024
MAX_UNPACKED = 2 * 1024 * 1024 * 1024
MAX_MEMBERS = 20_000
#: How long a downloaded index is used before it is asked for again.
INDEX_SECONDS = 24 * 3600
_SHOWN = 20
#: The longest slug and page address kept from the registry.
_SLUG = 80
_PAGE = 300
_ACTIONS = ("installed", "search", "install", "remove")
#: The actions the person is asked about (`cli` hands them to the guard).
ASKED = ("install", "remove")
#: A plugin format, the suffix of its file or bundle, and its folder under the system's
#: plugin folder.
_FORMATS = (("vst3", ".vst3", "VST3"), ("clap", ".clap", "CLAP"), ("dll", ".dll", "VST2"))
_FORMAT_NAMES = frozenset(name for name, _suffix, _folder in _FORMATS)


class PluginError(ValueError):
    """What went wrong, worded for the model."""


@dataclass(frozen=True, slots=True)
class File:
    url: str
    sha256: str
    size: int
    #: "archive" or "installer".
    kind: str
    contains: tuple[str, ...]
    systems: tuple[str, ...]
    architectures: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Package:
    slug: str
    name: str
    version: str
    author: str
    description: str
    license: str
    #: "instrument", "effect", "generator", "sampler" or "tool".
    kind: str
    tags: tuple[str, ...]
    page: str
    files: tuple[File, ...]


#: Fetches a URL's bytes, refusing more than ``limit``.
Fetch = Callable[..., bytes]
#: Hands a URL's body, chunk by chunk, to ``write``, refusing more than ``limit``.
Download = Callable[..., str | None]


#: How many redirects a download follows: a CDN or two, never a loop.
_MAX_REDIRECTS = 5
_REDIRECTS = (301, 302, 303, 307, 308)


def download(
    url: str, write: Callable[[bytes], Any], *, limit: int, cancel: CancelToken | None = None
) -> str:
    """A URL's body over https, in chunks given to ``write``. Redirects are followed by
    hand and only to https: a redirect to another scheme is refused before anything is
    requested from it. Returns the address that answered. Nothing is kept here, so a large
    file is never held in memory by this."""
    import httpx

    if not url.lower().startswith("https://"):
        raise PluginError(f"{_shown(url)} is not an https address, so it is not downloaded.")
    current = url
    try:
        with httpx.Client(follow_redirects=False, timeout=60.0) as client:
            for _hop in range(_MAX_REDIRECTS + 1):
                with client.stream(
                    "GET", current, headers={"User-Agent": "cogito"}
                ) as response:
                    if response.status_code in _REDIRECTS:
                        current = _redirect_target(url, current, response)
                        continue
                    if response.status_code != 200:
                        raise PluginError(f"{_shown(current)} answered {response.status_code}.")
                    taken = 0
                    for chunk in response.iter_bytes():
                        taken += len(chunk)
                        if taken > limit:
                            raise PluginError(
                                f"{_shown(current)} is larger than {limit // (1024 * 1024)} MB "
                                "and was not taken."
                            )
                        if cancel is not None and cancel.cancelled:
                            raise PluginError("Stopped while downloading.")
                        write(chunk)
                    return current
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise PluginError(
            f"{_shown(url)} could not be downloaded: {one_line(exc, _PAGE)}"
        ) from None
    raise PluginError(
        f"{_shown(url)} redirected more than {_MAX_REDIRECTS} times; it was not taken."
    )


def _shown(url: str) -> str:
    """An address a server or the registry gave, as one capped line for the model."""
    return one_line(url, _PAGE)


def _origin(url: str) -> str:
    """Only the scheme and host of an address: a redirect's path is the server's words."""
    try:
        parts = urlsplit(url)
        return one_line(f"{parts.scheme}://{parts.hostname or '?'}", _PAGE)
    except ValueError:
        return "an address that does not parse"


def _redirect_target(first: str, current: str, response: Any) -> str:
    """Where a redirect points, only when that is an https address."""
    where = response.headers.get("location", "").strip()
    if not where:
        raise PluginError(
            f"{_shown(current)} redirected without saying where to; it was not taken."
        )
    target = urljoin(current, where)
    if urlsplit(target).scheme.lower() != "https":
        raise PluginError(
            f"{_shown(current)} redirected to {_origin(target)}, which is not https; it was "
            f"not requested (the download began at {_shown(first)})."
        )
    return target


def fetch(url: str, *, limit: int, cancel: CancelToken | None = None) -> bytes:
    """A small URL's bytes, for the registry's index. A plugin's zip goes through
    `download` instead, to a file."""
    body = bytearray()
    download(url, body.extend, limit=limit, cancel=cancel)
    return bytes(body)


class Registry:
    """The registry's packages, read once a session and kept on disk for a day."""

    def __init__(self, fetch_url: Fetch = fetch, cache: Path | None = None) -> None:
        self._fetch = fetch_url
        self._cache = cache if cache is not None else paths.cache_dir() / "open-audio-stack.json"
        self._packages: list[Package] | None = None
        #: Set when the packages come from an older saved index than a fresh one.
        self.note = ""

    def packages(self) -> list[Package]:
        if self._packages is None:
            self._packages = self._load()
        return self._packages

    def _saved(self) -> tuple[list[Package], float] | None:
        """The packages of the saved index and its age in seconds, or None when there is
        none or it does not read: a cut-off or odd file is never taken for the index."""
        try:
            age = max(0.0, time.time() - self._cache.stat().st_mtime)
            saved = _packages(json.loads(self._cache.read_bytes()))
        except (OSError, ValueError, RecursionError, PluginError):
            return None
        return (saved, age) if saved else None

    def _load(self) -> list[Package]:
        saved = self._saved()
        if saved is not None and saved[1] < INDEX_SECONDS:
            return saved[0]
        try:
            raw = self._fetch(REGISTRY_URL, limit=MAX_INDEX)
        except PluginError as exc:
            problem: PluginError = PluginError(
                f"The plugin registry could not be read ({exc}). Try again later."
            )
            reason = str(exc)
        else:
            try:
                fresh = _packages(json.loads(raw))
            except (ValueError, RecursionError) as exc:
                problem = PluginError(f"The plugin registry could not be read ({exc}).")
                reason = "its index was not JSON"
            except PluginError as exc:
                problem, reason = exc, "its index is not in the shape this tool reads"
            else:
                if fresh:
                    # Only an index that read is kept, and swapped in whole.
                    with contextlib.suppress(OSError):
                        _write_atomic(self._cache, raw)
                    return fresh
                problem = PluginError("The plugin registry's index lists no plugins.")
                reason = "its index lists no plugins"
                if saved is None:
                    return fresh
        if saved is None:
            raise problem
        days = int(saved[1] // 86400)
        self.note = (
            f"The registry could not be asked again ({reason}), so this is the saved index, "
            f"{days} day{'s' if days != 1 else ''} old."
        )
        return saved[0]

    def search(self, query: str, system: str) -> list[Package]:
        words = [word for word in query.lower().split() if word]
        found = []
        for package in self.packages():
            if pick(package, system) is None and not _installer_only(package, system):
                continue
            text = " ".join(
                (package.slug, package.name, package.description, package.kind, *package.tags)
            ).lower()
            if all(word in text for word in words):
                found.append(package)
        found.sort(key=lambda package: (
            not any(word in package.name.lower() for word in words), package.name.lower(),
        ))
        return found

    def find(self, name: str) -> Package:
        """The package a slug or a name means, or a `PluginError` listing the close ones."""
        wanted = name.strip().lower()
        exact = [
            p for p in self.packages()
            if wanted in (p.slug.lower(), p.name.lower(), p.slug.lower().rsplit("/", 1)[-1])
        ]
        if len(exact) == 1:
            return exact[0]
        close = exact or [
            p for p in self.packages() if wanted and wanted in f"{p.slug} {p.name}".lower()
        ]
        if not close:
            raise PluginError(
                f"The registry has no plugin `{name}`. Call fl_plugins with action search "
                "and words of what it is."
            )
        shown = ", ".join(f"`{p.slug}` ({p.name})" for p in close[:8])
        raise PluginError(f"`{name}` matches several plugins: {shown}. Give one's full name.")


def _packages(index: Any) -> list[Package]:
    """The packages an index holds. An entry that is not in the shape this reads is left
    out, so one bad entry does not take the rest with it."""
    plugins = index.get("plugins") if isinstance(index, Mapping) else None
    if not isinstance(plugins, Mapping):
        raise PluginError("The plugin registry's index is not in the shape this tool reads.")
    found = []
    for slug, entry in plugins.items():
        try:
            package = _package(str(slug), entry)
        except (TypeError, ValueError, AttributeError, OverflowError):
            continue
        if package is not None:
            found.append(package)
    return found


def _package(slug: str, entry: Any) -> Package | None:
    if not isinstance(entry, Mapping):
        return None
    version = str(entry.get("version") or "")
    latest = (entry.get("versions") or {}).get(version)
    if not isinstance(latest, Mapping):
        return None
    files = []
    for item in latest.get("files") or ():
        if not isinstance(item, Mapping) or not isinstance(item.get("url"), str):
            continue
        files.append(File(
            url=item["url"], sha256=str(item.get("sha256") or "").lower(),
            size=int(item.get("size") or 0), kind=str(item.get("type") or ""),
            contains=tuple(str(part) for part in item.get("contains") or ()),
            systems=tuple(
                str(system.get("type")) for system in item.get("systems") or ()
                if isinstance(system, Mapping)
            ),
            architectures=tuple(str(part) for part in item.get("architectures") or ()),
        ))
    # The registry's text is others' words: each field is one short line from here on, so
    # every result that names a package is safe to show.
    return Package(
        slug=one_line(slug, _SLUG), name=one_line(latest.get("name") or slug),
        version=one_line(version), author=one_line(latest.get("author") or ""),
        description=str(latest.get("description") or ""),
        license=one_line(latest.get("license") or ""), kind=one_line(latest.get("type") or ""),
        tags=tuple(one_line(tag) for tag in latest.get("tags") or ()),
        page=one_line(latest.get("url") or "", _PAGE), files=tuple(files),
    )


def registry_system(found: fl_install.Install) -> str:
    """The registry's name for the system FL Studio's plugins are built for: Windows
    plugins on Windows and inside Wine, macOS ones on a Mac."""
    return "mac" if found.system == "mac" else "win"


def _fits(file: File, system: str) -> bool:
    wanted = {name for name, _suffix, _folder in _FORMATS}
    return (
        system in file.systems
        and (not file.architectures or "x64" in file.architectures or system == "mac")
        and bool(wanted & set(file.contains))
    )


def pick(package: Package, system: str) -> File | None:
    """The zip of ``package`` for ``system`` that holds a plugin FL Studio loads, with a
    size and a SHA-256, or None."""
    for file in package.files:
        if file.kind == "archive" and _fits(file, system) and file.sha256 and file.size > 0:
            return file
    return None


def _installer_only(package: Package, system: str) -> bool:
    return any(file.kind == "installer" and _fits(file, system) for file in package.files)


def folders(found: fl_install.Install, env: Mapping[str, str] | None = None) -> dict[str, Path]:
    """Where each format's plugins go for this install, by the registry's format name."""
    env = os.environ if env is None else env
    if found.system == "mac":
        base = Path(env.get("HOME") or Path.home()) / "Library" / "Audio" / "Plug-Ins"
        return {"vst3": base / "VST3", "clap": base / "CLAP"}
    if found.prefix is not None:
        common = found.prefix.drive_c / "Program Files" / "Common Files"
    else:
        common = Path(
            env.get("CommonProgramW6432") or env.get("CommonProgramFiles")
            or r"C:\Program Files\Common Files"
        )
    return {name: common / folder for name, _suffix, folder in _FORMATS}


def _source(listed_url: str, reached: list[str]) -> str:
    """Where the zip came from, for the result: the host that served it, and the registry's
    own host when a redirect led somewhere else."""
    host = (urlsplit(reached[-1] if reached else listed_url).hostname or "?").lower()
    listed = (urlsplit(listed_url).hostname or "").lower()
    if listed and listed != host:
        return (
            f"It was downloaded from {host} (the registry's address, {listed}, "
            "redirected there)."
        )
    return f"It was downloaded from {host}."


def _megabytes(size: int) -> str:
    return f"{size / (1024 * 1024):.1f} MB"


def _describe_remove(
    text: str, name: str, found: fl_install.Install, manifest: Path | None
) -> str:
    """The remove card: ``text`` and one line for each path the record names."""
    mine = _manifest(manifest if manifest is not None else _manifest_file()).get(
        str(found.root)
    ) or {}
    slug = _slug_in(mine, name)
    if slug is None:
        return text
    lines = [text]
    elsewhere = _recorded_elsewhere(mine, slug)
    for named in mine[slug].get("files", ()):
        inside = _inside_plugin_folders(str(named), found) is not None
        shown = _shown(str(named))
        if not inside:
            lines.append(f"- {shown} (outside the plugin folders: not touched)")
        elif _changed_since_install(Path(str(named)), mine[slug]):
            lines.append(f"- {shown} (changed since it was installed: not touched)")
        elif str(named) in elsewhere:
            lines.append(
                f"- {shown} (also recorded for `{_shown(elsewhere[str(named)])}`: not touched)"
            )
        else:
            lines.append(f"- {shown}")
    return "\n".join(lines)


def describe(
    arguments: Mapping[str, Any], registry: Registry, find: Any, manifest: Path | None = None
) -> str:
    """What the card shows for an `install` or a `remove`: the plugin, where it comes
    from, its size and licence, and the folders it goes to; for a `remove`, the paths the
    record names."""
    action = str(arguments.get("action") or "").strip().lower()
    name = str(arguments.get("name") or arguments.get("query") or "").strip()
    found = find()
    if action == "remove":
        text = f"Remove the plugin `{name}` that was installed for FL Studio (to the trash)."
        if found is None:
            return text
        try:
            return _describe_remove(text, name, found, manifest)
        except (AttributeError, TypeError, ValueError):
            # The card is asked for inside the guard: it never raises.
            return text
    try:
        package = registry.find(name)
    except PluginError as exc:
        return f"(not found: {exc})"
    if found is None:
        return f"{package.name} {package.version} (FL Studio was not found)"
    file = pick(package, registry_system(found))
    if file is None:
        return f"{package.name} {package.version} has no zip to install; nothing is downloaded."
    where = folders(found)
    targets = sorted({str(where[part]) for part in file.contains if part in where})
    return "\n".join([
        f"{package.name} {package.version} · {package.license or 'no licence stated'} · "
        f"{_megabytes(file.size)}",
        _shown(file.url),
        "into " + ", ".join(targets),
    ])


# -- installing ------------------------------------------------------------------------


def _manifest_file() -> Path:
    return paths.data_dir() / "flstudio-plugins.json"


def _well_formed(data: Any) -> bool:
    """Whether ``data`` has the shape the record is written in: install roots, each a
    mapping of slugs to entries, each entry a mapping whose `files` are text and whose
    `hashes` are a mapping. Anything else is treated as a corrupt record."""
    if not isinstance(data, dict):
        return False
    for plugins_of_root in data.values():
        if not isinstance(plugins_of_root, dict):
            return False
        for entry in plugins_of_root.values():
            if not isinstance(entry, dict):
                return False
            files = entry.get("files", [])
            if not isinstance(files, list) or not all(isinstance(item, str) for item in files):
                return False
            if not isinstance(entry.get("hashes", {}), dict):
                return False
    return True


def _manifest(path: Path, *, repair: bool = False) -> dict[str, Any]:
    """The record of what the tool installed. A file that cannot be read is never taken
    for an empty record: with ``repair`` (a call that will write) it is kept aside as
    `NAME.corrupt` and the call says so; a plain read just sees nothing."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        if repair:
            raise PluginError(
                f"The record of installed plugins ({path}) could not be read ({exc}); "
                "nothing was done."
            ) from None
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if _well_formed(data):
        return data
    if not repair:
        return {}
    kept = path.with_name(path.name + ".corrupt")
    if kept.exists():
        kept = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
    try:
        os.replace(path, kept)
    except OSError as exc:
        raise PluginError(
            f"The record of installed plugins ({path}) is corrupt and could not be set "
            f"aside ({exc}); nothing was done."
        ) from None
    raise PluginError(
        f"The record of installed plugins ({path}) was corrupt, so it was kept as {kept} "
        "and nothing was done. Plugins it listed may still be in FL Studio's folders: the "
        "person removes those by hand. Call again to start a new record."
    )


@contextlib.contextmanager
def _locked(record: Path) -> Iterator[None]:
    """Hold the record's lock, so two Cogito processes never read, change and write it
    over each other. The kernel frees the lock when the process ends."""
    try:
        record.parent.mkdir(parents=True, exist_ok=True)
        handle = (record.with_name(record.name + ".lock")).open("a+b")
    except OSError as exc:
        raise PluginError(
            f"The record of installed plugins ({record}) could not be locked ({exc}); "
            "nothing was done."
        ) from None
    with handle:
        oslocks.lock(handle)
        try:
            yield
        finally:
            oslocks.unlock(handle)


def _write_atomic(path: Path, data: bytes) -> None:
    """Write ``data`` to a file of its own and swap it in, so a crash or a full disk
    leaves the old file whole."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, scratch = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(scratch, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(scratch)
        raise


def _write_manifest(path: Path, data: dict[str, Any]) -> None:
    """Write the record whole, so a crash or a full disk leaves the old record."""
    _write_atomic(path, json.dumps(data, indent=1).encode("utf-8"))


def _digest(path: Path) -> str:
    """A hash of a plugin file, or of a bundle folder: its files' names and contents, in
    order. A link is hashed by where it points, never followed."""
    result = hashlib.sha256()
    if path.is_symlink():
        result.update(b"link:" + os.readlink(path).encode("utf-8", "surrogateescape"))
    elif path.is_dir():
        for entry in sorted(path.rglob("*"), key=lambda item: item.relative_to(path).as_posix()):
            result.update(entry.relative_to(path).as_posix().encode("utf-8", "surrogateescape"))
            if entry.is_symlink():
                result.update(b"link:" + os.readlink(entry).encode("utf-8", "surrogateescape"))
            elif entry.is_file():
                result.update(b"\0" + _file_digest(entry).encode())
    else:
        return _file_digest(path)
    return result.hexdigest()


def _file_digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            result.update(chunk)
    return result.hexdigest()


def _recorded_elsewhere(mine: Mapping[str, Any], slug: str) -> dict[str, str]:
    """Each path another entry than ``slug`` records, with that entry's slug."""
    elsewhere: dict[str, str] = {}
    for other, entry in mine.items():
        if other != slug:
            for text in entry.get("files", ()):
                elsewhere.setdefault(str(text), other)
    return elsewhere


def _owned(mine: Mapping[str, Any]) -> dict[str, str | None]:
    """Every path this install's record names, with the hash it had when the tool put it
    there, or None for a record written before hashes were kept."""
    owned: dict[str, str | None] = {}
    for entry in mine.values():
        hashes = entry.get("hashes") or {}
        for text in entry.get("files", ()):
            owned[str(text)] = hashes.get(str(text))
    return owned


def _check_replaceable(target: Path, owned: Mapping[str, str | None]) -> None:
    """Refuse a target the tool may not replace: one it never installed, one whose
    record has no hash to compare, or one that is no longer what it installed."""
    if str(target) not in owned:
        # Something the person put there: never replaced from here.
        raise PluginError(
            f"{target} is already there and this tool did not install it, so "
            "it is left as it is and nothing was installed. The person removes "
            "it first if they want the registry's version."
        )
    recorded = owned[str(target)]
    if recorded is None:
        raise PluginError(
            f"{target} was put there by an earlier version of this tool, which kept no way "
            "to tell whether it is still that file, so it is left as it is and nothing was "
            "installed. Remove it with fl_plugins remove first to install the new one."
        )
    if _digest(target) != recorded:
        raise PluginError(
            f"{target} changed after this tool installed it (the person or another program "
            "wrote to it), so it is left as it is and nothing was installed. The person "
            "removes it first if they want the registry's version."
        )


def _undo(
    touched: list[Path], trashed: list[Any], trash: Callable[[Path], Any]
) -> list[str]:
    """Put back what a failed install changed: what it placed goes to the trash and what
    it had trashed is restored. Returns what could not be put back."""
    from cogito.guard.trash import Trashed
    from cogito.guard.trash import restore as restore_trashed

    left: list[str] = []
    for target in reversed(touched):
        if os.path.lexists(target):
            try:
                trash(target)
            except (OSError, CogitoError) as exc:
                left.append(f"{target} ({exc})")
    for entry in reversed(trashed):
        if isinstance(entry, Trashed):
            try:
                restore_trashed(entry)
            except (OSError, CogitoError) as exc:
                left.append(f"{entry.original} is in the trash as {entry.trashed} ({exc})")
    return left


def _members(archive: zipfile.ZipFile, system: str) -> dict[str, list[zipfile.ZipInfo]]:
    """The plugins a zip holds for ``system``, by their name inside it: a file
    (`Synth.vst3`, `Synth.clap`, `Synth.dll`) or a bundle folder (`Synth.vst3/...`).
    A path that leaves the zip, a link, or a zip past the limits is refused."""
    infos = archive.infolist()
    if len(infos) > MAX_MEMBERS or sum(info.file_size for info in infos) > MAX_UNPACKED:
        raise PluginError("The zip unpacks to more than this tool takes; nothing was installed.")
    roots: dict[str, list[zipfile.ZipInfo]] = {}
    for info in infos:
        name = info.filename.replace("\\", "/")
        parts = PurePosixPath(name).parts
        if name.startswith("/") or ".." in parts or (parts and ":" in parts[0]):
            raise PluginError(
                f"The zip names a path outside itself (`{info.filename}`); nothing was "
                "installed."
            )
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise PluginError("The zip holds a link; nothing was installed.")
        if "__MACOSX" in parts:
            continue
        for depth, part in enumerate(parts):
            # A name that is only the ending (`.vst3`) is a hidden file, not a plugin.
            if (len(part) > 5 and part.lower().endswith((".vst3", ".clap"))) or (
                depth == len(parts) - 1 and len(part) > 4 and part.lower().endswith(".dll")
            ):
                roots.setdefault("/".join(parts[: depth + 1]), []).append(info)
                break
    plugins: dict[str, list[zipfile.ZipInfo]] = {}
    has_modern = any(not root.lower().endswith(".dll") for root in roots)
    for root, found in roots.items():
        single = len(found) == 1 and found[0].filename.replace("\\", "/").rstrip("/") == root
        if root.lower().endswith(".dll") and has_modern:
            # A VST3 or CLAP is there: a .dll beside it is a library, not the plugin.
            continue
        if single and not found[0].is_dir():
            head = archive.open(found[0]).read(4)
            if system == "win" and head[:2] != b"MZ":
                continue
            if system == "mac" and head[:2] == b"MZ":
                continue
        else:
            # A bundle says which system it is for in its folders' names.
            marker = "-win" if system == "win" else "/macos/"
            if not any(marker in info.filename.lower() for info in found):
                continue
        files = [info for info in found if not info.is_dir()]
        if files:
            # A bundle with no file in it holds nothing to install.
            plugins[root] = files
    return plugins


#: Words in a zip's path that mark the 64-bit build of a plugin FL Studio's 64-bit loads.
_SIXTY_FOUR = frozenset({"x64", "x86_64", "win64", "64", "64bit", "amd64"})


def _is_64_bit(root: str) -> bool:
    return any(word in _SIXTY_FOUR for word in re.split(r"[^0-9a-z_]+", root.lower()))


def _one_per_target(
    plugins: dict[str, list[zipfile.ZipInfo]], package: Package
) -> dict[str, list[zipfile.ZipInfo]]:
    """The plugins with one root for each name a plugin folder would hold. Two roots of
    one name (`x64/Synth.dll`, `x86/Synth.dll`) are one plugin built twice: the one whose
    path names a 64-bit build is taken; when that does not tell them apart, the zip is
    refused before anything moves."""
    by_target: dict[tuple[str, str], list[str]] = {}
    for root in plugins:
        name = PurePosixPath(root).name
        by_target.setdefault((PurePosixPath(root).suffix.lower(), name.lower()), []).append(root)
    chosen: dict[str, list[zipfile.ZipInfo]] = {}
    for (_suffix, _name), roots in by_target.items():
        if len(roots) > 1:
            sixty_four = [root for root in roots if _is_64_bit(root)]
            if len(sixty_four) != 1:
                raise PluginError(
                    f"{package.name}'s zip holds {len(roots)} plugins named "
                    f"`{PurePosixPath(roots[0]).name}` ({', '.join(roots[:4])}) and none of "
                    f"them can be told to be the 64-bit one, so nothing was installed. "
                    f"Its page: {package.page}"
                )
            roots = sixty_four
        chosen[roots[0]] = plugins[roots[0]]
    return chosen


def _unpack(
    archive: zipfile.ZipFile, system: str, scratch: Path, where: Mapping[str, Path],
    package: Package,
) -> list[tuple[Path, Path]]:
    """Unpack the plugins ``archive`` holds for ``system`` into ``scratch``, as pairs of
    the unpacked file or folder and the path it goes to. A zip that cannot be read raises
    the zip module's own errors, which the caller turns into a `PluginError`."""
    plugins = _members(archive, system)
    if not plugins:
        raise PluginError(
            f"{package.name}'s zip holds no VST3, CLAP or VST2 plugin for this "
            f"system; nothing was installed. Its page: {package.page}"
        )
    staged: list[tuple[Path, Path]] = []
    for root, infos in _one_per_target(plugins, package).items():
        name = PurePosixPath(root).name
        lowered = name.lower()
        kind = next(part for part, ending, _folder in _FORMATS if lowered.endswith(ending))
        if kind not in where:
            continue
        target = where[kind] / name
        unpacked = scratch / kind / name
        for info in infos:
            inner = PurePosixPath(info.filename.replace("\\", "/")).relative_to(root)
            out = unpacked.joinpath(*inner.parts) if inner.parts else unpacked
            out.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, out.open("wb") as sink:
                shutil.copyfileobj(source, sink)
        staged.append((unpacked, target))
    if not staged:
        raise PluginError(f"{package.name} has no format this system's FL Studio loads.")
    return staged


def _scratch_base() -> Path | None:
    """The folder a download and its unpacked files are kept in: under Cogito's cache, on
    disk. The system's temp folder is a tmpfs on many systems, where a file is RAM.
    None (the system's temp folder) only when the cache folder cannot be made."""
    base = paths.cache_dir() / "plugin-downloads"
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return base


def install_package(
    found: fl_install.Install, package: Package, *, download_url: Download = download,
    cancel: CancelToken | None = None, manifest: Path | None = None,
    env: Mapping[str, str] | None = None, trash: Callable[[Path], Any] | None = None,
    reached: list[str] | None = None,
) -> list[Path]:
    """Download ``package``'s zip to a file, check it, and copy its plugins into this
    install's plugin folders. Returns what was put there. The zip is never held in memory:
    it is written to a file under Cogito's cache folder, on disk.
    The address that finally served the zip (after any redirects) is added to ``reached``.

    It is all or nothing: the record names the targets before anything moves, a copy the
    tool installed earlier and nobody changed goes to the trash before it is replaced, and
    if any step fails what was placed goes to the trash and what was replaced comes back.
    A target the tool did not install, or one that changed since, is never touched."""
    system = registry_system(found)
    file = pick(package, system)
    if file is None:
        if _installer_only(package, system):
            raise PluginError(
                f"{package.name} comes only as an installer, which this tool never runs. "
                f"Give the person its page to install it themselves: {package.page}"
            )
        raise PluginError(f"{package.name} has no plugin for this system in the registry.")
    if file.size > MAX_DOWNLOAD:
        raise PluginError(
            f"{package.name} is {_megabytes(file.size)}, over what this tool downloads. Its "
            f"page: {package.page}"
        )
    where = folders(found, env)
    with tempfile.TemporaryDirectory(prefix="cogito-plugin-", dir=_scratch_base()) as scratch:
        # The scratch folder, and the zip in it, go on every way out, failures included.
        zip_path = Path(scratch) / "download.zip"
        digest = hashlib.sha256()
        size = 0
        try:
            with zip_path.open("wb") as sink:
                def take(chunk: bytes) -> None:
                    nonlocal size
                    size += len(chunk)
                    digest.update(chunk)
                    sink.write(chunk)

                served = download_url(
                    file.url, take, limit=min(MAX_DOWNLOAD, file.size + 1), cancel=cancel
                )
                if reached is not None:
                    reached.append(served or file.url)
        except OSError as exc:
            raise PluginError(
                f"The download could not be saved ({exc}); nothing was installed."
            ) from None
        if size != file.size:
            raise PluginError(
                f"The download is {size:,} bytes and the registry says {file.size:,}; "
                "nothing was installed."
            )
        if digest.hexdigest() != file.sha256:
            raise PluginError(
                "The download's SHA-256 is not the one the registry gives; nothing was "
                f"installed. Got {digest.hexdigest()}, expected {file.sha256}."
            )
        try:
            archive = zipfile.ZipFile(zip_path)
        except zipfile.BadZipFile:
            raise PluginError(
                f"{package.name}'s download is not a zip this tool can open; nothing was "
                f"installed. Its page: {package.page}"
            ) from None
        with archive:
            try:
                staged = _unpack(archive, system, Path(scratch), where, package)
            except (
                zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError,
                zlib.error,
            ) as exc:
                raise PluginError(
                    f"{package.name}'s zip could not be unpacked ({one_line(exc, _PAGE)}); "
                    f"nothing was installed. Its page: {package.page}"
                ) from None
            record = manifest if manifest is not None else _manifest_file()
            with _locked(record):
                return _commit(found, package, file, staged, record, trash)


def _commit(
    found: fl_install.Install, package: Package, file: File,
    staged: list[tuple[Path, Path]], record: Path, trash: Callable[[Path], Any] | None,
) -> list[Path]:
    """Move the staged plugins into place and record them, with the record's lock held."""
    known = _manifest(record, repair=True)
    mine = known.setdefault(str(found.root), {})
    # Only what this package installed is replaceable: a file another package's entry
    # records is that package's, and removing either would take it from the other.
    owned = _owned({key: value for key, value in mine.items() if key == package.slug})
    elsewhere = _recorded_elsewhere(mine, package.slug)
    for _unpacked, target in staged:
        if str(target) in elsewhere:
            raise PluginError(
                f"{target} belongs to `{elsewhere[str(target)]}`, another plugin this tool "
                f"installed, so it is left as it is and nothing was installed. Remove that "
                f"one with fl_plugins remove first, or give the person {package.name}'s page: "
                f"{package.page}"
            )
        if os.path.lexists(target):
            _check_replaceable(target, owned)
    if trash is None:
        from cogito.guard.trash import trash as to_trash

        trash = to_trash
    targets = [target for _unpacked, target in staged]
    if len(set(targets)) != len(targets):
        raise PluginError(
            f"{package.name}'s zip would put two plugins at one path; nothing was installed."
        )
    hashes = {str(target): _digest(unpacked) for unpacked, target in staged}
    previous = mine.get(package.slug)
    entry = {
        "name": package.name, "version": package.version, "url": file.url,
        "sha256": file.sha256, "files": [str(path) for path in targets],
        "hashes": hashes, "installed": time.strftime("%Y-%m-%d"),
    }
    # The record says what is about to be there before anything moves, so a
    # crash leaves files `remove` knows, never files nobody owns.
    mine[package.slug] = {**entry, "state": "installing"}
    try:
        _write_manifest(record, known)
    except OSError as exc:
        raise PluginError(
            f"The record of installed plugins could not be written ({exc}); "
            "nothing was installed."
        ) from None
    touched: list[Path] = []
    trashed: list[Any] = []
    current = targets[0]
    try:
        for unpacked, target in staged:
            current = target
            target.parent.mkdir(parents=True, exist_ok=True)
            touched.append(target)
            if os.path.lexists(target):
                trashed.append(trash(target))
            shutil.move(str(unpacked), str(target))
        mine[package.slug] = entry
        try:
            _write_manifest(record, known)
        except OSError as exc:
            raise PluginError(
                f"The record of installed plugins could not be written ({exc}); "
                "the install was undone."
            ) from None
    except (OSError, CogitoError, PluginError) as exc:
        left = _undo(touched, trashed, trash)
        if previous is None:
            del mine[package.slug]
        else:
            mine[package.slug] = previous
        if not left:
            with contextlib.suppress(OSError):
                _write_manifest(record, known)
        if isinstance(exc, PluginError):
            message = str(exc)
        else:
            message = (
                f"{current} could not be written ({exc}). Nothing was installed. "
                "On Windows that folder needs administrator rights: the person "
                f"installs the plugin from its page, {package.page}"
            )
        if left:
            message += (
                " Not everything could be put back: " + "; ".join(left)
                + ". `fl_plugins remove` takes out what is recorded."
            )
        raise PluginError(message) from None
    return targets


def _changed_since_install(path: Path, entry: Mapping[str, Any]) -> bool:
    """Whether ``path`` is no longer what the tool installed: its hash is not the one the
    record kept. A record with no hash for it (written before hashes were kept) cannot
    say, so such a path is not called changed. A file that cannot be read is."""
    recorded = (entry.get("hashes") or {}).get(str(path))
    if recorded is None or not os.path.lexists(path):
        return False
    try:
        return _digest(path) != recorded
    except OSError:
        return True


def _inside_plugin_folders(text: str, found: fl_install.Install) -> Path | None:
    """The entry a record path names, when it is strictly inside one of this install's
    plugin folders once links and `..` are resolved, and that folder is not itself a link;
    None otherwise. The entry itself is judged, not what a last link points at: removing a
    link moves the link."""
    path = Path(text)
    if path.name in ("", ".", ".."):
        return None
    try:
        entry = Path(os.path.realpath(path.parent)) / path.name
        for folder in folders(found).values():
            if folder.is_symlink():
                # A folder that is a link leads wherever it was pointed (a shell `ln -s`
                # asks nothing), so what it holds is not taken for a plugin's.
                continue
            root = Path(os.path.realpath(folder))
            if entry != root and entry.is_relative_to(root):
                return path
    except (OSError, ValueError):
        pass
    return None


def _slug_in(mine: Mapping[str, Any], name: str) -> str | None:
    wanted = name.strip().lower()
    return next(
        (key for key, entry in mine.items()
         if wanted in (key.lower(), str(entry.get("name", "")).lower(),
                       key.lower().rsplit("/", 1)[-1])),
        None,
    )


def remove_package(
    found: fl_install.Install, name: str, *, manifest: Path | None = None,
    trash: Callable[[Path], Any] | None = None, skipped: list[Path] | None = None,
    changed: list[Path] | None = None,
) -> tuple[str, list[Path]]:
    """Take out a plugin `install_package` put there. Only what its record names is
    touched, and it goes to the trash. The record is a file anyone who can write the
    person's files can edit, so a path that is not inside this install's plugin folders
    is left alone and added to ``skipped``, and one that is no longer what the tool
    installed (the person or a program wrote to it) is left alone and added to
    ``changed``, as `install` leaves such a file."""
    record = manifest if manifest is not None else _manifest_file()
    with _locked(record):
        known = _manifest(record, repair=True)
        mine = known.get(str(found.root)) or {}
        slug = _slug_in(mine, name)
        if slug is None:
            listed = ", ".join(f"`{key}`" for key in mine) or "none"
            raise PluginError(
                f"This tool did not install a plugin `{name}`, so it does not remove it. It "
                f"installed: {listed}. Others are removed by the person."
            )
        if trash is None:
            from cogito.guard.trash import trash as to_trash

            trash = to_trash
        gone = []
        elsewhere = _recorded_elsewhere(mine, slug)
        for text in mine[slug].get("files", ()):
            path = _inside_plugin_folders(str(text), found)
            if path is None or str(text) in elsewhere:
                if skipped is not None:
                    skipped.append(Path(str(text)))
                continue
            if _changed_since_install(path, mine[slug]):
                if changed is not None:
                    changed.append(path)
                continue
            if os.path.lexists(path):
                trash(path)
                gone.append(path)
        del mine[slug]
        try:
            _write_manifest(record, known)
        except OSError as exc:
            raise PluginError(
                f"The plugin's files went to the trash, but the record of installed plugins "
                f"could not be updated ({exc})."
            ) from None
    return slug, gone


def listed(found: fl_install.Install, *, manifest: Path | None = None) -> str:
    """What FL Studio has: its plugin database, the plugin files in its folders, and
    which of them this tool installed."""
    lines = [NOTE, f"{found.label}."]
    scanned: dict[str, str] = {}
    database = found.user_data / "Presets" / "Plugin database" / "Installed" if (
        found.user_data
    ) else None
    if database is not None and database.is_dir():
        for nfo in sorted(database.rglob("*.nfo")):
            values = _nfo(nfo)
            name = one_line(values.get("ps_file_name_0") or values.get("ps_name") or nfo.stem)
            kind = one_line("/".join(nfo.relative_to(database).parts[:2]))
            scanned[name] = kind
    if scanned:
        lines.append(f"FL Studio's plugin database lists {len(scanned)} plugins:")
        lines += [f"- {name} ({kind})" for name, kind in sorted(scanned.items())[:80]]
        if len(scanned) > 80:
            lines.append(f"... and {len(scanned) - 80} more.")
    else:
        lines.append(
            "FL Studio's plugin database lists no third-party plugin yet: it fills when "
            "the person runs Options > Manage plugins > Find installed plugins."
        )
    on_disk = []
    for kind, folder in sorted(folders(found).items()):
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            continue
        suffix = next(ending for part, ending, _folder in _FORMATS if part == kind)
        on_disk += [
            f"- {one_line(entry.name)} ({folder})" for entry in entries
            if entry.name.lower().endswith(suffix)
        ]
    if on_disk:
        lines.append("Plugin files in its folders:")
        lines += on_disk[:80]
    mine = _manifest(manifest if manifest is not None else _manifest_file()).get(
        str(found.root)
    ) or {}
    if mine:
        lines.append(
            "Installed by this tool: "
            + ", ".join(
                one_line(f"{entry.get('name', slug)} {entry.get('version', '')}", NAME * 2)
                + (" (unfinished install)" if entry.get("state") == "installing" else "")
                for slug, entry in mine.items()
            )
            + "."
        )
    return "\n".join(lines)


def _nfo(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    with contextlib.suppress(OSError):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[:200]:
            key, sep, value = line.partition("=")
            if sep:
                values[key.strip()] = value.strip()
    return values


# -- the tool --------------------------------------------------------------------------

_DESCRIPTION = (
    "FL Studio's plugins: list them, and install free open-source ones.\n"
    "- installed: what FL Studio lists and the plugin files in its folders.\n"
    "- search: the Open Audio Stack registry (synths and effects with their source "
    "published: Surge XT, Dexed, Helm ...) by `query` words. Each result has a name to "
    "install.\n"
    "- install: one plugin by `name`. Its zip is downloaded, checked against the "
    "registry's size and SHA-256, and its VST3/CLAP files copied where FL Studio looks. "
    "The person is asked each time. Afterwards they run Options > Manage plugins > Find "
    "installed plugins in FL Studio. Plugins outside the registry, and ones that come as "
    "an installer, are the person's to install: give them the page.\n"
    "- remove: a plugin this tool installed, to the trash."
)


class FlPluginsTool:
    def __init__(
        self,
        *,
        find: Callable[[], fl_install.Install | None] = fl_install.find,
        registry: Registry | None = None,
        fetch_url: Fetch = fetch,
        download_url: Download = download,
        manifest: Path | None = None,
        trash: Callable[[Path], Any] | None = None,
    ) -> None:
        #: Injected so a test reaches no network and no real install.
        self._find = find
        self.registry = registry or Registry(fetch_url)
        self._download = download_url
        self._manifest = manifest
        self._trash = trash
        self.spec = ToolSpec(
            name="fl_plugins",
            provenance=Provenance(
                reproducibility=Reproducibility.MUTABLE,
                retention=Retention.EVIDENCE,
                shape=PayloadShape.COMPACT,
            ),
            description=_DESCRIPTION,
            parameters=parameters(
                {
                    "action": {"type": "string", "enum": list(_ACTIONS)},
                    "query": {
                        "type": "string",
                        "description": "search: words of what the plugin is or is called.",
                    },
                    "name": {
                        "type": "string",
                        "description": "install, remove: the plugin's name from a search.",
                    },
                },
                required=("action",),
            ),
            aliases={"name": ("plugin", "package", "slug"), "query": ("search", "words")},
            budget_tokens=1500,
            mutates=True,
            summary="list FL Studio's plugins; install open-source ones from a registry",
        )

    def describe(self, arguments: Mapping[str, Any]) -> str:
        return describe(arguments, self.registry, self._find, self._manifest)

    def run(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        action = str(arguments.get("action") or "").strip().lower()
        if action not in _ACTIONS:
            return ToolResult.error(
                f"`action` must be one of: {', '.join(_ACTIONS)}.", "invalid_arguments"
            )
        found = self._find()
        if found is None:
            return ToolResult.error(fl_install.MISSING, "no_flstudio")
        name = str(arguments.get("name") or "").strip()
        query = str(arguments.get("query") or "").strip()
        try:
            if action == "installed":
                return ToolResult(content=listed(found, manifest=self._manifest))
            if action == "search":
                return ToolResult(content=self._search(query or name, found))
            if not name and query:
                name = query
            if not name:
                return ToolResult.error(
                    f"`name` is the plugin to {action}, as a search shows it.",
                    "invalid_arguments",
                )
            if action == "remove":
                skipped: list[Path] = []
                changed: list[Path] = []
                slug, gone = remove_package(
                    found, name, manifest=self._manifest, trash=self._trash, skipped=skipped,
                    changed=changed,
                )
                what = ", ".join(str(path) for path in gone) or (
                    "none of its files was moved" if skipped or changed
                    else "its files were already gone"
                )
                in_trash = " What was there is in the trash." if gone else ""
                note = ""
                if skipped:
                    note = (
                        " The record also named paths that were not touched, because they "
                        "are outside FL Studio's plugin folders or another plugin's record "
                        "names them too: " + ", ".join(_shown(str(path)) for path in skipped)
                        + "."
                    )
                if changed:
                    note += (
                        " These changed after this tool installed them (the person or "
                        "another program wrote to them), so they were left in place: "
                        + ", ".join(_shown(str(path)) for path in changed) + "."
                    )
                return ToolResult(
                    content=(
                        f"Removed {slug}: {what}.{in_trash} FL Studio "
                        f"drops it from its list at its next plugin scan.{note}"
                    ),
                    files_touched=tuple(str(path) for path in gone),
                )
            package = self.registry.find(name)
            reached: list[str] = []
            placed = install_package(
                found, package, download_url=self._download, cancel=context.cancel,
                manifest=self._manifest, trash=self._trash, reached=reached,
            )
        except PluginError as exc:
            return ToolResult.error(str(exc), "plugin_error")
        licence = package.license or "licence not stated"
        picked = pick(package, registry_system(found))
        source = _source(picked.url if picked else "", reached)
        return ToolResult(
            content=(
                f"Installed {package.name} {package.version} ({licence}): "
                f"{', '.join(str(path) for path in placed)}. {source} "
                "Its download matched the registry's size and SHA-256. FL Studio does not "
                "list it yet: tell the person to run Options > Manage plugins > Find "
                "installed plugins, then it is in the plugin picker."
                + (f" {self.registry.note}" if self.registry.note else "")
            ),
            metadata={"plugin": package.slug, "version": package.version},
            files_touched=tuple(str(path) for path in placed),
        )

    def _search(self, query: str, found: fl_install.Install) -> str:
        system = registry_system(found)
        matches = self.registry.search(query, system)
        if not matches:
            return (
                f"The registry has no plugin matching `{query}` for this system. It holds "
                "open-source plugins only; try one word (synth, reverb, compressor), or "
                "give the person the page of the plugin they want."
            )
        lines = [NOTE, f"{len(matches)} plugins match `{query}`:" if query else
                 f"{len(matches)} plugins can be installed. Some:"]
        for package in matches[:_SHOWN]:
            file = pick(package, system)
            if file is None:
                how = "installer only: the person installs it"
            else:
                formats = ", ".join(part for part in file.contains if part in _FORMAT_NAMES)
                how = f"{formats}, {_megabytes(file.size)}"
            about = one_line(package.description.strip().split("\n")[0], ABOUT)
            lines.append(
                f"- {package.slug}: {package.name} {package.version}, {package.kind}, "
                f"{package.license or 'licence not stated'}, {how}. {about}"
            )
        if len(matches) > _SHOWN:
            lines.append(f"... and {len(matches) - _SHOWN} more: add a word to narrow it.")
        if self.registry.note:
            lines.append(self.registry.note)
        return "\n".join(lines)
