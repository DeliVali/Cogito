"""What a page holds that should not reach the internet: a password field, and text that
looks like a secret (APP-ONLY, the internet share's check, design 2026-12-01, and section 9
of cogito-lab research/2026-12-01-artifacts/TUNNEL.md after the security review).

A page with an ``<input type=password>`` in any markup file (html, xhtml, svg, xml, or an
iframe's ``srcdoc`` inside one) is not shared over the internet at all, nor one whose code
sets a type to password at runtime or masks text with ``-webkit-text-security``. Nor is one
whose markup holds a ``<link rel>`` of preconnect, dns-prefetch, prerender or prefetch: CSP
does not govern them, so a page without script could still make its visitors connect to any
host. The check also says whether the page has script (a ``<script>`` element, an ``on*``
attribute or a ``javascript:`` URL), which markers refuse the person's choice to run it
(WebRTC, the clipboard, a ClickFix lure, a frame or shadow root built from markup), and which
external hosts will not load for a visitor. Secrets are only named, so the person sees them
before a link exists: keys and tokens by their published prefixes (AWS, GitHub, Anthropic,
OpenAI, Slack, Google, Stripe, Hugging Face, JWTs), a value assigned to a name like
``api_key`` or ``password``, a PEM private key header, and a path under someone's home
folder, in every file but the known binary types. The prefixes are the ones each service
documents for its own keys; which ones to look for is our choice.

Every pattern runs in linear time on hostile input: the text is cut once into runs of key
characters, and each run is tested with patterns anchored at its start and bounded in
length, so no match attempt rescans the text. Markers that need two words on one line
(``powershell ... -enc``, ``curl ... | sh``) are found separately and paired by position.
A warning carries the first four characters of what it found and never the rest. None of
this is a guarantee: code can build any name at runtime, which is why a share runs no
script unless the person allows it.
"""

from __future__ import annotations

import bisect
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

from . import refs

#: The most warnings one check returns.
MAX_WARNINGS = 10
#: A run longer than this is data (base64, a minified bundle), not a key: skipped.
_MAX_RUN = 1024
#: Characters a key or token is made of. ``=``, ``/`` and ``+`` are left out, so
#: ``key=value`` and ``?token=value`` split into their parts.
_RUNS = re.compile(r"[A-Za-z0-9_\-.]+")

#: Known key formats, each tested against one whole run (``fullmatch``).
_KEYS = tuple(
    re.compile(pattern)
    for pattern in (
        r"(?:AKIA|ASIA)[0-9A-Z]{16}",
        r"gh[pousr]_[A-Za-z0-9]{36,255}",
        r"github_pat_[A-Za-z0-9_]{22,255}",
        r"sk-ant-[A-Za-z0-9_\-]{20,255}",
        r"sk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_\-]{20,255}",
        r"xox[abposr]-[A-Za-z0-9\-]{10,255}",
        r"AIza[0-9A-Za-z_\-]{35}",
        r"(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{16,255}",
        r"hf_[A-Za-z0-9]{30,255}",
        r"glpat-[A-Za-z0-9_\-]{20,255}",
        r"eyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}",
    )
)
#: A name whose value is a secret, at the end of a run (``OPENAI_API_KEY``, ``db.password``).
_SECRET_NAME = re.compile(
    r"(?:api[_\-]?key|apikey|secret|secret[_\-]?key|client[_\-]?secret|token|access[_\-]?token"
    r"|auth[_\-]?token|refresh[_\-]?token|password|passwd|pwd|private[_\-]?key|access[_\-]?key)$"
)
#: Between a name and its value: quotes, spaces, then ``:`` or ``=``. Bounded.
_ASSIGN = re.compile(r"[\"'`]?[ \t]{0,4}(?:=|:)[ \t]{0,4}[\"'`]?")
_PLACEHOLDER = re.compile(r"your|example|placeholder|changeme|xxxx|dummy|sample|redacted|\.\.\.",
                          re.IGNORECASE)
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY( BLOCK)?-----")
#: Not inside a longer path or an address (``example.com/home/about``), but after
#: ``file://``.
_HOME = re.compile(
    r"(?:(?<![\w.\-/\\])|(?<=file://))"
    r"(?:/home/|/Users/|[A-Za-z]:\\{1,2}Users\\{1,2})([A-Za-z0-9._\-]{1,64})"
)
#: Names that stand for any user in documentation, not a person's folder.
_ANY_USER = frozenset({
    "user", "username", "you", "yourname", "your-name", "your_name", "name", "example",
    "me", "someone", "public", "default", "shared", "all users", "<user>",
})
#: Hosts a page shared over the internet may load from, by use (TUNNEL.md section 9). The
#: mutable CDNs (cdn.jsdelivr.net, unpkg.com, and cdn.tailwindcss.com, whose unversioned
#: script changes when Tailwind ships) are left out: whoever publishes there can change later
#: what a pinned share runs. Images load only from the page itself.
PUBLIC_HOSTS: dict[str, tuple[str, ...]] = {
    "script": ("cdnjs.cloudflare.com", "code.jquery.com"),
    "style": ("fonts.googleapis.com", "cdnjs.cloudflare.com"),
    "font": ("fonts.gstatic.com", "cdnjs.cloudflare.com"),
    "image": (),
}
#: The most hosts `cdn_blocked` names.
MAX_HOSTS = 20
#: The mutable CDNs, also looked for as text (a module's ``import ... from "https://..."``).
_MUTABLE_CDN = re.compile(
    r"//(cdn\.jsdelivr\.net|unpkg\.com|cdn\.tailwindcss\.com)\b", re.IGNORECASE
)

