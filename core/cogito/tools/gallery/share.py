"""Sharing a page on the local network, or over the internet through a tunnel (APP-ONLY).

The local network: one small HTTP server per core, started when the first page is shared,
bound to this machine's LAN address on a port the system picks. Each share is a path holding
a 128-bit random token (W3C TAG, "Good Practices for Capability URLs", 2014, read
2026-12-01), and it always serves the page's latest version, so a shared link follows the
model's updates (Claude Code shares the latest version too:
code.claude.com/docs/en/artifacts.md, read 2026-12-01). Plain http on a LAN address is not
a secure context, and a firewall may block the port; nothing here changes a firewall.

The internet (design cogito-lab research/2026-12-01-artifacts/TUNNEL.md, section 9 after
the security review): a second server, on 127.0.0.1 only, that a Cloudflare Quick Tunnel
points at (`TunnelLike`, built by cli.py from `setup/tunnel.py`, which this layer may not
import). Its tokens are its own, fresh on every start, and each share serves the version the
person shared, pinned by the digest of every file, never a later one. A visitor gets a
wrapper Cogito writes, with a banner, and the page inside a sandboxed iframe. By default the
page runs no script at all (``sandbox=""`` and `PUBLIC_STATIC_CSP`): it loads only its own
files and the public style and font hosts, and cannot touch the clipboard, keep storage,
submit a form or leave its frame. The person may allow scripts
for one share; then a script can send what a visitor types to any server and reveal the
visitor's address, and `GUARD_SCRIPT`, put first in every html file, only makes WebRTC and
clipboard writes harder (best effort, never a guarantee). Each file is pinned with the type
its name gives, and a start or an update names the check the person saw (its ``snapshot``),
so what is shared is the bytes that were checked. Every share expires; an unknown
token, a stopped or expired share and an unknown file get the same 404. Requests are
limited per visitor (an IPv6 one by its /64) and per share; no visitor address is kept, only
a keyed hash of it for one minute, and a count of openings.

Both servers answer GET and HEAD only, refuse a request with a body, close the connection
after every answer (Python's server does not read a GET's body, so a kept connection behind
a proxy could be desynced: cogito-lab notes/tunnel-security.md), and serve nothing but the
recorded files of the pages they share. Text files of 1 KiB or more are sent gzipped to a
client that asks, compressed once and kept by digest. The window shows a QR code (`qr.py`).
"""

from __future__ import annotations

import base64
import contextlib
import gzip
import hashlib
import html
import ipaddress
import json
import logging
import re
import secrets
import socket
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit

from cogito.errors import CogitoError

from . import qr, refs, scan
from .store import PageStore, content_type

log = logging.getLogger(__name__)

#: Seconds a connection may sit idle or send slowly.
SOCKET_TIMEOUT = 10
#: Connections served at once, per server; past it a new one is closed at once, before any
#: token check, so a flood of connections cannot hold a thread each.
MAX_CONNECTIONS = 32
GZIP_MIN_BYTES = 1024
#: The most compressed bytes kept, in total.
GZIP_CACHE_BYTES = 32 * 1024 * 1024
_NOT_FOUND = b"Not found\n"
_ROBOTS = b"User-agent: *\nDisallow: /\n"
_PRIVATE = tuple(
    ipaddress.ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")
)
#: Documentation addresses (RFC 5737): never answered, so connecting a UDP socket to one
#: only asks the kernel which local address its default route would use.
_PROBES = ("192.0.2.1", "198.51.100.1")
_TEXT_TYPES = (
    "text/", "application/json", "application/xml", "image/svg+xml", "application/wasm",
    "model/gltf+json",
)

#: Features no shared page may use, on both servers (MDN's Permissions-Policy directives,
#: read 2026-12-01; there is no single deny-all token).
DENIED_FEATURES = (
    "camera", "microphone", "geolocation", "clipboard-read", "clipboard-write",
    "display-capture", "payment", "usb", "serial", "hid", "bluetooth", "midi", "fullscreen",
    "web-share", "publickey-credentials-get", "screen-wake-lock", "xr-spatial-tracking",
    "picture-in-picture",
)
PERMISSIONS_POLICY = ", ".join(f"{feature}=()" for feature in DENIED_FEATURES)

# -- the internet share's choices (TUNNEL.md section 4) -------------------------------------

#: Internet shares live at once.
MAX_PUBLIC = 5
#: How long an internet share may last, in hours.
PUBLIC_HOURS = (1, 24)
#: How often expired shares are ended without a request.
SWEEP_SECONDS = 15.0
#: Requests a minute from one visitor, over every share.
VISITOR_REQUESTS = 120
#: Requests a minute to one share, from everyone.
SHARE_REQUESTS = 1500
#: Bytes an hour one share may send.
SHARE_BYTES = 512 * 1024 * 1024
#: Visitors whose counts are kept; past it the oldest is forgotten.
MAX_VISITORS = 4096
#: A Quick Tunnel's address, as the share accepts it.
TUNNEL_URL = re.compile(r"^https://[a-z0-9-]{1,63}\.trycloudflare\.com$")

