"""What a page is and what it points at: its kind, its title, the local files it references
and the external ones the viewer would block.

Pure text work, no file system: the tool reads files and asks this module what they name.
HTML attributes are read with the standard library's `html.parser`; CSS ``url()`` and
``@import`` with the regular expressions below, comments skipped.

The allowed hosts and the page policy are Claude Code's rendered-page rules (theirs,
code.claude.com/docs/en/artifacts.md, read 2026-12-01). The desktop's main process holds
the same lists for its request filter.
"""

from __future__ import annotations

import bisect
import html
import posixpath
import re
import unicodedata
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

CDN_SCRIPT_HOSTS = (
    "cdnjs.cloudflare.com",
    "cdn.jsdelivr.net",
    "unpkg.com",
    "cdn.tailwindcss.com",
    "code.jquery.com",
)
#: The hosts `PAGE_CSP`'s style-src names.
CDN_STYLE_HOSTS = ("fonts.googleapis.com", "cdnjs.cloudflare.com", "cdn.jsdelivr.net", "unpkg.com")
CDN_FONT_HOSTS = ("fonts.gstatic.com", "cdnjs.cloudflare.com", "cdn.jsdelivr.net", "unpkg.com")

#: Sent with every page file, by the core and by the share server. No ``sandbox``: each
#: page has an origin of its own in the window, so it keeps its storage.
PAGE_CSP = (
    "default-src 'none'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' blob: "
    + " ".join(f"https://{host}" for host in CDN_SCRIPT_HOSTS)
    + "; style-src 'self' 'unsafe-inline' "
    + " ".join(f"https://{host}" for host in CDN_STYLE_HOSTS)
    + "; font-src 'self' data: "
    + " ".join(f"https://{host}" for host in CDN_FONT_HOSTS)
    + "; img-src 'self' data: blob:; media-src 'self' data: blob:; connect-src 'self'; "
    "worker-src 'self' blob:; frame-src 'self' blob: data:; child-src 'self' blob:; "
    "form-action 'none'; base-uri 'self'; object-src 'none'; frame-ancestors 'self'"
)

#: What each use of an external resource may load from.
ALLOWED = {
    "script": CDN_SCRIPT_HOSTS,
    "style": CDN_STYLE_HOSTS,
    "font": CDN_FONT_HOSTS,
    "image": (),
}
_ALLOWED_WORDS = {
    "script": "scripts load only from " + ", ".join(CDN_SCRIPT_HOSTS[:-1])
    + f" or {CDN_SCRIPT_HOSTS[-1]}; put it inline or publish it with the page",
    "style": "stylesheets load only from " + ", ".join(CDN_STYLE_HOSTS[:-1])
    + f" or {CDN_STYLE_HOSTS[-1]}; put it inline or publish it with the page",
    "font": "fonts load only from " + ", ".join(CDN_FONT_HOSTS[:-1])
    + f" or {CDN_FONT_HOSTS[-1]}; publish it with the page",
    "image": "images, media and frames load only from files published with the page or "
    "data: URIs; publish it with the page",
}

_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
_PATH_CHARS = frozenset("._-~ ()+,")
MAX_PATH_PARTS = 8
MAX_PATH_LENGTH = 255
_HTML_TAG = re.compile(
    r"<(?:!doctype\s+html|html|head|body|div|main|section|article|table|canvas|script|style"
    r"|p|h[1-6]|ul|ol|form|button|img|svg)(?=[\s>/])",
    re.IGNORECASE,
)
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
MAX_TITLE = 120

#: An unclosed comment runs to the end, as in CSS; it also keeps the scan linear.
_CSS_COMMENT = r"/\*.*?(?:\*/|\Z)"
#: An unquoted url() holds no ``(`` (CSS calls that a bad url); leaving it out also keeps
#: a run of ``url(url(url(`` from being rescanned to the end at every one.
_CSS_URL = r"url\(\s*(?:\"([^\"]*)\"|'([^']*)'|([^()\s\"']*))\s*\)"
_CSS_IMPORT = (
    r"@import\s+(?:url\(\s*(?:\"([^\"]*)\"|'([^']*)'|([^()\s\"']*))\s*\)|\"([^\"]*)\"|'([^']*)')"
    r"([^;{}]*);?"
)
#: One pass over a style sheet: a comment, an @import or a url(), whichever comes first.
CSS_TOKENS = re.compile(
    f"(?P<comment>{_CSS_COMMENT})|(?P<import>{_CSS_IMPORT})|(?P<url>{_CSS_URL})",
    re.IGNORECASE | re.DOTALL,
)
_FONT_FACE_OPEN = re.compile(r"@font-face\s*\{", re.IGNORECASE)
#: Static and dynamic imports, ``export ... from`` and ``fetch()`` with a literal string.
#: Bounded, so a long line never makes the scan quadratic.
_JS_REFS = re.compile(
    r"(?:\b(?:from|import)\s*(?:\(\s*)?|\bfetch\s*\(\s*)([\"'])([^\"'\n\\]{1,512})\1"
)


