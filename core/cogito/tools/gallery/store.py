"""A project's gallery: the pages the model published, under ``<project>/.cogito/pages/``.

::

    <id>/page.json   the page's record, replaced atomically
    <id>/.lock       taken for every write to the page
    <id>/v<n>/...    a version: written once under a temporary name, then renamed

Only this module writes here (the guard refuses `write` and `edit` under ``.cogito/``). It
also serves what it wrote, and trusts nothing on disk for that: a file is answered only
when that version's record lists it, the walk to it meets no link, and it is a regular
file with one link and the recorded size (and, when its bytes are read, the recorded
digest). The limits are Claude Code's rendered-page caps (theirs,
code.claude.com/docs/en/artifacts.md, read 2026-12-01).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cogito import oslocks
from cogito.config import paths
from cogito.errors import CogitoError
from cogito.guard.trash import TrashError, trash

from . import refs

ID = re.compile(r"^[a-z0-9]{10}$")
_ID_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
MAX_FILES = 64
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_VERSION_BYTES = 16 * 1024 * 1024
KEEP_VERSIONS = 100
#: A record holds at most 100 versions of 64 files; anything larger was not written here.
_MAX_RECORD_BYTES = 8 * 1024 * 1024
_SHA = re.compile(r"^[0-9a-f]{64}$")
_TYPE = re.compile(r"^[\x21-\x7e][\x20-\x7e]{0,199}$")

#: Content types by extension: fixed here so a page is served the same on every machine.
_TYPES = {
    "html": "text/html; charset=utf-8", "htm": "text/html; charset=utf-8",
    "css": "text/css; charset=utf-8", "js": "text/javascript; charset=utf-8",
    "mjs": "text/javascript; charset=utf-8", "json": "application/json",
    "map": "application/json", "txt": "text/plain; charset=utf-8",
    "csv": "text/csv; charset=utf-8", "md": "text/markdown; charset=utf-8",
    "xml": "application/xml", "svg": "image/svg+xml", "png": "image/png",
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp",
    "avif": "image/avif", "ico": "image/x-icon", "bmp": "image/bmp",
    "woff": "font/woff", "woff2": "font/woff2", "ttf": "font/ttf", "otf": "font/otf",
    "mp3": "audio/mpeg", "ogg": "audio/ogg", "oga": "audio/ogg", "wav": "audio/wav",
    "flac": "audio/flac", "m4a": "audio/mp4", "mp4": "video/mp4", "webm": "video/webm",
    "ogv": "video/ogg", "vtt": "text/vtt; charset=utf-8", "wasm": "application/wasm",
    "pdf": "application/pdf", "glb": "model/gltf-binary", "gltf": "model/gltf+json",
}


class GalleryError(CogitoError):
    """A write the store refused. ``code`` is the tool's error kind."""

    kind = "gallery"

    def __init__(self, message: str, code: str = "bad_arguments") -> None:
        super().__init__(message)
        self.code = code


def content_type(path: str) -> str:
    _, dot, extension = path.rpartition(".")
    return _TYPES.get(extension.lower(), "application/octet-stream") if dot else (
        "application/octet-stream"
    )


def valid_id(page_id: object) -> bool:
    return isinstance(page_id, str) and bool(ID.match(page_id))


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True, slots=True)
class NewFile:
    path: str
    data: bytes


@dataclass(frozen=True, slots=True)
class Published:
    record: dict[str, Any]
    version: int
    new_page: bool
    unchanged: bool


@dataclass(frozen=True, slots=True)
class PageFile:
    path: str
    type: str
    sha256: str
    size: int
    #: None when only the headers were asked for (HEAD, or a 304).
    data: bytes | None