#: The line above every page a visitor opens.
BANNER = (
    "Compartido desde Cogito · Contenido generado por IA, sin verificar · "
    "No escribas contraseñas ni datos personales"
)
_WRAPPER_STYLE = (
    "html,body{margin:0;height:100%;background:#fff}"
    "body{display:flex;flex-direction:column;font:13px/1.4 system-ui,-apple-system,"
    "'Segoe UI',sans-serif}"
    ".banner{flex:none;padding:6px 12px;background:#1f2937;color:#f9fafb;text-align:center}"
    "iframe{flex:1;border:0;width:100%;min-height:0}"
)
_STYLE_HASH = base64.b64encode(hashlib.sha256(_WRAPPER_STYLE.encode()).digest()).decode()
WRAPPER_CSP = (
    f"default-src 'none'; style-src 'sha256-{_STYLE_HASH}'; img-src data:; frame-src 'self'; "
    "child-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
#: A shared page's files when it runs no script (the default): no script, no worker, no
#: network but its own files and the public style and font hosts, framed only by the
#: wrapper, and sandboxed with nothing allowed.
PUBLIC_STATIC_CSP = (
    "default-src 'none'; script-src 'none'; worker-src 'none'; connect-src 'none'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdnjs.cloudflare.com; "
    "font-src 'self' data: https://fonts.gstatic.com https://cdnjs.cloudflare.com; "
    "img-src 'self' data: blob:; media-src 'self' data:; frame-src 'none'; child-src 'none'; "
    "form-action 'none'; base-uri 'none'; object-src 'none'; frame-ancestors 'self'; sandbox"
)
#: A shared page's html files when the person allowed scripts: the immutable CDNs only (no
#: cdn.jsdelivr.net, unpkg.com or cdn.tailwindcss.com, whose files can change under a pinned
#: share), no frames.
#: ``connect-src 'self'`` does not keep a script off the network: WebRTC ignores CSP.
PUBLIC_SCRIPT_CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline' 'unsafe-eval' "
    "https://cdnjs.cloudflare.com https://code.jquery.com; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdnjs.cloudflare.com; "
    "font-src 'self' data: https://fonts.gstatic.com https://cdnjs.cloudflare.com; "
    "img-src 'self' data: blob:; media-src 'self' data: blob:; connect-src 'self'; "
    "worker-src 'self'; frame-src 'none'; child-src 'none'; form-action 'none'; "
    "base-uri 'none'; object-src 'none'; frame-ancestors 'self'; sandbox allow-scripts"
)
#: A type a browser may open as a document besides markup (`scan.is_markup`). Every document
#: type but html is served with `PUBLIC_STATIC_CSP`, since `GUARD_SCRIPT` goes into html only.
_PDF = "application/pdf"
#: Put first in every html file of a share that runs scripts (after a leading BOM and
#: doctype), the same bytes every time. Best effort, as TUNNEL.md section 9 says. First, with
#: the DOM functions it needs taken before any page script can replace them, a
#: MutationObserver on the document removes every iframe, frame, object and embed as soon as
#: it is connected (the page's CSP has ``frame-src 'none'``, so they have no use) and every
#: ``<link rel>`` that connects (preconnect, dns-prefetch, prerender, prefetch), which CSP
#: does not govern; every new shadow root is watched the same way, and ``setHTMLUnsafe`` and
#: ``Document.parseHTMLUnsafe`` throw. The DOM's insertion methods refuse such an element,
#: or markup that builds one, before it is connected, and ``rel``, ``setAttribute('rel')``,
#: ``relList`` and a ``rel`` Attr refuse those tokens. Then it deletes WebRTC's constructors
#: from the page and from every child window it can reach (through ``contentWindow``,
#: ``contentDocument`` and the insertion methods, and on every frame load), turns
#: ``execCommand('copy'|'cut')`` into a no-op returning false, hides ``navigator.clipboard``,
#: stops ``copy`` and ``cut`` events before any page listener, and gives a page that saves
#: state an in-memory storage for the visit, where the sandbox makes reading storage throw. A
#: determined page can still find a way around it.
GUARD_SCRIPT = (
    '<script>(function(){"use strict";'
    "var W=window,O=Object,D=O.defineProperty,G=O.getOwnPropertyDescriptor,A=Reflect.apply,"
    "S=String,"
    "P=function(c,k){try{var p=W[c]&&W[c].prototype,g=p&&G(p,k);return g?g.value||g.get:null}"
    "catch(e){return null}},"
    'QD=P("Document","querySelectorAll"),QF=P("DocumentFragment","querySelectorAll"),'
    'QE=P("Element","querySelectorAll"),MT=P("Element","matches"),RM=P("Element","remove"),'
    'NL=P("NodeList","length"),NT=P("Node","nodeType"),AN=P("Attr","name"),'
    'AV=P("Attr","value"),RT=RegExp.prototype.test,SP=S.prototype.split,'
    "LC=S.prototype.toLowerCase,SL=Array.prototype.slice,MO=W.MutationObserver,"
    "OB=MO&&MO.prototype.observe,"
    'K="iframe,frame,object,embed,link[rel~=preconnect i],link[rel~=dns-prefetch i],'
    'link[rel~=prerender i],link[rel~=prefetch i]",'
    "HINT=/^(?:preconnect|dns-prefetch|prerender|prefetch)$/i,BAD=/<(?:i?frame|object|embed)/i,"
    "LINK=/<link/i,LOOSE=/preconnect|dns-prefetch|prerender|prefetch|&/i,SPACE=/[\\t\\n\\f\\r ]+/;"
    "function t(r,s){try{return A(RT,r,[s])}catch(e){return true}}"
    "function low(v){return A(LC,S(v),[])}"
    "function isNode(x){try{A(NT,x,[]);return true}catch(e){return false}}"
    "function q(r){var f=[QD,QF,QE];for(var i=0;i<3;i++){if(f[i])try{return A(f[i],r,[K])}"
    "catch(e){}}return null}"
    "function zap(r){var l=q(r),n=0;if(!l)return;try{n=A(NL,l,[])}catch(e){}"
    "for(var i=0;i<n;i++){try{A(RM,l[i],[])}catch(e){}}}"
    "function hit(n){try{return A(MT,n,[K])}catch(e){return false}}"
    "function hints(v){var s=A(SP,S(v),[SPACE]);for(var i=0;i<s.length;i++)"
    "if(t(HINT,s[i]))return true;return false}"
    "function isRel(n){var s=A(SP,low(n),[\":\"]);return s[s.length-1]==\"rel\"}"
    "function markup(s){return t(BAD,s)||(t(LINK,s)&&t(LOOSE,s))}"
    "function watch(r){zap(r);if(!MO||!OB)return;try{var o=O.create(null);o.childList=true;"
    'o.subtree=true;o.attributes=true;o.attributeFilter=["rel"];'
    "A(OB,new MO(function(){zap(r)}),[r,o])}catch(e){}}"
    "watch(W.document);"
    "function each(a,f){for(var i=0;i<a.length;i++)f(a[i])}"
    # Which argument of an insertion method is parsed as markup: -1 all, -2 none.
    'function mk(k){return k=="insertAdjacentHTML"?1:k=="write"||k=="writeln"?-1:'
    'k=="innerHTML"||k=="outerHTML"||k=="setHTML"?0:-2}'
    "function vet(k,a){var m=mk(k);for(var i=0;i<a.length;i++){var x=a[i];"
    "if(isNode(x)){if(hit(x))return false;zap(x)}"
    "else if(m==-1||m==i){x=a[i]=S(x);if(markup(x))return false}}return true}"
    'var N=["RTCPeerConnection","webkitRTCPeerConnection","RTCDataChannel","RTCIceTransport",'
    '"RTCSctpTransport","RTCSessionDescription","RTCIceCandidate"],'
    'seen=typeof WeakSet=="function"?new WeakSet():null;'
    "function lock(o,k,d){try{d.configurable=false;D(o,k,d)}catch(e){}}"
    'function no(){throw new TypeError("not allowed in a shared page")}'
    "function sweep(w){var n=0;try{n=w.length}catch(e){}"
    "for(var i=0;i<n;i++){try{arm(w[i]);sweep(w[i])}catch(e){}}}"
    "function all(){sweep(W)}"
    "function call(p,k,bad){var g=p&&G(p,k);if(!g||typeof g.value!=\"function\")return;"
    "var f=g.value;lock(p,k,{enumerable:g.enumerable,writable:false,value:function(){"
    "var a=A(SL,arguments,[]);if(bad(a,this))return;return A(f,this,a)}})}"
    "function set(p,k,bad){var g=p&&G(p,k);if(!g||!g.set)return;var s=g.set;"
    "lock(p,k,{enumerable:g.enumerable,get:g.get,set:function(v){v=S(v);"
    "if(!bad(v,this))A(s,this,[v])}})}"
    "function attr(x){try{return isRel(A(AN,x,[]))&&hints(A(AV,x,[]))}catch(e){return false}}"
    "function arm(w){var d;try{d=w.document;if(!d)return;"
    "if(seen){if(seen.has(d))return;seen.add(d)}}catch(e){return}"
    'var L=G(w,"length");if(L&&L.get)lock(w,"length",{enumerable:L.enumerable,get:L.get});'
    "for(var i=0;i<N.length;i++){try{delete w[N[i]]}catch(e){}}"
    "var E=w.Element&&w.Element.prototype,R=w.ShadowRoot&&w.ShadowRoot.prototype;"
    'each([E,R,w.Document],function(o){if(o)lock(o,o==w.Document?"parseHTMLUnsafe":'
    '"setHTMLUnsafe",{writable:false,value:no})});'
    'var sh=E&&G(E,"attachShadow");if(sh&&typeof sh.value=="function"){var make=sh.value;'
    'lock(E,"attachShadow",{enumerable:sh.enumerable,writable:false,value:function(){'
    "var r=A(make,this,A(SL,arguments,[]));watch(r);return r}})}"
    'call(E,"setAttribute",function(a){if(a.length<2)return false;a[0]=S(a[0]);a[1]=S(a[1]);'
    "return isRel(a[0])&&hints(a[1])});"
    'call(E,"setAttributeNS",function(a){if(a.length<3)return false;a[1]=S(a[1]);a[2]=S(a[2]);'
    "return isRel(a[1])&&hints(a[2])});"
    'each(["setAttributeNode","setAttributeNodeNS"],function(k){call(E,k,function(a){'
    "return attr(a[0])})});"
    "var M=w.NamedNodeMap&&w.NamedNodeMap.prototype;"
    'each(["setNamedItem","setNamedItemNS"],function(k){call(M,k,function(a){'
    "return attr(a[0])})});"
    'set(w.Attr&&w.Attr.prototype,"value",function(v,x){try{return isRel(A(AN,x,[]))&&hints(v)}'
    "catch(e){return false}});"
    'set(w.HTMLLinkElement&&w.HTMLLinkElement.prototype,"rel",hints);'
    "var T=w.DOMTokenList&&w.DOMTokenList.prototype;"
    'call(T,"add",function(a){var b=false;for(var i=0;i<a.length;i++){a[i]=S(a[i]);'
    "b=b||hints(a[i])}return b});"
    'call(T,"toggle",function(a){a[0]=S(a[0]);return hints(a[0])});'
    'call(T,"replace",function(a){a[1]=S(a[1]);return hints(a[1])});'
    'set(T,"value",hints);'
    'each(["HTMLIFrameElement","HTMLFrameElement","HTMLObjectElement"],function(c){'
    "var p=w[c]&&w[c].prototype;if(!p)return;"
    'each(["contentWindow","contentDocument"],function(k){var g=G(p,k);'
    "if(!g||!g.get)return;var get=g.get;lock(p,k,{enumerable:g.enumerable,get:function(){"
    'var r=A(get,this,[]);try{if(r)arm(k=="contentWindow"?r:r.defaultView)}catch(e){}'
    "return r}})})});"
    "function hook(c,names){var p=w[c]&&w[c].prototype;if(!p)return;"
    "each(names,function(k){var g=G(p,k);if(!g)return;"
    'if(typeof g.value=="function"){var f=g.value;lock(p,k,{enumerable:g.enumerable,'
    "writable:false,value:function(){var a=A(SL,arguments,[]);if(!vet(k,a))return;"
    "try{return A(f,this,a)}finally{all()}}})}"
    "else if(g.set){var s=g.set;lock(p,k,{enumerable:g.enumerable,get:g.get,"
    "set:function(v){var a=[v];if(!vet(k,a))return;try{A(s,this,a)}finally{all()}}})}})}"
    'hook("Node",["appendChild","insertBefore","replaceChild"]);'
    'hook("Element",["append","prepend","before","after","replaceWith","replaceChildren",'
    '"insertAdjacentElement","insertAdjacentHTML","innerHTML","outerHTML","setHTML",'
    '"moveBefore"]);'
    'hook("CharacterData",["before","after","replaceWith"]);'
    'hook("Document",["write","writeln","append","prepend","replaceChildren","moveBefore",'
    '"body"]);'
    'hook("DocumentFragment",["append","prepend","replaceChildren","moveBefore"]);'
    'hook("ShadowRoot",["innerHTML","setHTML"]);'
    'hook("Range",["insertNode","surroundContents"]);'
    'var x=w.Document&&w.Document.prototype,ex=x&&G(x,"execCommand");'
    'if(ex&&typeof ex.value=="function"){var run=ex.value;lock(x,"execCommand",'
    "{enumerable:ex.enumerable,writable:false,value:function(){var a=A(SL,arguments,[]),"
    'k=low(a[0]);a[0]=k;if(k=="copy"||k=="cut")return false;'
    'if(k=="inserthtml"){a[2]=S(a[2]);if(markup(a[2]))return false}'
    "try{return A(run,this,a)}finally{all()}}})}"
    "var nv=w.Navigator&&w.Navigator.prototype;"
    'if(nv&&G(nv,"clipboard"))lock(nv,"clipboard",{enumerable:true,get:function(){'
    "return undefined}});"
    "function stop(e){e.stopImmediatePropagation()}"
    'try{w.addEventListener("copy",stop,true);w.addEventListener("cut",stop,true)}catch(e){}'
    'try{d.addEventListener("load",all,true)}catch(e){}}'
    "arm(W);"
    "function m(){var d=O.create(null);return{get length(){return O.keys(d).length},"
    "key:function(i){var k=O.keys(d);return i<k.length?k[i]:null},"
    "getItem:function(k){k=String(k);return k in d?d[k]:null},"
    "setItem:function(k,v){d[String(k)]=String(v)},"
    "removeItem:function(k){delete d[String(k)]},"
    "clear:function(){d=O.create(null)}}}"
    '["localStorage","sessionStorage"].forEach(function(n){try{W[n].length}catch(e){'
    "try{D(W,n,{value:m(),configurable:true})}catch(f){}}})})();</script>"
)
_GUARD_BYTES = GUARD_SCRIPT.encode()
#: Where `GUARD_SCRIPT` goes: after a UTF-8 BOM and a doctype (with the blank space before
#: it), else at byte 0. Anchored and bounded, so one attempt at the start, never a search.
_LEAD = re.compile(
    rb"(?:\xef\xbb\xbf)?(?:[ \t\r\n\f]{0,4096}<!doctype[^>]{0,1024}>)?", re.IGNORECASE
)