# -- paths ---------------------------------------------------------------------------------


def is_published_path(path: str) -> bool:
    """A path a page may publish a file at: relative POSIX, at most 8 parts and 255
    characters, each part letters, digits and ``._-~ ()+,``, never starting with ``.``,
    ``@`` or a space. ``@`` is the window's prefix for a version (``@3/``)."""
    if not path or len(path) > MAX_PATH_LENGTH or path.startswith("/"):
        return False
    parts = path.split("/")
    if len(parts) > MAX_PATH_PARTS:
        return False
    for part in parts:
        if not part or part == ".." or part[0] in ".@ ":
            return False
        if not all(char.isalnum() or char in _PATH_CHARS for char in part):
            return False
    return True


def local_target(raw: str) -> str | None:
    """The file a reference names, percent-decoded with its query and fragment removed, or
    None when it is not a local reference: a scheme, ``/``, ``//``, ``#``, empty, or a
    template placeholder."""
    value = raw.strip()
    if not value or value.startswith(("/", "#", "\\")) or _SCHEME.match(value):
        return None
    if "{{" in value or "${" in value or "<" in value or "\n" in value:
        return None
    value = value.split("#", 1)[0].split("?", 1)[0]
    if not value:
        return None
    decoded = unquote(value)
    if not decoded or "\x00" in decoded or "\\" in decoded:
        return None
    return decoded


def join(referrer: str, target: str) -> str | None:
    """``target`` resolved from the folder of the published file ``referrer``, or None when
    it leaves the page's base."""
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(referrer), target))
    if joined in (".", "") or joined == ".." or joined.startswith("../") or joined.startswith("/"):
        return None
    return joined


def kind_for_path(name: str) -> str | None:
    lower = name.lower()
    if lower.endswith((".html", ".htm")):
        return "html"
    if lower.endswith(".svg"):
        return "svg"
    return None


def text_kind(path: str) -> str | None:
    """How a published file is scanned for references: html, css, svg, js, or not at all."""
    lower = path.lower()
    if lower.endswith((".html", ".htm")):
        return "html"
    if lower.endswith(".css"):
        return "css"
    if lower.endswith(".svg"):
        return "svg"
    if lower.endswith((".js", ".mjs")):
        return "js"
    return None


# -- what a text is ------------------------------------------------------------------------


def _lead(text: str) -> str:
    return text.lstrip("﻿ \t\r\n\f\v")


def kind_for_content(text: str) -> str | None:
    """``svg``, ``html``, or None for text that is neither (Markdown, plain text)."""
    head = _lead(text).lower()
    if head.startswith("<svg") or head.startswith("<!doctype svg"):
        return "svg"
    if head.startswith("<?xml"):
        svg = head.find("<svg")
        page = head.find("<html")
        if svg >= 0 and (page < 0 or svg < page):
            return "svg"
    if _HTML_TAG.search(text):
        return "html"
    return None


def is_fragment(text: str) -> bool:
    lower = text.lower()
    return "<html" not in lower and "<!doctype" not in lower


def wrap_fragment(fragment: str, title: str) -> str:
    return (
        '<!doctype html><html lang="es"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title, quote=False)}</title></head><body>{fragment}</body></html>"
    )


def svg_text(text: str) -> str:
    """An svg as it is stored: nothing before its first ``<``, or an ``<?xml`` declaration
    would not parse."""
    return _lead(text)


def clean_title(raw: str) -> str:
    """Whitespace collapsed, control characters removed, at most `MAX_TITLE` characters."""
    text = _CONTROLS.sub(" ", unicodedata.normalize("NFC", raw))
    return " ".join(text.split())[:MAX_TITLE].strip()