def _valid_version(version: Any, previous: int) -> bool:
    if not isinstance(version, dict):
        return False
    n = version.get("n")
    files = version.get("files")
    if not isinstance(n, int) or isinstance(n, bool) or n <= previous:
        return False
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        return False
    seen: set[str] = set()
    total = 0
    for item in files:
        if not isinstance(item, dict):
            return False
        path, size, digest, kind = (
            item.get("path"), item.get("bytes"), item.get("sha256"), item.get("type")
        )
        if not isinstance(path, str) or not refs.is_published_path(path) or path in seen:
            return False
        if not isinstance(size, int) or isinstance(size, bool) or not 0 <= size <= MAX_FILE_BYTES:
            return False
        if not isinstance(digest, str) or not _SHA.match(digest):
            return False
        if not isinstance(kind, str) or not _TYPE.match(kind):
            return False
        seen.add(path)
        total += size
    if version.get("entry") not in seen or version.get("bytes") != total:
        return False
    return all(isinstance(version.get(key), str) for key in ("created", "session", "base"))


def _valid_record(record: Any, page_id: str) -> bool:
    if not isinstance(record, dict) or record.get("id") != page_id:
        return False
    if not isinstance(record.get("title"), str) or record.get("kind") not in ("html", "svg"):
        return False
    if not isinstance(record.get("created"), str) or not isinstance(record.get("updated"), str):
        return False
    versions = record.get("versions")
    if not isinstance(versions, list) or not 1 <= len(versions) <= KEEP_VERSIONS:
        return False
    previous = 0
    for version in versions:
        if not _valid_version(version, previous):
            return False
        previous = version["n"]
    return True


def _is_plain_dir(path: Path) -> bool:
    try:
        status = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(status.st_mode)


_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
_WALK_BY_FD = os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY")