#: Script that makes a password field at runtime: ``el.type = 'password'``, ``{type:
#: "password"}``, ``setAttribute('type', 'password')``, or markup in a string. Not looked
#: for in CSS, where ``[type=password]`` is only a selector.
_RUNTIME_PASSWORD = re.compile(
    r"\btype[\"'`]?\]?\s{0,8}[=:]\s{0,8}\\?[\"'`]?\s{0,4}password\b"
    r"|setAttribute\(\s{0,8}[\"'`]type[\"'`]\s{0,8},\s{0,8}[\"'`]password\b",
    re.IGNORECASE,
)
#: Text masked like a password field, in CSS or script (``webkitTextSecurity`` too).
_TEXT_SECURITY = re.compile(r"text-?security", re.IGNORECASE)
#: A password type anywhere in a markup file's raw text, whatever the parser made of it.
_RAW_PASSWORD = re.compile(r"\btype\s{0,16}=\s{0,16}[\"']?\s{0,16}password\b", re.IGNORECASE)
#: ``<link rel>`` values CSP does not govern: each makes the browser connect to a host.
_LINK_HINTS = frozenset({"preconnect", "dns-prefetch", "prerender", "prefetch"})
#: The same, as raw text in a markup file.
_RAW_HINT = re.compile(r"preconnect|dns-prefetch", re.IGNORECASE)
#: How deep an iframe's ``srcdoc`` is read as markup again.
_SRCDOC_DEPTH = 3
#: What refuses a share's scripts, by reason (TUNNEL.md section 9).
#: A STUN or TURN address is a string (``"stun:stun.example.org"``), so a quote leads it;
#: ``{turn:0}`` in a game is not one.
_WEBRTC = re.compile(
    r"rtcpeerconnection|rtcdatachannel|[\"'`](?:stuns?|turns?):[a-z0-9\[]", re.IGNORECASE
)
_CLIPBOARD = re.compile(
    r"execCommand\(\s{0,8}[\"'`]\s{0,4}(?:copy|cut)\b|clipboardData|navigator\s{0,4}\.\s{0,4}clipboard",
    re.IGNORECASE,
)
#: Markup that builds a frame or a shadow root, each a fresh window or tree the guard script
#: may not reach (TUNNEL.md section 9, after the second review).
_FRAMES = re.compile(r"srcdoc|<i?frame|javascript:|shadowrootmode", re.IGNORECASE)
_CLICKFIX = re.compile(
    r"\bmshta\b|\bbash\s{1,8}-c\b|\bwin(?:dows)?\s{0,3}\+\s{0,3}r\b", re.IGNORECASE
)
_POWERSHELL = re.compile(r"\bpowershell\b|\bpwsh\b", re.IGNORECASE)
_POWERSHELL_TAIL = re.compile(
    r"\s[-/]e(?:c|n[a-z]{0,12})?(?=\s|$)|\biex\b|\binvoke-expression\b", re.IGNORECASE
)
_FETCHER = re.compile(r"\b(?:curl|wget)\b", re.IGNORECASE)
_PIPE_SHELL = re.compile(r"\|\s{0,4}(?:sudo\s{1,4})?(?:ba|z|da)?sh\b", re.IGNORECASE)
#: How far after its command, on the same line, a tail still counts.
_SAME_LINE = 300
#: The reasons `script_risks` names, in this order.
RISKS = ("webrtc", "clipboard", "clickfix", "frames")