class NoNetwork(CogitoError):
    kind = "no_network"


class BindFailed(CogitoError):
    kind = "bind_failed"


class PasswordField(CogitoError):
    kind = "password_field"


class Preconnect(CogitoError):
    """The page's markup makes visitors connect to a host CSP does not govern
    (``<link rel=preconnect>`` and its kin)."""

    kind = "preconnect"


class Changed(CogitoError):
    """The version's files are not the ones the person checked: ``check`` is the check of
    what is there now."""

    kind = "changed"

    def __init__(self, check: dict[str, Any]) -> None:
        super().__init__("the page changed since it was checked")
        self.check = dict(check)


class TooMany(CogitoError):
    kind = "too_many"


class UnknownVersion(CogitoError):
    kind = "unknown_version"


class NotShared(CogitoError):
    kind = "not_shared"


class Unavailable(CogitoError):
    kind = "unavailable"


class TunnelMissing(CogitoError):
    kind = "tunnel_missing"


class TunnelFailed(CogitoError):
    """The tunnel gave no link. ``reason`` is the tunnel's own short id when it named one
    (``rate_limited``, ``exited``, ``timeout``, ...), else empty."""

    kind = "tunnel_failed"

    def __init__(self, detail: str, reason: str = "") -> None:
        super().__init__(detail)
        self.detail = detail
        self.reason = reason


class ScriptsRefused(CogitoError):
    """The person asked for scripts, and the page's files show WebRTC, the clipboard or a
    ClickFix lure (`scan.RISKS`)."""

    kind = "scripts_refused"

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("the page's scripts are not shared: " + ", ".join(reasons))
        self.reasons = list(reasons)


class NeedsAck(CogitoError):
    """A new version for a live link holds what looks like a secret, and the person has not
    seen it yet."""

    kind = "needs_ack"

    def __init__(self, warnings: list[dict[str, Any]]) -> None:
        super().__init__("the version holds what looks like a secret")
        self.warnings = list(warnings)


class TunnelLike(Protocol):
    """What the internet share needs of a tunnel (`setup/tunnel.py`'s `TunnelService`).
    It may also have `confirmed() -> bool`: whether its link was seen answering."""

    url: str | None
    on_exit: Callable[..., None] | None

    def start(self, origin_port: int) -> str: ...

    def stop(self) -> None: ...

    def alive(self) -> bool: ...


_TUNNEL_HOST = re.compile(r"[a-z0-9-]{1,63}\.trycloudflare\.com", re.IGNORECASE)


def _redact(text: str) -> str:
    return _TUNNEL_HOST.sub("<tunnel>", text)[-2000:]


