"""`artifact`: pages the model publishes into the project's gallery (APP-ONLY).

A page is an HTML document, with the CSS, scripts and images it references, or an SVG.
The person opens it in the app's «Artefactos» tab, in a view of its own that never sees
the app's renderer or the core's token, and may share it on the local network or export
it as one file. Claude Code's artifacts are the model (code.claude.com/docs/en/artifacts.md,
read 2026-12-01): a complete page, CDN scripts from a short list, a new version on every
publish, private until the person shares it.

The result never echoes the page; it names the page, its version and what was left out,
so the model can fix a blocked script or a missing image. The page's file and every file
named in `files` must be inside the project (`outside_project` otherwise), so a page never
sweeps up a folder from elsewhere on disk.
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from cogito.provider.base import PayloadShape, Provenance, Reproducibility, Retention, ToolSpec
from cogito.tools.base import ToolContext, ToolResult, parameters
from cogito.tools.project_files import resolve_path

from . import refs
from .store import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_VERSION_BYTES,
    GalleryError,
    NewFile,
    PageStore,
    valid_id,
)

log = logging.getLogger(__name__)

_DESCRIPTION = (
    "Publish a page the person opens in the app's Artefactos tab: an HTML document (with "
    "its CSS, JS and images) or an SVG. Use it for something to look at or use, such as a "
    "report, a chart, a diagram or a small app, not for code that belongs in the project. "
    "Send a complete page with its own styles. Scripts may load only from "
    "cdnjs.cloudflare.com, cdn.jsdelivr.net, unpkg.com, cdn.tailwindcss.com or "
    "code.jquery.com, fonts from Google Fonts; put everything else inline or in files "
    "published with the page. To change a page, pass its id with new content, or with "
    "edits for small changes; every publish is a new version. It stays on this computer "
    "unless the person shares it. Pages shared over the internet are shown without "
    "JavaScript unless the person allows it, so charts drawn with HTML, CSS and inline SVG "
    "work everywhere."
)
ACTIONS = ("publish", "list", "read")
_EDIT_OLD = ("old", "old_string", "old_str", "find", "search", "before")
_EDIT_NEW = ("new", "new_string", "new_str", "replace", "replacement", "after")
_HIDDEN_PARTS = frozenset({".cogito", ".git"})
_MAX_NOTES = 10
_HIDDEN = "{} is inside .cogito or .git, which is never published."
#: What a link (``<a>``/``<area>``) may bring into a page: what a browser shows as a page
#: or media. Anything else a link names is left where it is.
_LINKED = frozenset({
    "html", "htm", "svg", "png", "jpg", "jpeg", "gif", "webp", "avif", "ico", "pdf", "mp3",
    "ogg", "wav", "mp4", "webm", "csv", "txt", "json",
})
_ROOTED = (
    'Note: {} starts with "/", which works in the app but breaks on a shared link; write it '
    "as a relative path."
)


def _size(count: int) -> str:
    return f"{max(1, round(count / 1000)) if count else 0} KB"


def _when(stamp: str) -> str:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone().strftime(
            "%Y-%m-%d %H:%M"
        )
    except ValueError:
        return stamp


class _Failure(Exception):
    def __init__(self, message: str, kind: str) -> None:
        super().__init__(message)
        self.kind = kind


def _linkable(rel: str) -> bool:
    _, dot, extension = rel.rpartition(".")
    return bool(dot) and extension.lower() in _LINKED


def _real(path: Path) -> Path | None:
    try:
        return path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None


def _outside_project(raw: str, project_root: Path) -> _Failure:
    return _Failure(
        f"{raw} is outside the project ({project_root}); copy it into the project or send "
        "its text as `content`.",
        "outside_project",
    )


class _Gather:
    """The files of one version: the entry, what it references on disk (recursively, within
    the caps), and the files named explicitly. Nothing is read from outside the project."""

    def __init__(self, base: Path | None, project_root: Path) -> None:
        self.base = Path(os.path.normpath(base)) if base is not None else None
        self.real_base = _real(self.base) if self.base is not None else None
        self.project_root = Path(os.path.normpath(project_root))
        self.real_project = _real(self.project_root)
        self.files: dict[str, bytes] = {}
        self.notes: list[str] = []
        self._noted: set[str] = set()
        #: Files to scan for references. Optional references (links, a script's imports)
        #: wait in ``_pending``, and the files they bring in in ``_later``, until every
        #: required file is in, so they never take a required file's place under the caps.
        self._queue: list[str] = []
        self._later: list[str] = []
        self._pending: list[tuple[refs.Reference, str | None, bool]] = []
        self._rooted_noted = False
        self.total = 0

    def in_project(self, path: Path) -> bool:
        """Whether ``path`` (absolute, normalized) is inside the project, links followed."""
        real = _real(path)
        if real is not None:
            return self.real_project is not None and real.is_relative_to(self.real_project)
        return path.is_relative_to(self.project_root)

    def note(self, text: str) -> None:
        if text not in self._noted:
            self._noted.add(text)
            self.notes.append(text)

    def fits(self, size: int) -> bool:
        return (
            len(self.files) < MAX_FILES
            and size <= MAX_FILE_BYTES
            and self.total + size <= MAX_VERSION_BYTES
        )

    def add(self, path: str, data: bytes, *, scan: bool = True, soft: bool = False) -> None:
        if len(self.files) >= MAX_FILES:
            raise _Failure(
                f"A page holds at most {MAX_FILES} files, and this one references more. "
                "Inline the small ones or publish fewer files.",
                "too_many_files",
            )
        if len(data) > MAX_FILE_BYTES:
            raise _Failure(
                f"{path} is {_size(len(data))}; a file may be at most 16 MiB. Make it smaller "
                "or leave it out.",
                "too_large",
            )
        if self.total + len(data) > MAX_VERSION_BYTES:
            raise _Failure(
                "The page and its files come to more than 16 MiB. Make the images smaller or "
                "leave some out.",
                "too_large",
            )
        self.files[path] = data
        self.total += len(data)
        if scan and refs.text_kind(path):
            (self._later if soft else self._queue).append(path)

    def read(self, rel: str) -> bytes | str | None:
        """A file under the base: its bytes, ``"outside"`` when it leads out of the base or
        into ``.cogito``/``.git``, ``"folder"`` for a folder, or None when it is missing."""
        if self.base is None or self.real_base is None:
            return None
        try:
            real = (self.base / rel).resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if not real.is_relative_to(self.real_base):
            return "outside"
        if self.real_project is None or not real.is_relative_to(self.real_project):
            return "outside"
        if _HIDDEN_PARTS & set(real.relative_to(self.real_base).parts):
            return "outside"
        try:
            descriptor = os.open(
                real, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            )
        except IsADirectoryError:
            return "folder"
        except OSError:
            return None
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode):
            os.close(descriptor)
            return "folder" if stat.S_ISDIR(status.st_mode) else None
        with os.fdopen(descriptor, "rb") as handle:
            if status.st_size > MAX_FILE_BYTES:
                raise _Failure(
                    f"{rel} is {_size(status.st_size)}; a file may be at most 16 MiB.", "too_large"
                )
            return handle.read(MAX_FILE_BYTES + 1)

    def references(self, referrer: str, text: str, kind: str, *, soft: bool = False) -> None:
        """Publish what ``text`` references. ``soft`` for a file reached by an optional
        reference: what it needs is left out with a note when a cap would be passed."""
        found = refs.scan(text, kind)
        named: list[tuple[refs.Reference, str | None, bool]] = []
        for reference in found.local:
            target = refs.local_target(reference.raw)
            if target is not None:
                origin = "" if reference.document else referrer
                named.append((reference, refs.join(origin, target), False))
        for reference in found.rooted:
            named.append((reference, refs.rooted_target(reference.raw), True))
        for reference, rel, rooted in named:
            if reference.optional and not soft:
                self._pending.append((reference, rel, rooted))
            else:
                self._take(reference, rel, soft, rooted)
        for url, use in found.external:
            note = refs.blocked_note(url, use)
            if note:
                self.note(note)

    def _take(
        self, reference: refs.Reference, rel: str | None, soft: bool, rooted: bool
    ) -> None:
        held = self._follow(reference, rel, soft)
        if rooted and (held or not reference.optional) and not self._rooted_noted:
            self._rooted_noted = True
            self.note(_ROOTED.format(refs.clean_title(reference.raw)[:200]))

    def _follow(self, reference: refs.Reference, rel: str | None, soft: bool) -> bool:
        """Publish the file ``reference`` names at ``rel``; True when the page holds it."""
        # A link is never noted; a script's reference only when its file is missing.
        link = reference.optional and not reference.script
        if rel is None or _HIDDEN_PARTS & set(rel.split("/")):
            if not link:
                self.note(
                    f"Note: {reference.raw} is outside the page's folder, so it is not "
                    "published."
                )
            return False
        if rel in self.files:
            return True
        if link and not _linkable(rel):
            return False
        if not refs.is_published_path(rel):
            if not link:
                self.note(
                    f"Note: {rel} cannot be published under that name (letters, digits "
                    "and ._-~ ()+, only, not starting with a dot)."
                )
            return False
        soft = soft or reference.optional
        try:
            data = self.read(rel)
        except _Failure:
            if not soft:
                raise
            self._left_out(rel)
            return False
        if isinstance(data, bytes):
            if soft and not self.fits(len(data)):
                self._left_out(rel)
                return False
            self.add(rel, data, soft=soft)
            return True
        if not link:
            if data == "outside":
                self.note(f"Note: {rel} leads outside the page's folder, so it is not published.")
            else:
                self.note(f"Note: {rel} was not found, so it is not published.")
        return False

    def _left_out(self, rel: str) -> None:
        self.note(
            f"Note: {rel} was left out: the page would pass its limits ({MAX_FILES} files, "
            "16 MiB in all)."
        )

    def drain(self, *, optional: bool = False) -> None:
        """Scan what was added for its references; with ``optional``, also what optional
        references brought in, once every required file is in."""
        while True:
            if self._queue:
                path, soft = self._queue.pop(0), False
            elif optional and self._pending:
                reference, rel, rooted = self._pending.pop(0)
                self._take(reference, rel, True, rooted)
                continue
            elif optional and self._later:
                path, soft = self._later.pop(0), True
            else:
                return
            kind = refs.text_kind(path)
            if kind:
                text = self.files[path].decode("utf-8", "replace")
                self.references(path, text, kind, soft=soft)

    def explicit(self, raw: str) -> None:
        if self.base is None or self.real_base is None:
            raise _Failure("There is no folder to publish files from.", "not_found")
        candidate = Path(os.path.expanduser(raw.strip()))
        if not candidate.is_absolute():
            candidate = self.base / candidate
        candidate = Path(os.path.normpath(candidate))
        if not self.in_project(candidate):
            raise _outside_project(raw, self.project_root)
        rel_path: Path | None = None
        if candidate.is_relative_to(self.base):
            rel_path = candidate.relative_to(self.base)
        else:
            try:
                real = candidate.resolve(strict=True)
            except (OSError, RuntimeError):
                real = None
            if real is not None and real.is_relative_to(self.real_base):
                rel_path = real.relative_to(self.real_base)
        if rel_path is None or not rel_path.parts:
            raise _Failure(
                f"{raw} is outside the page's folder ({self.base}); files are published at "
                "their path inside it. Move or copy it there first.",
                "outside_base",
            )
        rel = rel_path.as_posix()
        if _HIDDEN_PARTS & set(rel_path.parts):
            raise _Failure(_HIDDEN.format(raw), "outside_base")
        if not refs.is_published_path(rel):
            raise _Failure(
                f"{rel} cannot be published under that name: letters, digits and ._-~ ()+, "
                "only, at most 8 folders deep, no part starting with a dot. Rename it.",
                "bad_path",
            )
        if rel in self.files:
            return
        data = self.read(rel)
        if data == "folder":
            raise _Failure(f"{rel} is a folder; name the files in it.", "bad_path")
        if data == "outside":
            raise _Failure(f"{rel} leads outside the page's folder.", "outside_base")
        if data is None:
            raise _Failure(f"{rel} was not found under {self.base}.", "not_found")
        self.add(rel, data)

    def finished_notes(self) -> list[str]:
        if len(self.notes) <= _MAX_NOTES:
            return self.notes
        left = len(self.notes) - _MAX_NOTES
        return [*self.notes[:_MAX_NOTES], f"Note: {left} more like these were left out."]


def _strings(value: Any) -> list[str] | None:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return [item for item in value if item.strip()]
    return None


def _edits(value: Any) -> list[tuple[str, str]] | None:
    if isinstance(value, Mapping):
        value = [value]
    if not isinstance(value, list):
        return None
    edits = []
    for item in value:
        if not isinstance(item, Mapping):
            return None
        old = next((item[key] for key in _EDIT_OLD if key in item), None)
        new = next((item[key] for key in _EDIT_NEW if key in item), None)
        if not isinstance(old, str) or not old or not isinstance(new, str):
            return None
        edits.append((old, new))
    return edits


def _version_number(value: Any) -> int | None | str:
    """An int, None for none given, or ``"bad"``."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return "bad"
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("vV").isdigit():
        return int(value.strip().lstrip("vV"))
    return "bad"