#: Types never read for the scan: known binaries. Everything else is read as text,
#: ``application/octet-stream`` and unknown types included.
_BINARY_PREFIXES = ("image/", "font/", "audio/", "video/")
_BINARY_TYPES = frozenset({"application/wasm", "application/pdf"})
#: Types a browser parses as markup (any ``+xml`` too).
_MARKUP_TYPES = frozenset({
    "text/html", "application/xhtml+xml", "application/xml", "text/xml", "image/svg+xml",
})
_MARKUP_EXTENSIONS = (".html", ".htm", ".xhtml", ".svg", ".xml")


def sample(found: str) -> str:
    """What a warning shows of a match: its first four characters and an ellipsis."""
    return found[:4] + "…"


def essence(content_type: str) -> str:
    """A content type without its parameters, lowercased (``text/html``)."""
    return content_type.split(";", 1)[0].strip().lower()


def is_text(content_type: str) -> bool:
    """Whether a file of this type is read for the scan: all but the known binaries."""
    kind = essence(content_type)
    if kind == "image/svg+xml":
        return True
    return not (kind.startswith(_BINARY_PREFIXES) or kind in _BINARY_TYPES)


def is_markup(content_type: str) -> bool:
    kind = essence(content_type)
    return kind in _MARKUP_TYPES or kind.endswith("+xml")


def is_html(content_type: str) -> bool:
    return essence(content_type) == "text/html"


_URL_NOISE = re.compile(r"[\x00-\x20]")


def _javascript_url(value: str) -> bool:
    # Browsers drop tabs and newlines anywhere in a URL and spaces and controls around it.
    return _URL_NOISE.sub("", value[:256]).lower().startswith("javascript:")