def _private(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.version == 4 and any(ip in net for net in _PRIVATE)


def lan_address() -> str | None:
    """This machine's IPv4 address on the local network, or None."""
    for probe in _PROBES:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                udp.connect((probe, 9))
                address = udp.getsockname()[0]
        except OSError:
            continue
        if _private(address):
            return address
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return None
    for info in infos:
        address = info[4][0]
        if _private(address):
            return address
    return None


def _textual(content_type: str) -> bool:
    return content_type.startswith(_TEXT_TYPES)


def _matches(header: str | None, tags: tuple[str, ...]) -> bool:
    if not header:
        return False
    if header.strip() == "*":
        return True
    for raw in header.split(","):
        tag = raw.strip()
        if tag.startswith("W/"):
            tag = tag[2:]
        if tag in tags:
            return True
    return False


def with_guard(document: bytes) -> bytes:
    """``document`` with `GUARD_SCRIPT` as its first bytes after a leading BOM and doctype.
    Never placed by looking for ``<head``, which a comment or a string could fake."""
    at = _LEAD.match(document).end()  # always matches: every part is optional
    return document[:at] + _GUARD_BYTES + document[at:]


def visitor_key(address: str) -> str:
    """What a visitor is counted by: its address, or for IPv6 its /64, which one machine
    commonly holds whole. An IPv4 address mapped into IPv6 counts as itself."""
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError:
        return address[:64]
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def wrapper(token: str, title: str, scripts: bool = False) -> bytes:
    """The document a visitor opens: the banner, and the page in an iframe sandboxed with
    nothing allowed, or with scripts only when the person allowed them."""
    shown = html.escape(title or "Cogito")
    sandbox = "allow-scripts" if scripts else ""
    return (
        '<!doctype html><html lang="es"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="referrer" content="no-referrer">'
        f"<title>{shown}</title><style>{_WRAPPER_STYLE}</style></head><body>"
        f'<div class="banner" role="note">{html.escape(BANNER)}</div>'
        f'<iframe sandbox="{sandbox}" src="/{token}/p/" referrerpolicy="no-referrer" '
        f'title="{shown}"></iframe></body></html>'
    ).encode()


def _iso(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _GzipCache:
    """Compressed copies by digest, the oldest dropped past the byte bound."""

    def __init__(self, limit: int = GZIP_CACHE_BYTES) -> None:
        self._limit = limit
        self._items: OrderedDict[str, bytes] = OrderedDict()
        self._size = 0
        self._lock = threading.Lock()

    def get(self, digest: str, data: bytes) -> bytes:
        with self._lock:
            found = self._items.get(digest)
            if found is not None:
                self._items.move_to_end(digest)
                return found
        packed = gzip.compress(data, compresslevel=6, mtime=0)
        with self._lock:
            if digest not in self._items and len(packed) <= self._limit:
                self._items[digest] = packed
                self._size += len(packed)
                while self._size > self._limit:
                    _, dropped = self._items.popitem(last=False)
                    self._size -= len(dropped)
        return packed

    def __len__(self) -> int:
        return len(self._items)


class _Window:
    """A count over the last ``seconds``, kept by whole seconds so it stays small."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.buckets: deque[list[float]] = deque()
        self.total = 0.0

    def _prune(self, now: float) -> None:
        while self.buckets and self.buckets[0][0] <= now - self.seconds:
            self.total -= self.buckets.popleft()[1]

    def exceeds(self, now: float, amount: float, limit: float) -> bool:
        self._prune(now)
        return self.total + amount > limit

    def add(self, now: float, amount: float) -> None:
        second = float(int(now))
        if self.buckets and self.buckets[-1][0] == second:
            self.buckets[-1][1] += amount
        else:
            self.buckets.append([second, amount])
        self.total += amount


@dataclass(frozen=True, slots=True)
class _Pinned:
    """A file of a shared version as it was checked: only bytes with this digest are sent."""

    sha256: str
    size: int
    type: str


@dataclass(slots=True)
class _Public:
    root: Path
    page_id: str
    token: str
    version: int
    entry: str
    title: str
    expires: float
    url: str
    qr: dict[str, Any]
    scripts: bool = False
    pinned: dict[str, _Pinned] | None = None
    views: int = 0
    requests: _Window | None = None
    sent: _Window | None = None

    def answer(self, ready: bool = True) -> dict[str, Any]:
        # `ready` is false while a new link was not yet seen answering through Cloudflare.
        return {
            "url": self.url, "qr": self.qr, "expires": _iso(self.expires),
            "version": self.version, "views": self.views, "scripts": self.scripts,
            "ready": ready,
        }


class _Handler(BaseHTTPRequestHandler):
    """What both servers share: GET and HEAD only, no body, the connection closed after
    every answer, and the headers every answer carries."""

    protocol_version = "HTTP/1.1"
    server_version = "Cogito"
    sys_version = ""
    timeout = SOCKET_TIMEOUT
    server: _Server
    #: Sent with every answer of this server, before the answer's own headers.
    defaults: dict[str, str] = {}

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def __getattr__(self, name: str) -> Callable[[], None]:
        # Every method but GET and HEAD gets 405 (BaseHTTPRequestHandler looks up do_X).
        if name.startswith("do_"):
            return self._refuse
        raise AttributeError(name)

    def _has_body(self) -> bool:
        if self.headers.get("Transfer-Encoding") is not None:
            return True
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) > 1:
            return True
        if not lengths:
            return False
        value = lengths[0].strip()
        return not value.isdigit() or int(value) > 0

    def _refuse(self) -> None:
        if self._has_body():
            self._bad()
            return
        self._send(405, b"Method not allowed\n", "text/plain; charset=utf-8", allow=True)

    def _bad(self) -> None:
        body = self.command != "HEAD"
        self._send(400, b"Bad request\n", "text/plain; charset=utf-8", body=body)

    def do_GET(self) -> None:  # noqa: N802
        if self._has_body():
            self._bad()
            return
        self._answer(body=True)

    def do_HEAD(self) -> None:  # noqa: N802
        if self._has_body():
            self._bad()
            return
        self._answer(body=False)

    def _answer(self, *, body: bool) -> None:
        raise NotImplementedError

    def _headers(self, headers: dict[str, str] | None) -> None:
        merged = dict(self.defaults)
        merged.update(headers or {})
        merged["X-DNS-Prefetch-Control"] = "off"
        merged["Permissions-Policy"] = PERMISSIONS_POLICY
        merged["Connection"] = "close"
        for key, value in merged.items():
            self.send_header(key, value)
        self.close_connection = True
        self.end_headers()

    def _send(
        self,
        status: int,
        data: bytes,
        content_type: str,
        *,
        body: bool = True,
        headers: dict[str, str] | None = None,
        allow: bool = False,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if allow:
            self.send_header("Allow", "GET, HEAD")
        self._headers(headers)
        if body and data:
            self.wfile.write(data)

    def _not_modified(self, headers: dict[str, str]) -> None:
        self.send_response(304)
        self._headers(headers)

    def _missing(self, body: bool) -> None:
        self._send(404, _NOT_FOUND, "text/plain; charset=utf-8", body=body)

    def _file(
        self,
        *,
        body: bool,
        store: PageStore,
        page_id: str,
        version: int | None,
        path: str | None,
        headers: dict[str, str],
    ) -> None:
        """Answer one recorded file of a version (the latest for None), with ETag, 304 and
        gzip."""
        asked = self.headers.get("If-None-Match")
        # Read the bytes in the same pass unless the answer may be a 304.
        found = store.serve(page_id, version, path, body=not asked)
        if found is None:
            self._missing(body)
            return
        digest = found.sha256
        tags = (f'"{digest}"', f'"{digest}.gz"')
        headers = dict(headers)
        textual = _textual(found.type) and found.size >= GZIP_MIN_BYTES
        if textual:
            headers["Vary"] = "Accept-Encoding"
        packed = textual and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()
        headers["ETag"] = tags[1] if packed else tags[0]
        if _matches(asked, tags):
            self._not_modified(headers)
            return
        full = found if found.data is not None else store.serve(page_id, version, path, body=True)
        if full is None or full.data is None or full.sha256 != found.sha256:
            self._missing(body)
            return
        data = full.data
        if packed:
            data = self.server.service.gzip.get(digest, data)
            headers["Content-Encoding"] = "gzip"
        self._send(200, data, full.type, body=body, headers=headers)

    def _too_many(self, body: bool) -> None:
        self._send(
            429, b"Too many requests\n", "text/plain; charset=utf-8", body=body,
            headers={"Retry-After": "60"},
        )


class _LanHandler(_Handler):
    """The local network's server: the latest version of each shared page."""

    defaults = {
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex",
        "Cache-Control": "no-cache",
    }

    def _answer(self, *, body: bool) -> None:
        try:
            target = urlsplit(self.path).path
        except ValueError:
            self._missing(body)
            return
        if target == "/robots.txt":
            self._send(200, _ROBOTS, "text/plain; charset=utf-8", body=body)
            return
        token, slash, rest = target.lstrip("/").partition("/")
        share = self.server.service.find(token)
        if share is None:
            self._missing(body)
            return
        if not slash:
            self._send(
                301, b"", "text/plain; charset=utf-8", body=body, headers={"Location": f"/{token}/"}
            )
            return
        path = unquote(rest) if rest else None
        if path is not None and not refs.is_published_path(path):
            self._missing(body)
            return
        root, page_id = share
        self._file(
            body=body, store=self.server.service.store(root), page_id=page_id, version=None,
            path=path, headers={"Content-Security-Policy": refs.PAGE_CSP},
        )


class _PublicHandler(_Handler):
    """The internet's server, behind the tunnel: a wrapper per share and the files of the
    version it pins."""

    defaults = {
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow",
        "Cache-Control": "no-store",
    }

    def _visitor(self) -> str:
        # Trusted only because this server listens on loopback: the one peer is cloudflared,
        # which sets the header to the visitor's address.
        forwarded = (self.headers.get("CF-Connecting-IP") or "").strip()
        if forwarded and len(forwarded) <= 64:
            return visitor_key(forwarded)
        return visitor_key(str(self.client_address[0]))

    def _answer(self, *, body: bool) -> None:
        service = self.server.service
        if not service.visitor_allowed(self._visitor()):
            self._too_many(body)
            return
        try:
            target = urlsplit(self.path).path
        except ValueError:
            self._missing(body)
            return
        if target == "/robots.txt":
            self._send(200, _ROBOTS, "text/plain; charset=utf-8", body=body)
            return
        token, slash, rest = target.lstrip("/").partition("/")
        share = service.find_public(token) if slash else None
        if share is None:
            self._missing(body)
            return
        if not service.share_allowed(share):
            self._too_many(body)
            return
        if rest == "":
            if body:
                service.count_view(token)
            self._send(
                200, wrapper(token, share.title, share.scripts), "text/html; charset=utf-8",
                body=body,
                headers={
                    "Content-Security-Policy": WRAPPER_CSP,
                    "X-Frame-Options": "DENY",
                    "Cross-Origin-Opener-Policy": "same-origin",
                },
            )
            return
        if rest == "p/":
            path = share.entry
        elif rest.startswith("p/"):
            path = unquote(rest[2:])
            if not refs.is_published_path(path):
                self._missing(body)
                return
        else:
            self._missing(body)
            return
        self._pinned_file(share, path, body=body)

    def _pinned_file(self, share: _Public, path: str, *, body: bool) -> None:
        """One file of the share's version, only as it was pinned: its size and type, and
        bytes that hash to its digest. HEAD and a 304 read no bytes; a GET is refused before
        any are read when they would pass the share's byte budget."""
        service = self.server.service
        pinned = (share.pinned or {}).get(path)
        if pinned is None:
            self._missing(body)
            return
        html_file = scan.is_html(pinned.type)
        document = scan.is_markup(pinned.type) or scan.essence(pinned.type) == _PDF
        # Shown only inside the wrapper, never opened as a page of its own.
        if document and (self.headers.get("Sec-Fetch-Dest") or "").strip().lower() == "document":
            self._missing(body)
            return
        guarded = share.scripts and html_file
        script_csp = share.scripts and (html_file or not document)
        size = pinned.size + (len(_GUARD_BYTES) if guarded else 0)
        digest = f"{pinned.sha256}-g" if guarded else pinned.sha256
        tags = (f'"{digest}"', f'"{digest}.gz"')
        headers = {
            "Content-Security-Policy": PUBLIC_SCRIPT_CSP if script_csp else PUBLIC_STATIC_CSP,
            "Access-Control-Allow-Origin": "*",
            "Cross-Origin-Resource-Policy": "cross-origin",
        }
        textual = _textual(pinned.type) and size >= GZIP_MIN_BYTES
        if textual:
            headers["Vary"] = "Accept-Encoding"
        packed = (
            body and textual and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()
        )
        headers["ETag"] = tags[1] if packed else tags[0]
        store = service.store(share.root)
        asked = self.headers.get("If-None-Match")
        if not body or _matches(asked, tags):
            found = store.serve(share.page_id, share.version, path, body=False)
            if found is None or not _same(found, pinned):
                self._missing(body)
                return
            if _matches(asked, tags):
                self._not_modified(headers)
                return
            self.send_response(200)
            self.send_header("Content-Type", pinned.type)
            self.send_header("Content-Length", str(size))
            self._headers(headers)
            return
        if not service.spend(share, size):
            self._too_many(body)
            return
        found = store.serve(share.page_id, share.version, path, body=True)
        if found is None or found.data is None or not _same(found, pinned):
            self._missing(body)
            return
        data = with_guard(found.data) if guarded else found.data
        if packed:
            data = service.gzip.get(digest, data)
            headers["Content-Encoding"] = "gzip"
        self._send(200, data, pinned.type, body=True, headers=headers)


def snapshot_id(pinned: dict[str, _Pinned]) -> str:
    """The name of a pin: sha256 over its sorted ``(path, sha256, bytes, type)`` rows."""
    rows = sorted([path, item.sha256, item.size, item.type] for path, item in pinned.items())
    encoded = json.dumps(rows, separators=(",", ":"), ensure_ascii=True).encode()
    return hashlib.sha256(encoded).hexdigest()


def _same(found: Any, pinned: _Pinned) -> bool:
    """Whether what the store has now is the file as pinned (the store checks the bytes
    against its record's digest when it reads them)."""
    return found.sha256 == pinned.sha256 and found.size == pinned.size and found.type == pinned.type


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    service: ShareService

    def __init__(self, address: tuple[str, int], handler: type[_Handler]) -> None:
        super().__init__(address, handler)
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._clients: set[socket.socket] = set()
        self._clients_lock = threading.Lock()

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        with self._clients_lock:
            self._clients.add(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._release(request)
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release(request)

    def _release(self, request: Any) -> None:
        with self._clients_lock:
            if request not in self._clients:
                return
            self._clients.discard(request)
        self._slots.release()

    def close_clients(self) -> None:
        """End every open connection, so no handler keeps serving after a stop."""
        with self._clients_lock:
            clients = list(self._clients)
        for client in clients:
            with contextlib.suppress(OSError):
                client.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                client.close()


def _start_server(server: _Server, name: str) -> threading.Thread:
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.2}, name=name, daemon=True
    )
    thread.start()
    return thread


def _stop_server(server: _Server | None, thread: threading.Thread | None) -> None:
    if server is None:
        return
    try:
        server.shutdown()
    finally:
        server.server_close()
        server.close_clients()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=5)