class ArtifactTool:
    def __init__(
        self, store: PageStore, on_published: Callable[[dict[str, Any]], Any] | None = None
    ) -> None:
        self.store = store
        self._on_published = on_published
        self.spec = ToolSpec(
            name="artifact",
            description=_DESCRIPTION,
            parameters=parameters(
                {
                    "action": {"type": "string", "enum": list(ACTIONS)},
                    "content": {
                        "type": "string",
                        "description": "The whole page: an HTML document or fragment, or an SVG.",
                    },
                    "path": {
                        "type": "string",
                        "description": (
                            "An .html or .svg file to publish, with the files it references."
                        ),
                    },
                    "files": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "More files to publish with the page.",
                    },
                    "title": {"type": "string"},
                    "id": {"type": "string", "description": "The page to change or read."},
                    "edits": {
                        "type": "array",
                        "description": (
                            "Small changes to the page: each old text, found once, and its "
                            "new text."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {"old": {"type": "string"}, "new": {"type": "string"}},
                            "required": ["old", "new"],
                        },
                    },
                    "version": {"type": "integer", "description": "For read: which version."},
                }
            ),
            aliases={
                "content": (
                    "html", "svg", "source", "code", "body", "page", "markup", "document", "text",
                ),
                "path": ("file_path", "file", "filename", "filepath"),
                "files": ("assets", "supporting_files", "resources"),
                "title": ("name", "heading", "label"),
                "id": ("page_id", "artifact_id", "artifact", "uid"),
                "edits": ("changes", "replacements", "patches"),
                "action": ("op", "mode", "operation"),
                "version": ("v", "revision"),
            },
            budget_tokens=4000,
            operates=True,
            verbatim=("content",),
            summary="publish a page the person opens in the app",
            provenance=Provenance(
                reproducibility=Reproducibility.MUTABLE,
                retention=Retention.EVIDENCE,
                shape=PayloadShape.COMPACT,
            ),
        )

    # -- the three actions ---------------------------------------------------------------

    def run(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        action = arguments.get("action") or "publish"
        action = action.strip().lower() if isinstance(action, str) else action
        if action not in ACTIONS:
            return ToolResult.error(
                f"artifact's action is one of {', '.join(ACTIONS)}; publish is the default.",
                "bad_arguments",
            )
        try:
            if action == "list":
                return self._list()
            if action == "read":
                return self._read(arguments)
            return self._publish(arguments, context)
        except _Failure as failure:
            return ToolResult.error(str(failure), failure.kind)
        except GalleryError as failure:
            return ToolResult.error(str(failure), failure.code)

    def _unknown(self, page_id: str) -> ToolResult:
        records = self.store.records()[:10]
        if not records:
            return ToolResult.error(
                f"No page {page_id} in this project, and it has no pages yet. Publish without "
                "`id` to make one.",
                "unknown_page",
            )
        listed = ", ".join(f'{r["id"]} "{r["title"]}"' for r in records)
        return ToolResult.error(
            f"No page {page_id} in this project. Its pages: {listed}.", "unknown_page"
        )

    def _list(self) -> ToolResult:
        records = self.store.records()
        if not records:
            return ToolResult(content="No pages in this project yet.", metadata={"pages": 0})
        lines = ["Pages in this project, newest first:"]
        for record in records:
            lines.append(
                f'- {record["id"]} "{record["title"]}": {record["kind"]}, version '
                f'{record["versions"][-1]["n"]}, updated {_when(record["updated"])}'
            )
        return ToolResult(content="\n".join(lines), metadata={"pages": len(records)})

    def _read(self, arguments: Mapping[str, Any]) -> ToolResult:
        page_id = arguments.get("id")
        if not isinstance(page_id, str) or not page_id.strip():
            return ToolResult.error(
                "artifact read needs `id`, the page to read; `action: list` lists them.",
                "missing_id",
            )
        page_id = page_id.strip()
        record = self.store.record(page_id)
        if record is None:
            return self._unknown(page_id)
        number = _version_number(arguments.get("version"))
        if number == "bad":
            return ToolResult.error("`version` is a version number, such as 2.", "bad_arguments")
        version = self.store.version(record, number)
        latest = record["versions"][-1]["n"]
        if version is None:
            kept = ", ".join(str(v["n"]) for v in record["versions"][-10:])
            return ToolResult.error(
                f"Page {page_id} has no version {number}; its versions include {kept}.",
                "unknown_version",
            )
        data = self.store.read(page_id, version["n"])
        if data is None:
            return ToolResult.error(
                f"Version {version['n']} of page {page_id} is missing or changed on disk; "
                "publish it again.",
                "not_found",
            )
        files = ", ".join(f"{f['path']} ({_size(f['bytes'])})" for f in version["files"])
        header = (
            f'Page {page_id} "{record["title"]}", version {version["n"]} of {latest}, entry '
            f"{version['entry']}; files: {files}"
        )
        return ToolResult(
            content=f"{header}\n\n{data.decode('utf-8', 'replace')}",
            metadata={"page": page_id, "version": version["n"]},
            provenance=Provenance(shape=PayloadShape.BULK),
        )

    def _publish(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        content = arguments.get("content")
        path = arguments.get("path")
        raw_edits = arguments.get("edits")
        page_id = arguments.get("id")
        title_arg = arguments.get("title")
        given = [
            name for name, value in (("content", content), ("path", path), ("edits", raw_edits))
            if value not in (None, "", [], {})
        ]
        if not given:
            return ToolResult.error(
                "artifact needs the page: `content` (the HTML or SVG text), `path` (an .html "
                "or .svg file), or `id` with `edits` to change a published page.",
                "missing_page",
            )
        if len(given) > 1:
            return ToolResult.error(
                f"Send one of `content`, `path` or `edits`, not {' and '.join(given)}.",
                "both_sources",
            )
        if title_arg is not None and not isinstance(title_arg, str):
            return ToolResult.error("`title` is text.", "bad_arguments")
        if page_id is not None and not isinstance(page_id, str):
            return ToolResult.error("`id` is a page id, such as k3m9q2x7ab.", "bad_arguments")
        page_id = page_id.strip() if isinstance(page_id, str) and page_id.strip() else None
        extra = _strings(arguments.get("files"))
        if extra is None:
            return ToolResult.error("`files` is a list of paths.", "bad_arguments")
        record = None
        if page_id is not None:
            record = self.store.record(page_id) if valid_id(page_id) else None
            if record is None:
                return self._unknown(page_id)
        title = refs.clean_title(title_arg or "")
        project_root = Path(context.project_root)

        if given == ["edits"]:
            if record is None:
                return ToolResult.error(
                    "`edits` change a published page: pass its `id` too (`action: list` "
                    "lists them).",
                    "missing_id",
                )
            gather, kind, entry, base = self._from_edits(record, raw_edits, page_id, project_root)
            doc_title = ""
        elif given == ["content"]:
            if not isinstance(content, str):
                return ToolResult.error("`content` is the page's text.", "bad_arguments")
            kind = refs.kind_for_content(content)
            if kind is None:
                return ToolResult.error(
                    "That looks like Markdown or plain text: send an HTML page (or an SVG).",
                    "unsupported_kind",
                )
            doc_title = refs.title_of(content)
            if kind == "svg":
                text, entry = refs.svg_text(content), "index.svg"
            else:
                entry = "index.html"
                shown = title or (record["title"] if record is not None else doc_title)
                text = refs.wrap_fragment(content, shown) if refs.is_fragment(content) else content
            base = project_root
            gather = _Gather(base, project_root)
            gather.add(entry, text.encode("utf-8"))
        else:
            if not isinstance(path, str):
                return ToolResult.error("`path` is a file's path.", "bad_arguments")
            gather, kind, entry, base = self._from_path(path, project_root)
            doc_title = refs.title_of(gather.files[entry].decode("utf-8", "replace"))
            if not doc_title:
                doc_title = refs.clean_title(Path(entry).stem)

        gather.drain()
        for raw in extra:
            gather.explicit(raw)
        gather.drain(optional=True)

        files = [NewFile(name, data) for name, data in gather.files.items()]
        # An update keeps the page's title unless `title` is given; the document's own
        # title names a new page only.
        published = self.store.publish(
            page_id,
            title=title if record is not None else (title or doc_title),
            kind=kind,
            entry=entry,
            base=str(base),
            files=files,
            session=context.session_id,
            keep_title=record is not None,
        )
        saved = published.record
        renamed = published.unchanged and bool(title) and title != saved["title"]
        if renamed:
            saved = self.store.rename(saved["id"], title)
        version = self.store.version(saved, published.version)
        assert version is not None
        metadata = {
            "page": saved["id"],
            "version": published.version,
            "title": saved["title"],
            "kind": saved["kind"],
            "bytes": version["bytes"],
            "files": len(version["files"]),
        }
        count = len(version["files"])
        files_word = f"{count} file" if count == 1 else f"{count} files"
        if renamed:
            lines = [
                f'Renamed page {saved["id"]} to "{saved["title"]}"; its content is unchanged '
                f"(version {published.version})."
            ]
        elif published.unchanged:
            lines = [
                f"Page {saved['id']} already has this content (version {published.version}); "
                "nothing new was published."
            ]
        elif published.new_page:
            lines = [
                f'Published "{saved["title"]}" as page {saved["id"]}, version {published.version} '
                f'({saved["kind"]}, {files_word}, {_size(version["bytes"])}). The person sees it '
                "in the app's Artefactos tab."
            ]
        else:
            lines = [
                f'Published version {published.version} of "{saved["title"]}" (page '
                f'{saved["id"]}; {saved["kind"]}, {files_word}, {_size(version["bytes"])}).'
            ]
        if count > 1:
            lines.append("Files: " + ", ".join(f["path"] for f in version["files"]))
        lines.extend(gather.finished_notes())
        if (renamed or not published.unchanged) and self._on_published is not None:
            try:
                self._on_published(
                    {
                        "type": "page_published",
                        "page": saved["id"],
                        "version": published.version,
                        "title": saved["title"],
                        "kind": saved["kind"],
                    }
                )
            except Exception:
                log.exception("telling the window about page %s failed", saved["id"])
        return ToolResult(content="\n".join(lines), metadata=metadata)

    # -- where a version's files come from -------------------------------------------------

    def _from_path(self, raw: str, project_root: Path) -> tuple[_Gather, str, str, Path]:
        source = Path(os.path.normpath(resolve_path(project_root, raw)))
        real_project = _real(project_root)
        real_source = _real(source)
        inside = (
            real_source.is_relative_to(real_project)
            if real_source is not None and real_project is not None
            else source.is_relative_to(os.path.normpath(project_root))
        )
        if not inside:
            raise _outside_project(raw, project_root)
        kind = refs.kind_for_path(source.name)
        if kind is None:
            raise _Failure(
                f"{source.name} is not a page: only .html, .htm and .svg files are published. "
                "For other content, write an HTML page.",
                "unsupported_kind",
            )
        if _HIDDEN_PARTS & set(source.parts):
            raise _Failure(_HIDDEN.format(raw), "bad_path")
        if not refs.is_published_path(source.name):
            raise _Failure(
                f"{source.name} cannot be published under that name: letters, digits and "
                "._-~ ()+, only, not starting with a dot. Rename it.",
                "bad_path",
            )
        gather = _Gather(source.parent, project_root)
        data = gather.read(source.name)
        if data == "folder":
            raise _Failure(f"{raw} is a folder; name the .html or .svg file.", "bad_path")
        if not isinstance(data, bytes):
            raise _Failure(f"{raw} was not found.", "not_found")
        if kind == "svg":
            data = refs.svg_text(data.decode("utf-8", "replace")).encode("utf-8")
        gather.add(source.name, data)
        return gather, kind, source.name, source.parent

    def _from_edits(
        self, record: dict[str, Any], raw_edits: Any, page_id: str, project_root: Path
    ) -> tuple[_Gather, str, str, Path]:
        edits = _edits(raw_edits)
        if edits is None:
            raise _Failure(
                "`edits` is a list of {old, new}: each `old` a piece of the page's text, found "
                "exactly once, and `new` what replaces it.",
                "bad_arguments",
            )
        latest = record["versions"][-1]
        entry = latest["entry"]
        stored = self.store.read(page_id, latest["n"], entry)
        if stored is None:
            raise _Failure(
                f"Page {page_id}'s latest version is missing or changed on disk; publish it "
                "again with `content`.",
                "not_found",
            )
        text = stored.decode("utf-8", "replace")
        for index, (old, new) in enumerate(edits, start=1):
            found = text.count(old)
            shown = " ".join(old.split())[:80]
            if found == 0:
                raise _Failure(
                    f"Edit {index}: {shown!r} is not in the page (version {latest['n']}). Read "
                    "it with `action: read` and copy the text exactly.",
                    "edit_not_found",
                )
            if found > 1:
                raise _Failure(
                    f"Edit {index}: {shown!r} is in the page {found} times; include more of the "
                    "text around it so it is found once.",
                    "edit_ambiguous",
                )
            text = text.replace(old, new, 1)
        base = Path(latest["base"])
        gather = _Gather(base, project_root)
        gather.add(entry, text.encode("utf-8"))
        for item in latest["files"]:
            if item["path"] == entry:
                continue
            data = self.store.read(page_id, latest["n"], item["path"])
            if data is None:
                raise _Failure(
                    f"{item['path']} of page {page_id} is missing or changed on disk; publish "
                    "the page again with `content` or `path`.",
                    "not_found",
                )
            gather.add(item["path"], data, scan=False)
        return gather, record["kind"], entry, base
