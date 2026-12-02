"""One self-contained HTML file for a page, to send to someone.

Local stylesheets become ``<style>`` blocks, local scripts inline ``<script>`` blocks, and
local images, media, icons and fonts ``data:`` URIs, from that version's own files. CDN
links stay. An svg page is wrapped in a small HTML document. The document is copied
through untouched except where a reference is replaced: the parser (`html.parser`, with
character references left as written) only says where each tag starts and ends.

The page's policy goes in as a ``<meta>`` element before any of the page's own markup
(after a leading doctype only), so a file opened from a download folder is held to what the
window holds it to (``frame-ancestors`` is left out: a meta policy ignores it). The whole
export is held to `MAX_EXPORT_BYTES`: each reference becomes its own copy, so a small page
could otherwise grow without bound. Monolith (0BSD) inlines a saved page the same way; it
was read for the design, not copied (cogito-lab
research/2026-12-01-artifacts/notes/map-sharing.md).
"""

from __future__ import annotations

import base64
import html
import re
import unicodedata
from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any

from cogito.errors import CogitoError

from . import refs

#: How deep @import chains are followed.
_MAX_DEPTH = 4
#: The most an exported document may hold, every inlined copy counted.
MAX_EXPORT_BYTES = 64 * 1024 * 1024
_META_CSP = refs.PAGE_CSP.replace("; frame-ancestors 'self'", "")
_META = '<meta http-equiv="Content-Security-Policy" content="{}">'
#: Put before the policy, which is long, so a charset still comes in the first 1024 bytes.
_CHARSET = '<meta charset="utf-8">'
_LEADING_DOCTYPE = re.compile(r"\A\ufeff?[ \t\r\n\f]*<!doctype[^>]*>", re.IGNORECASE)
_TAG_NAME = re.compile(r"<\s*([^\s/>]+)")
_SCRIPT_END = re.compile(r"</(script)", re.IGNORECASE)
_STYLE_END = re.compile(r"</(style)", re.IGNORECASE)
_SVG_PROLOGUE = re.compile(
    r"^\s*(?:<\?xml[^>]*\?>\s*|<!DOCTYPE[^>]*>\s*|<!--.*?-->\s*)*", re.DOTALL | re.IGNORECASE
)
#: Script attributes that mean nothing, or something wrong, once the source is inline.
_SCRIPT_DROPPED = frozenset({"src", "async", "defer", "integrity", "crossorigin", "charset"})
_SRC_TAGS = frozenset({"img", "source", "video", "audio", "track", "embed", "input", "iframe"})
_HREF_TAGS = frozenset({"image", "use", "feimage"})

Read = Callable[[str], "bytes | None"]


class ExportTooLarge(CogitoError):
    """The single file would pass `MAX_EXPORT_BYTES`."""

    kind = "export_too_large"


def filename(title: str, page_id: str) -> str:
    """An ASCII file name from the title, else ``page-<id>``."""
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")[:60].strip("-")
    return f"{slug or f'page-{page_id}'}.html"