class _TitleReader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title: str | None = None
        self.heading: str | None = None
        self._in: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if self._in is None and (
            (tag == "title" and self.title is None) or (tag == "h1" and self.heading is None)
        ):
            self._in = tag
            self._text = []

    def handle_endtag(self, tag: str) -> None:
        if tag != self._in:
            return
        text = clean_title("".join(self._text))
        if tag == "title":
            self.title = text
        else:
            self.heading = text
        self._in = None

    def handle_data(self, data: str) -> None:
        if self._in is not None:
            self._text.append(data)


def title_of(text: str) -> str:
    """The document's ``<title>``, else its first ``<h1>``, else ``""``."""
    reader = _TitleReader()
    try:
        reader.feed(text)
        reader.close()
    except Exception:  # a parser that gives up on odd markup leaves what it read
        pass
    return reader.title or reader.heading or ""


# -- references ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Reference:
    raw: str
    #: A link (``<a>``/``<area>``) or a script's import or fetch: published only when the
    #: file exists, never an error.
    optional: bool = False
    #: Found in a script: noted when missing, unlike a link.
    script: bool = False
    #: Resolved from the page (the base's root), not the file that names it: a fetch()
    #: resolves against the document's address.
    document: bool = False


@dataclass(slots=True)
class Scan:
    local: list[Reference] = field(default_factory=list)
    #: ``(url, use)`` for each external resource, use one of `ALLOWED`'s keys.
    external: list[tuple[str, str]] = field(default_factory=list)
    #: References that start with one ``/``, as written: they name a file from the base.
    rooted: list[Reference] = field(default_factory=list)


def rooted_target(raw: str) -> str | None:
    """The file a reference starting with one ``/`` names from the base, or None."""
    value = raw.strip()
    if not value.startswith("/") or value.startswith("//"):
        return None
    target = local_target(value[1:])
    return None if target is None else join("", target)


def srcset_spans(value: str) -> list[tuple[int, int]]:
    """Where each candidate's URL is in a ``srcset`` (HTML's parsing rule, without the
    parentheses inside descriptors)."""
    spans = []
    i, n = 0, len(value)
    while i < n:
        while i < n and (value[i].isspace() or value[i] == ","):
            i += 1
        start = i
        while i < n and not value[i].isspace():
            i += 1
        end = i
        while end > start and value[end - 1] == ",":
            end -= 1
        # Commas at the end of the URL close the candidate; otherwise descriptors follow.
        if end == i:
            while i < n and value[i] != ",":
                i += 1
        if end > start:
            spans.append((start, end))
    return spans


def css_token(match: re.Match[str]) -> tuple[str, str, str]:
    """``(what, target, media)`` for one `CSS_TOKENS` match: what is ``comment``,
    ``import`` or ``url``; media is an @import's media list."""
    groups = match.groups()
    if groups[0] is not None:
        return "comment", "", ""
    if groups[1] is not None:
        target = next((g for g in groups[2:7] if g is not None), "")
        return "import", target, (groups[7] or "").strip()
    return "url", next((g for g in groups[9:12] if g is not None), ""), ""


def _font_faces(text: str) -> tuple[list[int], list[int]]:
    """Where each closed ``@font-face { ... }`` block starts and ends, in one pass: the next
    ``}`` is found once and kept until an opening passes it."""
    starts: list[int] = []
    ends: list[int] = []
    close = -1
    for match in _FONT_FACE_OPEN.finditer(text):
        if ends and match.start() < ends[-1]:
            continue
        if close < match.end():
            close = text.find("}", match.end())
            if close < 0:
                break
        starts.append(match.start())
        ends.append(close + 1)
    return starts, ends


def scan_css(text: str) -> Scan:
    scan = Scan()
    starts, ends = _font_faces(text)
    for match in CSS_TOKENS.finditer(text):
        what, target, _ = css_token(match)
        if what == "import":
            _add(scan, target, "style")
        elif what == "url":
            start = match.start()
            index = bisect.bisect_right(starts, start) - 1
            in_face = index >= 0 and start < ends[index]
            _add(scan, target, "font" if in_face else "image")
    return scan


def scan_js(text: str) -> Scan:
    """A script's static and dynamic imports of ``./`` or ``../`` paths (from the script),
    and the files it fetches by a literal relative string (from the page): optional
    references."""
    scan = Scan()
    for match in _JS_REFS.finditer(text):
        value = match.group(2).strip()
        fetched = match.group(0).startswith("fetch")
        if not fetched and not value.startswith(("./", "../")):
            continue
        if local_target(value) is not None:
            scan.local.append(Reference(value, optional=True, script=True, document=fetched))
    return scan