class _Markup(HTMLParser):
    """One pass over a markup text: a password field, script, a connecting ``<link>``, the
    iframes' ``srcdoc`` documents, and the code in it for the runtime checks (script text
    and ``on*`` attributes; style text and attributes)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.password = False
        self.script = False
        self.javascript_url = False
        self.hint = False
        self.code: list[str] = []
        self.styles: list[str] = []
        self.srcdocs: list[str] = []
        self._inside: str | None = None

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "script":
            self.script = True
        if tag in ("script", "style"):
            self._inside = tag
        for name, value in attrs:
            value = value or ""
            if tag == "input" and name == "type" and value.strip().lower() == "password":
                self.password = True
            if tag == "link" and name == "rel" and _LINK_HINTS & set(value.lower().split()):
                self.hint = True
            if name == "srcdoc":
                self.srcdocs.append(value)
            if name.startswith("on"):
                self.script = True
                self.code.append(value)
            elif name == "style":
                self.styles.append(value)
            elif value and _javascript_url(value):
                self.script = True
                self.javascript_url = True

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.handle_starttag(tag, attrs)
        self._inside = None

    def handle_endtag(self, tag: str) -> None:
        if tag == self._inside:
            self._inside = None

    def handle_data(self, data: str) -> None:
        if self._inside == "script":
            self.code.append(data)
        elif self._inside == "style":
            self.styles.append(data)

    def masks(self) -> bool:
        """Whether its scripts make a password field or its code masks text."""
        return any(_RUNTIME_PASSWORD.search(code) or _TEXT_SECURITY.search(code)
                   for code in self.code) or any(_TEXT_SECURITY.search(css) for css in self.styles)


def _markup(text: str, depth: int = 0) -> _Markup:
    """The markup read, with every iframe ``srcdoc`` inside it read again down to
    `_SRCDOC_DEPTH` and merged in: a ``srcdoc`` is a document of its own."""
    reader = _Markup()
    try:
        reader.feed(text)
        reader.close()
    except Exception:  # what was read before the parser gave up still counts
        pass
    if depth < _SRCDOC_DEPTH:
        for inner in reader.srcdocs:
            found = _markup(inner, depth + 1)
            reader.password = reader.password or found.password
            reader.script = reader.script or found.script
            reader.javascript_url = reader.javascript_url or found.javascript_url
            reader.hint = reader.hint or found.hint
            reader.code += found.code
            reader.styles += found.styles
    return reader


def has_password_field(text: str) -> bool:
    """Whether a markup text holds an ``<input type=password>``, in an iframe's ``srcdoc``
    too."""
    return _markup(text).password


def markup_password(text: str, reader: _Markup | None = None) -> bool:
    """Whether a markup text makes a password field: as parsed, in its raw text, or by code
    anywhere in it (not only what the parser found inside ``<script>``)."""
    reader = reader or _markup(text)
    return (
        reader.password
        or reader.masks()
        or _RAW_PASSWORD.search(text) is not None
        or _RUNTIME_PASSWORD.search(text) is not None
        or _TEXT_SECURITY.search(text) is not None
    )


def connecting_link(text: str, reader: _Markup | None = None) -> bool:
    """Whether a markup text holds a ``<link rel>`` that connects (`_LINK_HINTS`), or names
    preconnect or dns-prefetch anywhere."""
    reader = reader or _markup(text)
    return reader.hint or _RAW_HINT.search(text) is not None


def runtime_password(text: str, kind: str = "js") -> bool:
    """Whether a script (``kind`` js) sets a type to password or masks text like a password
    field, or a stylesheet (``kind`` css) masks text."""
    if _TEXT_SECURITY.search(text):
        return True
    return kind == "js" and _RUNTIME_PASSWORD.search(text) is not None


def _paired(text: str, heads: re.Pattern[str], tails: re.Pattern[str]) -> bool:
    """Whether a ``tails`` match follows a ``heads`` match on the same line, within
    `_SAME_LINE` characters. Each pattern runs once over the text."""
    starts = [match.start() for match in heads.finditer(text)]
    if not starts:
        return False
    for match in tails.finditer(text):
        index = bisect.bisect_right(starts, match.start()) - 1
        if index < 0:
            continue
        start = starts[index]
        if match.start() - start <= _SAME_LINE and text.find("\n", start, match.start()) < 0:
            return True
    return False


def script_risks(text: str) -> set[str]:
    """Which of `RISKS` a text shows: WebRTC, writing the clipboard, or a ClickFix lure
    (a command the visitor is asked to paste into Win+R or a terminal)."""
    found = set()
    if _WEBRTC.search(text):
        found.add("webrtc")
    if _CLIPBOARD.search(text):
        found.add("clipboard")
    if (
        _CLICKFIX.search(text)
        or _paired(text, _POWERSHELL, _POWERSHELL_TAIL)
        or _paired(text, _FETCHER, _PIPE_SHELL)
    ):
        found.add("clickfix")
    if _FRAMES.search(text):
        found.add("frames")
    return found


def _host(url: str) -> str:
    try:
        host = urlsplit(url.strip()).hostname or ""
    except ValueError:
        return ""
    return host.lower()[:253]


def public_blocked(url: str, use: str) -> bool:
    """Whether a visitor's browser refuses ``url`` loaded as ``use``."""
    if url.startswith("//"):
        return True
    try:
        parts = urlsplit(url)
    except ValueError:
        return True
    return parts.scheme.lower() != "https" or (parts.hostname or "").lower() not in (
        PUBLIC_HOSTS.get(use, ())
    )


def blocked_hosts(path: str, text: str) -> list[str]:
    """The hosts a file references that a visitor's browser refuses, in the order found."""
    kind = refs.text_kind(path)
    hosts: list[str] = []
    if kind is not None:
        for url, use in refs.scan(text, kind).external:
            if public_blocked(url, use):
                hosts.append(_host(url))
    hosts += [match.group(1).lower() for match in _MUTABLE_CDN.finditer(text)]
    return [host for host in dict.fromkeys(hosts) if host]


