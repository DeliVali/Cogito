"""Whether a model service can be reached at all, for a long turn that waits for the network
to come back instead of ending (`loop.engine`, app only)."""

from __future__ import annotations

import socket
import urllib.request
from urllib.parse import urlparse

from cogito.errors import ServiceError

#: Between two looks, in seconds; the last one repeats.
LOOKS = (2.0, 3.0, 5.0, 10.0, 20.0, 30.0)
#: A turn left for the night still goes on in the morning; after this it ends as a failure.
LONGEST = 6 * 3600.0


def lost(exc: Exception) -> str | None:
    """The address that cannot be reached, when that is why a request failed. None for an
    answer of any kind, a server on this machine (starting it is not a matter of waiting),
    one asked through a proxy, and one that answers now (it failed for another reason)."""
    if not isinstance(exc, ServiceError) or exc.status is not None or not exc.endpoint:
        return None
    address = urlparse(exc.endpoint)
    host = address.hostname or ""
    if not host or host == "localhost" or host.startswith("127.") or host == "::1":
        return None
    if urllib.request.getproxies().get(address.scheme) and not urllib.request.proxy_bypass(host):
        return None
    return None if reachable(exc.endpoint) else exc.endpoint


def reachable(url: str) -> bool:
    address = urlparse(url)
    port = address.port or (443 if address.scheme == "https" else 80)
    try:
        socket.create_connection((address.hostname or "", port), timeout=4.0).close()
    except OSError:
        return False
    return True