class ShareService:
    """The core's shares, keyed by (project root, page id): on the local network
    (`start`), and over the internet (`start_public`) when a tunnel was given.

    ``on_public_end(project_root, page_id, reason)`` is told when an internet share ends by
    itself: ``expired``, or ``tunnel_stopped`` when the tunnel exited. ``clock`` is the wall
    clock in seconds, for expiry and the rate limits."""

    def __init__(
        self,
        *,
        address: Callable[[], str | None] = lan_address,
        tunnel: TunnelLike | None = None,
        on_public_end: Callable[[Path, str, str], None] | None = None,
        clock: Callable[[], float] = time.time,
        sweep_seconds: float = SWEEP_SECONDS,
    ) -> None:
        self._address = address
        self._lock = threading.Lock()
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._by_page: dict[tuple[str, str], str] = {}
        self._by_token: dict[str, tuple[Path, str]] = {}
        self._stores: dict[str, PageStore] = {}
        self._codes: dict[str, dict[str, Any]] = {}
        self.gzip = _GzipCache()
        # The internet share.
        self.tunnel = tunnel
        self.on_public_end = on_public_end
        self._clock = clock
        self._sweep_seconds = sweep_seconds
        self._public: dict[tuple[str, str], _Public] = {}
        self._public_tokens: dict[str, _Public] = {}
        self._public_server: _Server | None = None
        self._public_thread: threading.Thread | None = None
        self._sweeper: threading.Thread | None = None
        self._sweep_stop = threading.Event()
        #: Serializes starting and stopping the tunnel; never held with `_lock` waited on.
        self._tunnel_lock = threading.Lock()
        self._tunnel_port: int | None = None
        #: Internet starts in progress: the tunnel is not stopped under them.
        self._pending = 0
        #: Bumped by `stop_all`, so a start that was waiting on the tunnel knows.
        self._epoch = 0
        #: Bumped per project root by `stop_project`, for the same reason: one core serves
        #: every project the window opens, and leaving one stops only its shares.
        self._root_epochs: dict[str, int] = {}
        self._rate_lock = threading.Lock()
        self._salt = secrets.token_bytes(16)
        self._visitors: OrderedDict[bytes, _Window] = OrderedDict()
        if tunnel is not None:
            tunnel.on_exit = self._tunnel_exited

    # -- what the handlers ask -----------------------------------------------------------

    def find(self, token: str) -> tuple[Path, str] | None:
        if not token:
            return None
        with self._lock:
            return self._by_token.get(token)

    def store(self, root: Path) -> PageStore:
        key = str(root)
        with self._lock:
            store = self._stores.get(key)
            if store is None:
                store = self._stores[key] = PageStore(root)
            return store

    def find_public(self, token: str) -> _Public | None:
        """The live internet share ``token`` names; an expired one is ended here."""
        if not token:
            return None
        with self._lock:
            share = self._public_tokens.get(token)
            if share is None:
                return None
            if share.expires > self._clock():
                return share
            self._drop_public(share)
            idle = not self._public and not self._pending
        self._ended([share], "expired")
        if idle:
            self._teardown_later()
        return None

    def count_view(self, token: str) -> None:
        with self._lock:
            share = self._public_tokens.get(token)
            if share is not None:
                share.views += 1

    def visitor_allowed(self, visitor: str) -> bool:
        """One more request from ``visitor``, unless it passed `VISITOR_REQUESTS` a minute.
        Kept by a keyed hash, never the address itself."""
        key = hashlib.blake2b(visitor.encode(), key=self._salt, digest_size=16).digest()
        now = self._clock()
        with self._rate_lock:
            window = self._visitors.get(key)
            if window is None:
                window = self._visitors[key] = _Window(60)
                while len(self._visitors) > MAX_VISITORS:
                    self._visitors.popitem(last=False)
            else:
                self._visitors.move_to_end(key)
            if window.exceeds(now, 1, VISITOR_REQUESTS):
                return False
            window.add(now, 1)
            return True

    def share_allowed(self, share: _Public) -> bool:
        """One more request to ``share``, unless it passed `SHARE_REQUESTS` a minute."""
        if share.requests is None:
            return False
        now = self._clock()
        with self._rate_lock:
            if share.requests.exceeds(now, 1, SHARE_REQUESTS):
                return False
            share.requests.add(now, 1)
            return True

    def spend(self, share: _Public, size: int) -> bool:
        """Whether ``size`` more bytes fit in the share's `SHARE_BYTES` an hour; counted when
        they do."""
        if share.sent is None:
            return False
        now = self._clock()
        with self._rate_lock:
            if share.sent.exceeds(now, size, SHARE_BYTES):
                return False
            share.sent.add(now, size)
            return True

    # -- the local network ---------------------------------------------------------------

    @staticmethod
    def _key(project_root: Path, page_id: str) -> tuple[str, str]:
        return str(Path(project_root)), page_id

    def _ensure_server(self, address: str | None) -> _Server:
        """The server, on ``address``. Called with the lock held."""
        if address is None:
            raise NoNetwork("this computer has no local network address")
        if self._server is not None and self._server.server_address[0] == address:
            return self._server
        self._stop_server()
        try:
            server = _Server((address, 0), _LanHandler)
        except OSError as exc:
            raise BindFailed(f"could not listen on {address}: {exc}") from exc
        server.service = self
        self._server, self._thread = server, _start_server(server, "cogito-share")
        return server

    def _stop_server(self) -> None:
        server, thread = self._server, self._thread
        self._server = self._thread = None
        _stop_server(server, thread)

    def _url(self, server: _Server, token: str) -> str:
        host, port = server.server_address[:2]
        return f"http://{host}:{port}/{token}/"

    def _code(self, url: str) -> dict[str, Any]:
        """The QR code for ``url``. Called with the lock held."""
        code = self._codes.get(url)
        if code is None:
            encoded = qr.encode(url)
            code = self._codes[url] = {"size": encoded.size, "bits": encoded.bits()}
        return code

    def _new_token(self) -> str:
        """A token neither server uses. Called with the lock held."""
        while True:
            token = secrets.token_urlsafe(16)
            if token not in self._by_token and token not in self._public_tokens:
                return token

    def start(self, project_root: Path, page_id: str) -> dict[str, Any]:
        """Share the page (again, the same link when it is already shared):
        ``{"url", "address", "port", "qr": {"size", "bits"}}``. Raises `NoNetwork` or
        `BindFailed`."""
        key = self._key(project_root, page_id)
        # Found before the lock: it may wait seconds on a name lookup, and every request the
        # share server answers needs the lock.
        address = self._address()
        with self._lock:
            server = self._ensure_server(address)
            token = self._by_page.get(key)
            if token is None:
                token = self._new_token()
                self._by_page[key] = token
                self._by_token[token] = (Path(project_root), page_id)
            url = self._url(server, token)
            host, port = server.server_address[:2]
            code = self._code(url)
        return {"url": url, "address": host, "port": port, "qr": code}

    def url(self, project_root: Path, page_id: str) -> str | None:
        with self._lock:
            token = self._by_page.get(self._key(project_root, page_id))
            if token is None or self._server is None:
                return None
            return self._url(self._server, token)

    def stop(self, project_root: Path, page_id: str) -> None:
        with self._lock:
            token = self._by_page.pop(self._key(project_root, page_id), None)
            if token is not None:
                self._by_token.pop(token, None)
            if not self._by_page:
                self._stop_server()

    # -- the internet --------------------------------------------------------------------

    def _version(self, project_root: Path, page_id: str, version: int | None):
        store = self.store(Path(project_root))
        record = store.record(page_id)
        if record is None:
            raise UnknownVersion(f"no page {page_id}")
        found = store.version(record, version)
        if found is None:
            raise UnknownVersion(f"page {page_id} has no version {version}")
        return store, record, found

    @staticmethod
    def _snapshot(
        store: PageStore, page_id: str, version: dict[str, Any]
    ) -> tuple[list[tuple[str, str, bytes]], dict[str, _Pinned], list[dict[str, Any]]]:
        """The version's files as read now, for the check (all but the known binaries), every
        file pinned by its recorded digest and the type its name gives (`store.content_type`,
        never the recorded one), and a warning for each file left out because its recorded
        type is not that one. A scanned file that cannot be read now is left out of both, so
        bytes nobody checked are never sent."""
        texts: list[tuple[str, str, bytes]] = []
        pinned: dict[str, _Pinned] = {}
        mismatched: list[dict[str, Any]] = []
        for item in version["files"]:
            fixed = content_type(item["path"])
            if item["type"] != fixed:
                mismatched.append({"kind": "type_mismatch", "file": item["path"], "line": 0,
                                   "sample": scan.sample(str(item["type"]))})
                continue
            entry = _Pinned(sha256=item["sha256"], size=item["bytes"], type=fixed)
            if scan.is_text(fixed):
                data = store.read(page_id, version["n"], item["path"])
                if data is None or hashlib.sha256(data).hexdigest() != entry.sha256:
                    continue
                texts.append((item["path"], fixed, data))
            pinned[item["path"]] = entry
        return texts, pinned, mismatched

    def _checked(self, project_root: Path, page_id: str, version: int | None):
        """``(version, check, pinned)`` for a version: the check (`check_public`'s answer)
        and the pin come from the same bytes, and the check's ``snapshot`` names the pin."""
        store, record, found = self._version(project_root, page_id, version)
        texts, pinned, mismatched = self._snapshot(store, page_id, found)
        checked = scan.check_files(texts)
        warnings = (mismatched + checked["warnings"])[: scan.MAX_WARNINGS]
        answer = {
            "version": found["n"],
            "title": record["title"],
            "files": len(found["files"]),
            "bytes": found["bytes"],
            "blocked": checked["blocked"],
            "warnings": warnings,
            "scripts": checked["scripts"],
            "script_risks": checked["script_risks"],
            "cdn_blocked": checked["cdn_blocked"],
            "snapshot": snapshot_id(pinned),
        }
        return found, answer, pinned

    def check_public(
        self, project_root: Path, page_id: str, version: int | None = None
    ) -> dict[str, Any]:
        """What the person sees before sharing version ``version`` (the latest for None)
        over the internet: ``{"version", "title", "files", "bytes", "blocked", "warnings",
        "scripts", "script_risks", "cdn_blocked", "snapshot"}``. ``snapshot`` names the
        files as checked; a start or an update must bring it back. Raises
        `UnknownVersion`."""
        return self._checked(project_root, page_id, version)[1]

    @staticmethod
    def _seen(checked: dict[str, Any], snapshot: str | None) -> bool:
        """Whether the person saw this check: None for a caller that asks no snapshot.
        Raises `Changed` when the snapshot is not this one."""
        if snapshot is None:
            return False
        if snapshot != checked["snapshot"]:
            raise Changed(checked)
        return True

    @staticmethod
    def _refuse(checked: dict[str, Any], scripts: bool) -> None:
        if checked["blocked"] == "password_field":
            raise PasswordField("the page has a password field")
        if checked["blocked"] == "preconnect":
            raise Preconnect("the page makes visitors connect to another host")
        if checked["blocked"] is not None:
            raise PasswordField(f"the page is blocked: {checked['blocked']}")
        if scripts and checked["script_risks"]:
            raise ScriptsRefused(checked["script_risks"])

    def _tunnel_ready(self) -> bool:
        """Whether the tunnel's link was seen answering; true for a tunnel that cannot say."""
        confirmed = getattr(self.tunnel, "confirmed", None)
        if not callable(confirmed):
            return True
        try:
            return bool(confirmed())
        except Exception:  # noqa: BLE001 - a status read never breaks a share
            return True

    def public(self, project_root: Path, page_id: str) -> dict[str, Any] | None:
        """The page's live internet share, or None."""
        key = self._key(project_root, page_id)
        with self._lock:
            share = self._public.get(key)
            if share is None:
                return None
            token = share.token
        if self.find_public(token) is None:
            return None
        with self._lock:
            return share.answer(self._tunnel_ready())

    def start_public(
        self, project_root: Path, page_id: str, *, version: int, hours: int,
        scripts: bool = False, snapshot: str | None = None,
    ) -> dict[str, Any]:
        """Share version ``version`` of the page over the internet for ``hours`` (1 or 24),
        with no script unless ``scripts``: ``{"url", "qr", "expires", "version", "views",
        "scripts"}``. ``snapshot``, the check's, must name the files as they are now (the
        window always sends it). The page already shared answers its live share unchanged.
        Raises `Unavailable`, `UnknownVersion`, `Changed`, `PasswordField`, `Preconnect`,
        `ScriptsRefused`, `TooMany`, `BindFailed`, `TunnelMissing` or `TunnelFailed`."""
        if self.tunnel is None:
            raise Unavailable("internet sharing is not available here")
        if hours not in PUBLIC_HOURS:
            raise ValueError(f"hours must be one of {PUBLIC_HOURS}")
        key = self._key(project_root, page_id)
        live = self.public(project_root, page_id)
        if live is not None:
            return live
        found, checked, pinned = self._checked(project_root, page_id, version)
        self._seen(checked, snapshot)
        self._refuse(checked, scripts)
        with self._lock:
            self._pending += 1
            epoch = self._epoch
            root_epoch = self._root_epochs.get(key[0], 0)
        try:
            with self._tunnel_lock:
                with self._lock:
                    share = self._public.get(key)
                    if share is not None:
                        return share.answer(self._tunnel_ready())
                    if len(self._public) >= MAX_PUBLIC:
                        raise TooMany(f"at most {MAX_PUBLIC} pages are shared over the internet")
                    port = self._ensure_public_server()
                base = self._ensure_tunnel(port)
                if not self.tunnel.alive():
                    raise TunnelFailed("the tunnel stopped while the link was being made")
                with self._lock:
                    if epoch != self._epoch or root_epoch != self._root_epochs.get(key[0], 0):
                        raise Unavailable("sharing was stopped")
                    share = self._public.get(key)
                    if share is not None:
                        return share.answer(self._tunnel_ready())
                    if len(self._public) >= MAX_PUBLIC:
                        raise TooMany(f"at most {MAX_PUBLIC} pages are shared over the internet")
                    token = self._new_token()
                    url = f"{base}/{token}/"
                    share = _Public(
                        root=Path(project_root), page_id=page_id, token=token,
                        version=found["n"], entry=found["entry"], title=checked["title"],
                        expires=self._clock() + hours * 3600, url=url, qr=self._code(url),
                        scripts=bool(scripts), pinned=pinned,
                        requests=_Window(60), sent=_Window(3600),
                    )
                    self._public[key] = share
                    self._public_tokens[token] = share
                    return share.answer(self._tunnel_ready())
        finally:
            with self._lock:
                self._pending -= 1
                idle = not self._public and not self._pending
            if idle:
                self._teardown_if_idle()

    def update_public(
        self, project_root: Path, page_id: str, version: int, *, snapshot: str | None = None,
        acknowledged: bool = False,
    ) -> dict[str, Any]:
        """Publish version ``version`` to the page's live internet link, checked as a first
        share is: a blocker refuses it, scripts the share runs refuse a version with their
        risks, and what looks like a secret needs the check's ``snapshot``, which is the
        person's acknowledgement (``acknowledged`` alone is not one). A snapshot that is not
        the files' now raises `Changed`. Raises `NotShared`, `UnknownVersion`, `Changed`,
        `PasswordField`, `Preconnect`, `ScriptsRefused` or `NeedsAck`."""
        live = self.public(project_root, page_id)
        if live is None:
            raise NotShared("the page is not shared over the internet")
        found, checked, pinned = self._checked(project_root, page_id, version)
        seen = self._seen(checked, snapshot)
        self._refuse(checked, bool(live["scripts"]))
        if checked["warnings"] and not seen:
            raise NeedsAck(checked["warnings"])
        with self._lock:
            share = self._public.get(self._key(project_root, page_id))
            if share is None:
                raise NotShared("the page is not shared over the internet")
            if share.scripts and checked["script_risks"]:
                raise ScriptsRefused(checked["script_risks"])
            share.version, share.entry, share.title = found["n"], found["entry"], checked["title"]
            share.pinned = pinned
            return share.answer(self._tunnel_ready())

    def stop_public(self, project_root: Path, page_id: str) -> None:
        with self._lock:
            share = self._public.get(self._key(project_root, page_id))
            if share is not None:
                self._drop_public(share)
            idle = not self._public and not self._pending
        if idle:
            self._teardown_if_idle()

    def _drop_public(self, share: _Public) -> None:
        """Called with the lock held."""
        self._public.pop(self._key(share.root, share.page_id), None)
        self._public_tokens.pop(share.token, None)

    def _ensure_public_server(self) -> int:
        """The internet server's port, started on 127.0.0.1. Called with the lock held."""
        if self._public_server is None:
            try:
                server = _Server(("127.0.0.1", 0), _PublicHandler)
            except OSError as exc:
                raise BindFailed(f"could not listen on 127.0.0.1: {exc}") from exc
            server.service = self
            self._public_server = server
            self._public_thread = _start_server(server, "cogito-share-public")
            self._sweep_stop = threading.Event()
            self._sweeper = threading.Thread(
                target=self._sweep_loop, args=(self._sweep_stop,), name="cogito-share-expiry",
                daemon=True,
            )
            self._sweeper.start()
        return int(self._public_server.server_address[1])

    def _ensure_tunnel(self, port: int) -> str:
        """The tunnel's base address, started for ``port`` unless it already runs for it.
        Called with `_tunnel_lock` held and `_lock` not held."""
        tunnel = self.tunnel
        assert tunnel is not None
        if tunnel.alive() and tunnel.url and self._tunnel_port == port:
            base = tunnel.url
        else:
            if tunnel.alive():
                tunnel.stop()
            tunnel.on_exit = self._tunnel_exited
            self._tunnel_port = None
            try:
                base = tunnel.start(port)
            except Exception as exc:
                name = type(exc).__name__
                if getattr(exc, "kind", "") == "tunnel_missing" or name == "TunnelMissing":
                    raise TunnelMissing("cloudflared is not installed") from exc
                said = str(exc) or name
                lines = getattr(exc, "detail", "")
                reason = getattr(exc, "reason", "")
                raise TunnelFailed(
                    _redact(f"{said}\n{lines}" if lines else said),
                    reason if isinstance(reason, str) else "",
                ) from exc
            self._tunnel_port = port
        base = (base or "").rstrip("/")
        if not TUNNEL_URL.match(base):
            with contextlib.suppress(Exception):
                tunnel.stop()
            self._tunnel_port = None
            raise TunnelFailed(
                "the tunnel gave an address that is not a Quick Tunnel's", "bad_hostname",
            )
        return base

    def _sweep_loop(self, stop: threading.Event) -> None:
        while not stop.wait(self._sweep_seconds):
            self.sweep()

    def sweep(self) -> None:
        """End every expired internet share now."""
        now = self._clock()
        with self._lock:
            expired = [share for share in self._public.values() if share.expires <= now]
            for share in expired:
                self._drop_public(share)
            idle = bool(expired) and not self._public and not self._pending
        self._ended(expired, "expired")
        if idle:
            self._teardown_later()

    def _tunnel_exited(self, *_: Any) -> None:
        """The tunnel's process ended without being stopped: every internet link is gone."""
        with self._lock:
            ended = list(self._public.values())
            for share in ended:
                self._drop_public(share)
            self._tunnel_port = None
            idle = not self._pending
        self._ended(ended, "tunnel_stopped")
        if idle:
            self._teardown_later()

    def _ended(self, shares: list[_Public], reason: str) -> None:
        if self.on_public_end is None:
            return
        for share in shares:
            try:
                self.on_public_end(share.root, share.page_id, reason)
            except Exception:  # a listener's failure never stops the share service
                log.exception("on_public_end failed")

    def _teardown_later(self) -> None:
        threading.Thread(
            target=self._teardown_if_idle, name="cogito-share-public-stop", daemon=True
        ).start()

    def _teardown_if_idle(self) -> None:
        """With no internet share and none starting: the tunnel first, then the server."""
        with self._tunnel_lock:
            with self._lock:
                if self._public or self._pending:
                    return
                server, thread = self._public_server, self._public_thread
                sweeper, stop = self._sweeper, self._sweep_stop
                self._public_server = self._public_thread = self._sweeper = None
            self._stop_tunnel()
        stop.set()
        _stop_server(server, thread)
        if sweeper is not None and sweeper is not threading.current_thread():
            sweeper.join(timeout=5)

    def _stop_tunnel(self) -> None:
        self._tunnel_port = None
        if self.tunnel is None:
            return
        try:
            self.tunnel.stop()
        except Exception:
            log.exception("stopping the tunnel failed")

    def stop_all_public(self) -> int:
        """End every internet share, the tunnel first, then the internet server; the local
        network's shares stay. The number ended."""
        with self._lock:
            self._epoch += 1
            count = len(self._public)
            self._public.clear()
            self._public_tokens.clear()
            server, thread = self._public_server, self._public_thread
            sweeper, stop = self._sweeper, self._sweep_stop
            self._public_server = self._public_thread = self._sweeper = None
        # Not under `_tunnel_lock`, as in `stop_all`.
        self._stop_tunnel()
        stop.set()
        _stop_server(server, thread)
        if sweeper is not None and sweeper is not threading.current_thread():
            sweeper.join(timeout=5)
        return count

    # -- one project -----------------------------------------------------------------------

    def stop_project(self, project_root: Path) -> dict[str, int]:
        """End every share of one project, on the local network and over the internet: the
        window left it, and one core keeps serving the others. An internet start of it still
        waiting on the tunnel is refused when the tunnel answers. The local server stops with
        its last share, the tunnel and the internet server with theirs. ``{"lan", "internet"}``
        counts what ended."""
        root = self._key(project_root, "")[0]
        with self._lock:
            lan = [key for key in self._by_page if key[0] == root]
            for key in lan:
                token = self._by_page.pop(key)
                self._by_token.pop(token, None)
            if lan and not self._by_page:
                self._stop_server()
            public = [share for key, share in self._public.items() if key[0] == root]
            for share in public:
                self._drop_public(share)
            self._root_epochs[root] = self._root_epochs.get(root, 0) + 1
            idle = bool(public) and not self._public and not self._pending
        if idle:
            self._teardown_if_idle()
        return {"lan": len(lan), "internet": len(public)}

    # -- everything ----------------------------------------------------------------------

    def stop_all(self) -> None:
        """Every share ends: the tunnel first, then both servers."""
        # The tunnel is not stopped under `_tunnel_lock`: a start may hold it while the
        # tunnel starts, and stopping the tunnel is what ends that wait.
        self.stop_all_public()
        with self._lock:
            self._by_page.clear()
            self._by_token.clear()
            self._stop_server()

    def close(self) -> None:
        self.stop_all()