def _value_like(value: str) -> bool:
    if not 12 <= len(value) <= 255 or _PLACEHOLDER.search(value):
        return False
    letters = any(c.isalpha() for c in value)
    digits = any(c.isdigit() for c in value)
    return letters and digits and len(set(value)) >= 6


def find_secrets(text: str, limit: int = MAX_WARNINGS) -> list[tuple[str, int, str]]:
    """``(kind, offset, sample)`` for what looks like a secret in ``text``, at most
    ``limit``, in the order found; kind is ``secret``, ``private_key`` or ``home_path``."""
    found: list[tuple[int, str, str]] = []
    keys: list[tuple[int, str, str]] = []
    for match in _PRIVATE_KEY.finditer(text):
        keys.append((match.start(), "private_key", sample(match.group(0))))
        if len(keys) >= limit:
            break
    found += keys
    homes: list[tuple[int, str, str]] = []
    for match in _HOME.finditer(text):
        if match.group(1).lower() in _ANY_USER:
            continue
        homes.append((match.start(), "home_path", sample(match.group(0))))
        if len(homes) >= limit:
            break
    found += homes
    secrets: list[tuple[int, str, str]] = []
    name_end = -1
    for match in _RUNS.finditer(text):
        if len(secrets) >= limit:
            break
        run = match.group(0)
        start = match.start()
        if name_end >= 0:
            gap = _ASSIGN.match(text, name_end, start)
            name_end = -1
            if gap is not None and gap.end() == start and _value_like(run):
                secrets.append((start, "secret", sample(run)))
                continue
        if len(run) > _MAX_RUN:
            continue
        if len(run) >= 16 and any(key.fullmatch(run) for key in _KEYS):
            secrets.append((start, "secret", sample(run)))
            continue
        if len(run) <= 64 and _SECRET_NAME.search(run.lower()):
            name_end = match.end()
    found += secrets
    found.sort(key=lambda item: item[0])
    return [(kind, offset, shown) for offset, kind, shown in found[:limit]]


#: What blocks a share, the first that applies.
BLOCKERS = ("password_field", "preconnect")


def check_files(files: list[tuple[str, str, bytes]]) -> dict[str, Any]:
    """The check of one version's files, ``(path, content type, bytes)`` each, every file but
    the known binaries read: ``{"blocked": None | "password_field" | "preconnect",
    "warnings": [{"kind", "file", "line", "sample"}], "scripts": bool, "script_risks":
    [reason], "cdn_blocked": [host]}``, at most `MAX_WARNINGS` warnings and `MAX_HOSTS`
    hosts. A file is markup by its type, or by its name, whichever says so."""
    blockers: set[str] = set()
    scripts = False
    risks: set[str] = set()
    hosts: dict[str, None] = {}
    warnings: list[dict[str, Any]] = []
    for path, content_type, data in files:
        if not is_text(content_type):
            continue
        text = data.decode("utf-8", errors="replace")
        if is_markup(content_type) or path.lower().endswith(_MARKUP_EXTENSIONS):
            markup = _markup(text)
            scripts = scripts or markup.script
            if markup_password(text, markup):
                blockers.add("password_field")
            if connecting_link(text, markup):
                blockers.add("preconnect")
            if markup.javascript_url:
                risks.add("frames")
        else:
            kind = refs.text_kind(path)
            if kind in ("js", "css") and runtime_password(text, kind):
                blockers.add("password_field")
        risks |= script_risks(text)
        if len(hosts) < MAX_HOSTS:
            for host in blocked_hosts(path, text):
                hosts.setdefault(host, None)
        room = MAX_WARNINGS - len(warnings)
        if room <= 0:
            continue
        hits = find_secrets(text, room)
        if not hits:
            continue
        for kind, offset, shown in hits:
            line = text.count("\n", 0, offset) + 1
            warnings.append({"kind": kind, "file": path, "line": line, "sample": shown})
    return {
        "blocked": next((name for name in BLOCKERS if name in blockers), None),
        "warnings": warnings,
        "scripts": scripts,
        "script_risks": [risk for risk in RISKS if risk in risks],
        "cdn_blocked": list(hosts)[:MAX_HOSTS],
    }