def _add(scan: Scan, value: str, use: str | None, *, optional: bool = False) -> None:
    value = value.strip()
    if not value:
        return
    if local_target(value) is not None:
        scan.local.append(Reference(value, optional=optional))
        return
    if rooted_target(value) is not None:
        scan.rooted.append(Reference(value, optional=optional))
        return
    remote = value.startswith("//") or value.lower().startswith(("http:", "https:"))
    if use is not None and remote:
        scan.external.append((value, use))


def rels(attrs: dict[str, str | None]) -> set[str]:
    return set((attrs.get("rel") or "").lower().split())


def _link_use(attrs: dict[str, str | None]) -> str | None:
    kinds = rels(attrs)
    if "stylesheet" in kinds:
        return "style"
    if "modulepreload" in kinds:
        return "script"
    if kinds & {"preload", "prefetch"}:
        return {"script": "script", "style": "style", "font": "font"}.get(
            (attrs.get("as") or "").lower(), "image"
        )
    if kinds & {"icon", "apple-touch-icon", "shortcut", "mask-icon"}:
        return "image"
    return None


_SRC_USE = {
    "script": "script",
    "img": "image", "source": "image", "video": "image", "audio": "image", "track": "image",
    "iframe": "image", "embed": "image", "frame": "image", "input": "image",
}
_HREF_IMAGE_TAGS = frozenset({"image", "use", "feimage"})


class _Scanner(HTMLParser):
    def __init__(self, svg: bool) -> None:
        super().__init__(convert_charrefs=True)
        self.scan = Scan()
        self.svg = svg
        self._style = False
        self._css: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        values = {name: value for name, value in attrs}
        for name, value in attrs:
            if value is None:
                continue
            if name in ("href", "xlink:href"):
                if tag in ("a", "area"):
                    _add(self.scan, value, None, optional=True)
                elif tag == "link":
                    _add(self.scan, value, _link_use(values))
                else:
                    _add(self.scan, value, "image" if tag in _HREF_IMAGE_TAGS else None)
            elif self.svg:
                if name == "style":
                    self._css.append(value)
            elif name == "src":
                _add(self.scan, value, _SRC_USE.get(tag))
            elif name in ("poster", "data"):
                _add(self.scan, value, "image" if name == "poster" else None)
            elif name in ("srcset", "imagesrcset"):
                for start, end in srcset_spans(value):
                    _add(self.scan, value[start:end], "image")
            elif name == "style":
                self._css.append(value)
        if tag == "style":
            self._style = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._style = False

    def handle_data(self, data: str) -> None:
        if self._style:
            self._css.append(data)

    def finish(self) -> Scan:
        for css in self._css:
            found = scan_css(css)
            self.scan.local.extend(found.local)
            self.scan.external.extend(found.external)
            self.scan.rooted.extend(found.rooted)
        return self.scan


def scan(text: str, kind: str) -> Scan:
    """What a file of ``kind`` (html, svg, css or js) references."""
    if kind == "css":
        return scan_css(text)
    if kind == "js":
        return scan_js(text)
    scanner = _Scanner(svg=kind == "svg")
    try:
        scanner.feed(text)
        scanner.close()
    except Exception:  # what was read before the parser gave up still counts
        pass
    return scanner.finish()


def blocked(url: str, use: str) -> bool:
    """Whether the viewer blocks ``url`` loaded as ``use``."""
    if url.startswith("//"):
        return True
    try:
        parts = urlsplit(url)
    except ValueError:
        return True
    host = (parts.hostname or "").lower()
    return parts.scheme.lower() != "https" or host not in ALLOWED.get(use, ())


def blocked_note(url: str, use: str) -> str | None:
    """The note the model reads for an external resource the viewer blocks, or None."""
    if not blocked(url, use):
        return None
    shown = _CONTROLS.sub("", url)[:200]
    if use != "image" and shown.lower().startswith("http:"):
        try:
            host = (urlsplit(url).hostname or "").lower()
        except ValueError:
            host = ""
        if host in ALLOWED.get(use, ()):
            return f"Note: the viewer blocks {shown}; load it over https."
    return f"Note: the viewer blocks {shown}; {_ALLOWED_WORDS[use]}."
