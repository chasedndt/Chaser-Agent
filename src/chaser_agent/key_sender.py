"""Sends a request that carries a saved key, and decides where each key may go.

The ChaseOS Cloud key has one address, CLOUD, and no setting can change it: whatever CHASEOS_CLOUD_BASE_URL names, the
key goes to CLOUD. A test run that names an address on this computer there keeps the key here, so nothing is sent.

A key for any other provider goes to the address chosen in `chaser model`: https anywhere, plain http only to this
computer, where nothing on the network can read it.

A redirect is never followed, because it could carry the key to another site. It comes back as an HTTPError. The checks
read the values urllib connects with (type, host and selector), not only the address as it is written.
"""

from __future__ import annotations

import os
import re
import urllib.error
import urllib.request
from typing import Any, Mapping
from urllib.parse import unquote, urlsplit

CLOUD = "https://chaseos.ai/api/cloud"
CLOUD_SETTING = "CHASEOS_CLOUD_BASE_URL"
_UNSAFE = re.compile(r"[\x00-\x20\x7f\\]")  # spaces, control characters and backslashes never belong in an address
_SITE = re.compile(r"(?:[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(?::\d{1,5})?")  # a site and maybe a port, never a sign-in in front
_THIS_COMPUTER = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?", re.IGNORECASE)


class AddressRefused(urllib.error.URLError):
    """This key may not go to that address. Nothing was sent."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_: Any, **__: Any) -> None:
        return None


def why_not(address: str) -> str:
    """Why a provider's key can't go to this address, or ''."""
    try:
        return _why_not(urllib.request.Request(address))
    except ValueError:
        return "The address must start with https://"


def _why_not(request: urllib.request.Request) -> str:
    site = request.host or ""
    if _UNSAFE.search(request.full_url) or not _SITE.fullmatch(site):
        return "That isn't a plain web address. Leave out spaces, and any name or password in front of the site"
    if request.type == "https" or request.type == "http" and _THIS_COMPUTER.fullmatch(site):
        return ""
    return "The address must start with https://. Plain http is only for a model on this computer"


def cloud_blocked(environ: Mapping[str, str] | None = None) -> str:
    """Why the ChaseOS Cloud key is not sent on this computer, or ''."""
    named = (os.environ if environ is None else environ).get(CLOUD_SETTING, "").strip()
    site = named.partition("://")[2].partition("/")[0]
    if not _THIS_COMPUTER.fullmatch(site):
        return ""
    return f"{CLOUD_SETTING} names a test address on this computer, so the ChaseOS Cloud key isn't sent. Remove that setting to use ChaseOS Cloud."


def _is_cloud(request: urllib.request.Request) -> bool:
    cloud, path = urlsplit(CLOUD), request.selector.partition("?")[0]
    return ((request.type, request.host) == (cloud.scheme, cloud.netloc) and not _UNSAFE.search(request.full_url)
            and path.startswith(cloud.path + "/") and ".." not in unquote(path))


def send(request: urllib.request.Request, *, cloud: bool = False, timeout: float) -> Any:
    """Open `request`, which carries a key: with `cloud`, the ChaseOS Cloud key. AddressRefused if it may not go there."""
    why = ("" if _is_cloud(request) else f"The ChaseOS Cloud key only goes to {CLOUD}") if cloud else _why_not(request)
    if why:
        raise AddressRefused(why)
    # A request to this computer goes straight there: a proxy could read a key that travels without encryption.
    direct = [urllib.request.ProxyHandler({})] if request.type == "http" else []
    return urllib.request.build_opener(_NoRedirect(), *direct).open(request, timeout=timeout)