class PageStore:
    """One project's gallery. Holds nothing but its folder and a small record cache, so any
    number of them may point at the same project."""

    def __init__(self, project_root: Path, *, clock: Callable[[], str] | None = None) -> None:
        self.project_root = Path(project_root)
        self.root = paths.pages_dir(self.project_root)
        self._clock = clock or _now
        self._records: dict[str, tuple[tuple[int, int, int], dict[str, Any]]] = {}

    # -- reading -------------------------------------------------------------------------

    def _open(self, parts: list[str], *, directory: bool = False) -> int:
        """An open descriptor for ``<project>/<parts>``, where no part is a link. Raises
        OSError otherwise. Walked by descriptor where the platform allows, so nothing can
        be swapped between the check and the open."""
        if not _WALK_BY_FD:
            path = self.project_root
            for part in parts[:-1]:
                path = path / part
                if not _is_plain_dir(path):
                    raise OSError(f"{path} is not a folder")
            path = path / parts[-1]
            if os.path.islink(path):
                raise OSError(f"{path} is a link")
            return os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        current = os.open(self.project_root, _DIR_FLAGS & ~getattr(os, "O_NOFOLLOW", 0))
        try:
            for index, part in enumerate(parts):
                last = index == len(parts) - 1
                flags = _FILE_FLAGS if last and not directory else _DIR_FLAGS
                following = os.open(part, flags, dir_fd=current)
                os.close(current)
                current = following
        except BaseException:
            os.close(current)
            raise
        return current

    def _rel(self, *parts: str) -> list[str]:
        return [paths.PROJECT_DIRNAME, self.root.name, *parts]

    def record(self, page_id: str) -> dict[str, Any] | None:
        """The page's record as written, or None for a page that is not there or whose
        record is not one this store wrote."""
        if not valid_id(page_id):
            return None
        try:
            descriptor = self._open(self._rel(page_id, "page.json"))
        except OSError:
            return None
        with os.fdopen(descriptor, "rb") as handle:
            status = os.fstat(handle.fileno())
            if not stat.S_ISREG(status.st_mode) or status.st_size > _MAX_RECORD_BYTES:
                return None
            key = (status.st_ino, status.st_size, status.st_mtime_ns)
            cached = self._records.get(page_id)
            if cached is not None and cached[0] == key:
                return cached[1]
            try:
                record = json.loads(handle.read(_MAX_RECORD_BYTES + 1))
            except Exception:  # deep nesting raises RecursionError; any failure is no record
                return None
        if not _valid_record(record, page_id):
            return None
        self._records[page_id] = (key, record)
        return record

    def ids(self) -> list[str]:
        try:
            if _WALK_BY_FD:
                descriptor = self._open(self._rel(), directory=True)
                try:
                    names = os.listdir(descriptor)
                finally:
                    os.close(descriptor)
            elif _is_plain_dir(self.root.parent) and _is_plain_dir(self.root):
                names = os.listdir(self.root)
            else:
                return []
        except OSError:
            return []
        return sorted(name for name in names if ID.match(name))

    def records(self) -> list[dict[str, Any]]:
        """Every page's record, newest ``updated`` first."""
        found = [record for page_id in self.ids() if (record := self.record(page_id))]
        found.sort(key=lambda record: (record["updated"], record["created"], record["id"]))
        found.reverse()
        return found

    @staticmethod
    def version(record: dict[str, Any], n: int | None) -> dict[str, Any] | None:
        """Version ``n`` of the record, or its latest for None."""
        if n is None:
            return record["versions"][-1]
        return next((v for v in record["versions"] if v["n"] == n), None)

    def _read(
        self, page_id: str, version: dict[str, Any], item: dict[str, Any], *, body: bool
    ) -> bytes | None:
        """A recorded file's bytes (b"" when ``body`` is false), or None when what is on
        disk is not what was recorded."""
        parts = self._rel(page_id, f"v{version['n']}", *item["path"].split("/"))
        try:
            descriptor = self._open(parts)
        except OSError:
            return None
        with os.fdopen(descriptor, "rb") as handle:
            status = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(status.st_mode)
                or status.st_nlink != 1
                or status.st_size != item["bytes"]
            ):
                return None
            folder = os.path.realpath(self.project_root.joinpath(*parts[:4]))
            real = os.path.realpath(self.project_root.joinpath(*parts))
            if os.path.commonpath([folder, real]) != folder or real == folder:
                return None
            if not body:
                return b""
            data = handle.read(item["bytes"] + 1)
        if len(data) != item["bytes"] or hashlib.sha256(data).hexdigest() != item["sha256"]:
            return None
        return data

    def read(self, page_id: str, n: int | None, path: str | None = None) -> bytes | None:
        """A file of version ``n`` (the latest for None), the entry when ``path`` is None."""
        record = self.record(page_id)
        if record is None:
            return None
        version = self.version(record, n)
        if version is None:
            return None
        path = version["entry"] if path is None else path
        item = next((f for f in version["files"] if f["path"] == path), None)
        return None if item is None else self._read(page_id, version, item, body=True)

    def serve(
        self, page_id: str, n: int | None, path: str | None, *, body: bool = True
    ) -> PageFile | None:
        """What a route answers for a file of a version, or None for a 404."""
        record = self.record(page_id)
        if record is None:
            return None
        version = self.version(record, n)
        if version is None:
            return None
        if path is None or path == "":
            path = version["entry"]
        if not refs.is_published_path(path):
            return None
        item = next((f for f in version["files"] if f["path"] == path), None)
        if item is None:
            return None
        data = self._read(page_id, version, item, body=body)
        if data is None:
            return None
        return PageFile(
            path=path, type=item["type"], sha256=item["sha256"], size=item["bytes"],
            data=data if body else None,
        )

    # -- what the window lists -------------------------------------------------------------

    @staticmethod
    def summary(record: dict[str, Any]) -> dict[str, Any]:
        latest = record["versions"][-1]
        return {
            "id": record["id"],
            "title": record["title"],
            "kind": record["kind"],
            "version": latest["n"],
            "versions": len(record["versions"]),
            "created": record["created"],
            "updated": record["updated"],
            "bytes": latest["bytes"],
            "files": len(latest["files"]),
        }

    def summaries(self) -> list[dict[str, Any]]:
        return [self.summary(record) for record in self.records()]

    def detail(self, page_id: str) -> dict[str, Any] | None:
        record = self.record(page_id)
        if record is None:
            return None
        return {
            "id": record["id"],
            "title": record["title"],
            "kind": record["kind"],
            "created": record["created"],
            "updated": record["updated"],
            "versions": [
                {
                    "n": version["n"],
                    "created": version["created"],
                    "entry": version["entry"],
                    "bytes": version["bytes"],
                    "files": [
                        {"path": f["path"], "bytes": f["bytes"], "type": f["type"]}
                        for f in version["files"]
                    ],
                }
                for version in record["versions"]
            ],
        }

    def export(self, page_id: str, n: int | None = None) -> tuple[str, bytes] | None:
        """One self-contained HTML document for version ``n`` and its file name."""
        from . import inline

        record = self.record(page_id)
        if record is None:
            return None
        version = self.version(record, n)
        if version is None:
            return None
        files = {item["path"]: item for item in version["files"]}

        def read(path: str) -> bytes | None:
            item = files.get(path)
            return None if item is None else self._read(page_id, version, item, body=True)

        if read(version["entry"]) is None:
            return None
        document = inline.export(record["kind"], record["title"], version, read)
        return inline.filename(record["title"], page_id), document

    # -- writing ---------------------------------------------------------------------------

    def _pages(self) -> Path:
        # Pages are served only through plain folders (`_open`), so none is written past a
        # link either.
        project_dir = paths.project_dir(self.project_root)
        if os.path.lexists(project_dir) and not _is_plain_dir(project_dir):
            raise GalleryError(f"{project_dir} is not a folder", "bad_path")
        paths.ensure_project_dir(self.project_root)
        if os.path.lexists(self.root) and not _is_plain_dir(self.root):
            raise GalleryError(f"{self.root} is not a folder", "bad_path")
        paths.ensure(self.root)
        return self.root

    @contextlib.contextmanager
    def _locked(self, folder: Path) -> Iterator[None]:
        descriptor = os.open(
            folder / ".lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600
        )
        with os.fdopen(descriptor, "r+b") as handle:
            oslocks.lock(handle)
            try:
                yield
            finally:
                oslocks.unlock(handle)

    def _new_folder(self) -> tuple[str, Path]:
        pages = self._pages()
        for _ in range(64):
            page_id = "".join(secrets.choice(_ID_ALPHABET) for _ in range(10))
            try:
                os.mkdir(pages / page_id)
            except FileExistsError:
                continue
            return page_id, pages / page_id
        raise GalleryError("could not choose a page id", "bad_path")

    def publish(
        self,
        page_id: str | None,
        *,
        title: str,
        kind: str,
        entry: str,
        base: str,
        files: list[NewFile],
        session: str,
        keep_title: bool = False,
    ) -> Published:
        """Write a version of page ``page_id`` (a new page for None). The same files as the
        latest version add none (``unchanged``). ``keep_title`` keeps the page's title when
        ``title`` is empty."""
        names = [item.path for item in files]
        if not files or entry not in names or len(set(names)) != len(names):
            raise GalleryError("a page needs its entry file, each file once")
        if len(files) > MAX_FILES:
            raise GalleryError(
                f"A page holds at most {MAX_FILES} files; this one would have {len(files)}.",
                "too_many_files",
            )
        total = 0
        for item in files:
            if not refs.is_published_path(item.path):
                raise GalleryError(f"{item.path!r} cannot be published as a file name", "bad_path")
            if len(item.data) > MAX_FILE_BYTES:
                raise GalleryError(
                    f"{item.path} is {len(item.data)} bytes; a file may be at most 16 MiB.",
                    "too_large",
                )
            total += len(item.data)
        if total > MAX_VERSION_BYTES:
            raise GalleryError(
                f"The page's files add up to {total} bytes; a version may be at most 16 MiB.",
                "too_large",
            )
        if page_id is None:
            page_id, folder = self._new_folder()
            new_page = True
        else:
            if not valid_id(page_id):
                raise GalleryError(f"no page {page_id}", "unknown_page")
            folder = self._pages() / page_id
            if not _is_plain_dir(folder):
                raise GalleryError(f"no page {page_id}", "unknown_page")
            new_page = False
        listed = [
            {
                "path": item.path,
                "bytes": len(item.data),
                "sha256": hashlib.sha256(item.data).hexdigest(),
                "type": content_type(item.path),
            }
            for item in files
        ]
        with self._locked(folder):
            self._clean(folder)
            current = None if new_page else self.record(page_id)
            if not new_page and current is None:
                raise GalleryError(f"no page {page_id}", "unknown_page")
            if current is not None:
                latest = current["versions"][-1]
                same = {(f["path"], f["sha256"]) for f in latest["files"]}
                if same == {(f["path"], f["sha256"]) for f in listed} and latest["entry"] == entry:
                    return Published(current, latest["n"], new_page=False, unchanged=True)
            now = self._clock()
            n = current["versions"][-1]["n"] + 1 if current is not None else 1
            self._write_version(folder, n, files)
            version = {
                "n": n, "created": now, "session": session, "entry": entry, "base": base,
                "bytes": total, "files": listed,
            }
            versions = [*(current["versions"] if current is not None else []), version]
            dropped = versions[:-KEEP_VERSIONS]
            versions = versions[-KEEP_VERSIONS:]
            if not title and keep_title and current is not None:
                title = current["title"]
            record = {
                "id": page_id,
                "title": title,
                "kind": kind,
                "created": current["created"] if current is not None else now,
                "updated": now,
                "versions": versions,
            }
            self._write_record(folder, record)
            for old in dropped:
                self._remove_tree(folder / f"v{old['n']}")
        return Published(record, n, new_page=new_page, unchanged=False)

    def rename(self, page_id: str, title: str) -> dict[str, Any]:
        """Give the page a new title without a new version; its record is replaced as a
        publish replaces it, under the page's lock."""
        if not valid_id(page_id):
            raise GalleryError(f"no page {page_id}", "unknown_page")
        folder = self._pages() / page_id
        if not _is_plain_dir(folder):
            raise GalleryError(f"no page {page_id}", "unknown_page")
        with self._locked(folder):
            current = self.record(page_id)
            if current is None:
                raise GalleryError(f"no page {page_id}", "unknown_page")
            if current["title"] == title:
                return current
            record = {**current, "title": title, "updated": self._clock()}
            self._write_record(folder, record)
        return record

    def _clean(self, folder: Path) -> None:
        """Remove what an interrupted write left: temporary versions and records."""
        try:
            names = os.listdir(folder)
        except OSError:
            return
        for name in names:
            if name.startswith(".v") and ".tmp-" in name:
                self._remove_tree(folder / name)
            elif name.startswith(".page.json.tmp-"):
                with contextlib.suppress(OSError):
                    os.unlink(folder / name)

    @staticmethod
    def _remove_tree(path: Path) -> None:
        try:
            status = os.lstat(path)
        except OSError:
            return
        with contextlib.suppress(OSError):
            if stat.S_ISDIR(status.st_mode):
                shutil.rmtree(path)
            else:
                os.unlink(path)

    def _write_version(self, folder: Path, n: int, files: list[NewFile]) -> None:
        final = folder / f"v{n}"
        if os.path.lexists(final):
            # Left by a write that stopped before its record: it was never served.
            self._remove_tree(final)
        scratch = Path(tempfile.mkdtemp(prefix=f".v{n}.tmp-", dir=folder))
        try:
            for item in files:
                target = scratch.joinpath(*item.path.split("/"))
                paths.ensure(target.parent)
                descriptor = os.open(
                    target,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                    | getattr(os, "O_BINARY", 0),
                    0o644,
                )
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(item.data)
            os.rename(scratch, final)
        except BaseException:
            self._remove_tree(scratch)
            raise

    def _write_record(self, folder: Path, record: dict[str, Any]) -> None:
        descriptor, temporary = tempfile.mkstemp(prefix=".page.json.tmp-", dir=folder)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(record, handle, ensure_ascii=False, indent=1)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, folder / "page.json")
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise
        self._records.pop(record["id"], None)

    def delete(self, page_id: str) -> bool | None:
        """Move the page's folder to the system trash. None for no such page, False when
        the trash refused (and nothing was deleted)."""
        if not valid_id(page_id):
            return None
        folder = self.root / page_id
        if not _is_plain_dir(self.root) or not _is_plain_dir(folder):
            return None
        try:
            # Wait for a write in progress; the lock file goes with the folder.
            with self._locked(folder):
                pass
        except OSError:
            return False
        try:
            trash(folder, project_root=self.project_root)
        except (TrashError, OSError):
            return False
        self._records.pop(page_id, None)
        return True