class _Files:
    """A version's files as the export reads them."""

    def __init__(self, version: dict[str, Any], read: Read) -> None:
        self.types = {item["path"]: item["type"] for item in version["files"]}
        self._read = read
        self._cache: dict[str, bytes | None] = {}
        self._uris: dict[str, str | None] = {}
        self.limit = MAX_EXPORT_BYTES
        self.spent = 0

    def spend(self, count: int) -> None:
        """Count ``count`` more bytes of output; past the limit the export stops."""
        self.spent += count
        self.check(self.spent)

    def check(self, size: int) -> None:
        if size > self.limit:
            raise ExportTooLarge(
                f"the single file would be more than {self.limit // (1024 * 1024)} MiB"
            )

    def resolve(self, referrer: str, raw: str) -> str | None:
        target = refs.local_target(raw)
        joined = refs.rooted_target(raw) if target is None else refs.join(referrer, target)
        return joined if joined in self.types else None

    def data(self, path: str) -> bytes | None:
        if path not in self._cache:
            self._cache[path] = self._read(path)
        return self._cache[path]

    def text(self, path: str) -> str | None:
        data = self.data(path)
        return None if data is None else data.decode("utf-8", "replace")

    def uri(self, path: str) -> str | None:
        """The file as a data: URI, built once; every use is counted, as each is a copy."""
        if path not in self._uris:
            data = self.data(path)
            if data is None:
                self._uris[path] = None
            else:
                mime = self.types[path].replace(" ", "")
                self.spend(len(mime) + 13 + (len(data) + 2) // 3 * 4)
                self._uris[path] = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
                return self._uris[path]
        found = self._uris[path]
        if found is not None:
            self.spend(len(found))
        return found


def _css(text: str, referrer: str, files: _Files, depth: int = 0) -> str:
    def replace(match: re.Match[str]) -> str:
        what, target, media = refs.css_token(match)
        if what == "comment":
            return match.group(0)
        path = files.resolve(referrer, target)
        if path is None:
            return match.group(0)
        if what == "import":
            if depth >= _MAX_DEPTH or not path.lower().endswith(".css"):
                return match.group(0)
            inner = files.text(path)
            if inner is None:
                return match.group(0)
            files.spend(len(inner))
            inlined = _css(inner, path, files, depth + 1)
            return f"@media {media}{{{inlined}}}" if media else inlined
        uri = files.uri(path)
        return match.group(0) if uri is None else f'url("{uri}")'

    return refs.CSS_TOKENS.sub(replace, text)


def _escape_attribute(value: str) -> str:
    return value.replace("&", "&amp;").replace('"', "&quot;")


def _rebuild(raw: str, attrs: list[tuple[str, str | None]]) -> str:
    match = _TAG_NAME.match(raw)
    name = match.group(1) if match else "span"
    parts = [f"<{name}"]
    for key, value in attrs:
        parts.append(f" {key}" if value is None else f' {key}="{_escape_attribute(value)}"')
    parts.append(" />" if raw.rstrip().endswith("/>") else ">")
    return "".join(parts)


class _Locator(HTMLParser):
    """Where each tag starts and ends, with its attributes; nothing else."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=False)
        self._starts = [0]
        for index, char in enumerate(text):
            if char == "\n":
                self._starts.append(index + 1)
        #: ``(kind, offset, end, tag, attrs, raw)``, kind ``start``, ``end`` or ``decl``.
        self.events: list[tuple[str, int, int, str, list, str]] = []
        self._text = text

    def _offset(self) -> int:
        line, column = self.getpos()
        return self._starts[line - 1] + column

    def handle_starttag(self, tag: str, attrs) -> None:
        raw = self.get_starttag_text() or ""
        offset = self._offset()
        self.events.append(("start", offset, offset + len(raw), tag, list(attrs), raw))

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        offset = self._offset()
        close = self._text.find(">", offset)
        end = close + 1 if close >= 0 else len(self._text)
        self.events.append(("end", offset, end, tag, [], ""))

    def handle_decl(self, decl: str) -> None:
        offset = self._offset()
        close = self._text.find(">", offset)
        self.events.append(("decl", offset, close + 1 if close >= 0 else offset, "", [], ""))


def _locate(text: str) -> list[tuple[str, int, int, str, list, str]]:
    locator = _Locator(text)
    try:
        locator.feed(text)
        locator.close()
    except Exception:  # what was located before the parser gave up is still used
        pass
    return locator.events


def _closing(events: list, index: int, tag: str) -> tuple[int, int] | None:
    for kind, offset, end, name, _, _ in events[index + 1:]:
        if kind == "end" and name == tag:
            return offset, end
    return None


def _attribute(tag: str, attrs: list, key: str, value: str, referrer: str, files: _Files) -> str:
    """``value`` with every local file it names inlined, for attribute ``key`` of ``tag``."""
    rels = refs.rels(dict(attrs)) if tag == "link" else set()
    if key == "style":
        return _css(value, referrer, files)
    if key in ("srcset", "imagesrcset"):
        pieces, last = [], 0
        for start, end in refs.srcset_spans(value):
            path = files.resolve(referrer, value[start:end])
            uri = files.uri(path) if path else None
            pieces.append(value[last:start] + (uri or value[start:end]))
            last = end
        return "".join(pieces) + value[last:]
    inlined = (
        (key == "src" and tag in _SRC_TAGS)
        or key == "poster"
        or (key in ("href", "xlink:href") and tag in _HREF_TAGS)
        or (key == "href" and tag == "link" and "stylesheet" not in rels)
        or (key == "data" and tag == "object")
    )
    if not inlined:
        return value
    path = files.resolve(referrer, value)
    if path is None or files.types[path].startswith("text/html"):
        return value
    return files.uri(path) or value


def _moves_with_deferred(values: dict[str, str | None]) -> bool:
    module = (values.get("type") or "").strip().lower() == "module"
    return "defer" in values and "async" not in values and not module


def _policy_at(text: str) -> int:
    """Where the policy goes: after a doctype that opens the document (moving it would put
    the page in quirks mode), else at the very start, before any of the page's markup."""
    match = _LEADING_DOCTYPE.match(text)
    if match:
        return match.end()
    return 1 if text.startswith("\ufeff") else 0


def _html(text: str, referrer: str, files: _Files, *, policy: bool) -> str:
    events = _locate(text)
    edits: list[tuple[int, int, str]] = []
    #: Classic scripts that had ``defer``, in order, for the end of the body:
    #: ``(start, end, script, inlined)``.
    deferred: list[tuple[int, int, str, bool]] = []
    skip_until = -1
    body_end = None
    for index, (kind, offset, end, tag, attrs, raw) in enumerate(events):
        if kind == "end" and tag == "body":
            body_end = offset
        if offset < skip_until or kind != "start":
            continue
        values = dict(attrs)
        if tag == "link" and "stylesheet" in refs.rels(values):
            path = files.resolve(referrer, values.get("href") or "")
            css = files.text(path) if path else None
            if css is not None:
                files.spend(len(css))
                media = values.get("media")
                opening = f'<style media="{_escape_attribute(media)}">' if media else "<style>"
                body = _STYLE_END.sub(r"<\\/\1", _css(css, path, files))
                edits.append((offset, end, f"{opening}{body}</style>"))
            continue
        if tag == "script" and values.get("src"):
            path = files.resolve(referrer, values["src"])
            source = files.text(path) if path else None
            closing = _closing(events, index, "script")
            if source is not None and closing is not None:
                files.spend(len(source))
                kept = [(k, v) for k, v in attrs if k not in _SCRIPT_DROPPED]
                body = _SCRIPT_END.sub(r"<\\/\1", source).replace("<!--", "<\\!--")
                script = f"{_rebuild(raw, kept)}{body}</script>"
                module = (values.get("type") or "").strip().lower() == "module"
                if "defer" in values and not module:
                    # Inline, it would run before the rest of the page exists.
                    deferred.append((offset, closing[1], script, True))
                else:
                    edits.append((offset, closing[1], script))
                skip_until = closing[1]
            elif closing is not None and _moves_with_deferred(values):
                # A deferred script left as a link moves too, without ``defer``, when an
                # inlined one moves, so they still run in order (a CDN library first).
                kept = [(k, v) for k, v in attrs if k != "defer"]
                moved = f"{_rebuild(raw, kept)}{text[end:closing[0]]}</script>"
                deferred.append((offset, closing[1], moved, False))
                skip_until = closing[1]
            continue
        if tag == "style":
            closing = _closing(events, index, "style")
            if closing is not None:
                block = text[end:closing[0]]
                inlined = _css(block, referrer, files)
                if inlined != block:
                    edits.append((end, closing[0], _STYLE_END.sub(r"<\\/\1", inlined)))
                skip_until = closing[0]
        changed = False
        rewritten = []
        for key, value in attrs:
            if value is not None:
                new = _attribute(tag, attrs, key, value, referrer, files)
                changed = changed or new != value
                value = new
            rewritten.append((key, value))
        if changed:
            edits.append((offset, end, _rebuild(raw, rewritten)))
    if any(inlined for *_, inlined in deferred):
        for start, stop, _, _ in deferred:
            edits.append((start, stop, ""))
        at = body_end if body_end is not None else len(text)
        edits.append((at, at, "".join(script for _, _, script, _ in deferred)))
    if policy:
        at = _policy_at(text)
        edits.append((at, at, _CHARSET + _META.format(_escape_attribute(_META_CSP))))
    edits.sort(key=lambda edit: (edit[0], edit[1]))
    out, cursor = [], 0
    for start, end, replacement in edits:
        if start < cursor:
            continue
        out.append(text[cursor:start])
        out.append(replacement)
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


def export(kind: str, title: str, version: dict[str, Any], read: Read) -> bytes:
    """The single-file document for one version of a page."""
    files = _Files(version, read)
    entry = version["entry"]
    text = files.text(entry) or ""
    if kind == "svg":
        svg = _html(_SVG_PROLOGUE.sub("", text, count=1), entry, files, policy=False)
        document = (
            '<!doctype html><html lang="es"><head><meta charset="utf-8">'
            + _META.format(_escape_attribute(_META_CSP))
            + '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{html.escape(title, quote=False)}</title>"
            "<style>html,body{margin:0;height:100%}body{display:flex;align-items:center;"
            "justify-content:center}svg{max-width:100%;max-height:100%}</style>"
            f"</head><body>{svg}</body></html>"
        )
    else:
        document = _html(text, entry, files, policy=True)
    encoded = document.encode("utf-8")
    files.check(len(encoded))
    return encoded
