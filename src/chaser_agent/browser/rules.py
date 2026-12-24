"""Which sites Chaser may use, and which presses always wait for a person.

Three rules for a site, set only by the person:

- allow: opening it doesn't ask. Sending, buying, posting and deleting still do, every time.
- ask (the default): the first visit in each task asks. After a yes, reading and moving around the site don't,
  but typing into it does.
- block: never opened, and nothing on it is read.

A block covers the site's subdomains too. An allow covers exactly the address it names, so allowing one site
never allows a stranger's page on a shared host.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

RULES = {"allow": "Allowed", "ask": "Asks first", "block": "Blocked"}
SITE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?::\d{1,5})?$|^\[[0-9a-f:]+\](?::\d{1,5})?$")

# Words on a button that mean it sends, buys, posts, deletes, agrees or changes something for other people. Kept wide on
# purpose: a needless question costs a moment, a missed one can't be taken back.
CONSEQUENTIAL = re.compile(
    r"\b(accept|agree|allow|apply|approve|archive|authori[sz]e|bid|book|buy|cancel|charge|checkout|check out|close account|comment|commit|complete|confirm|connect|"
    r"continue to pay\w*|create|deactivate|decline|delete|deploy|deposit|discard|disable|donate|enable|enrol+|erase|finish|follow|grant|import|install|invite|"
    r"join|leave|like|log ?out|merge|order|overwrite|pay|permit|place|post|proceed|publish|purchase|register|reject|release|remove|rename|reply|repost|request|"
    r"reserve|reset|restore|retweet|revoke|rsvp|save|schedule|send|share|sign|sign ?up|sign ?out|submit|subscribe|sync|tip|trade|transfer|trash|tweet|"
    r"unfollow|uninstall|unsubscribe|update|upgrade|upload|vote|withdraw|yes)\b", re.I)
# Fields only the person fills in.
PRIVATE_FIELD = re.compile(r"^(current-password|new-password|one-time-code|cc-.+)$")
PRIVATE_NAME = re.compile(r"\b(password|passcode|pass ?phrase|pin code|one[- ]time code|verification code|2fa|security code|cvv|cvc|card number|sort code|account number|iban|"
                          r"social security|national insurance|passport number|api key|secret key|private key|seed phrase|recovery phrase)\b", re.I)


class SiteRefused(ValueError):
    """An address Chaser won't open. The message is for the person and the model alike."""


def site_of(url: str) -> str:
    """The site a rule is about: the host, without "www.", with its port when it isn't the usual one."""
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").lower()
    if host.startswith("www."):
        host = host[4:]
    if ":" in host:
        host = f"[{host}]"
    usual = {"http": 80, "https": 443}.get(parts.scheme)
    return f"{host}:{parts.port}" if host and parts.port and parts.port != usual else host


def is_this_computer(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_address(url: str, own_ports: frozenset[int] = frozenset()) -> str:
    """A web address Chaser could open, cleaned. Raises SiteRefused for anything else."""
    url = str(url or "").strip()
    if not re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I) or re.match(r"^[\w.-]+:\d+(/|$)", url):
        url = ("http://" if re.match(r"^(localhost|127\.|\[::1\])", url, re.I) else "https://") + url
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise SiteRefused("That isn't a web address.") from exc
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise SiteRefused("Only web pages can be opened: an address starting https:// or http://.")
    if parts.username or parts.password:
        raise SiteRefused("An address with a name or password in it isn't opened.")
    if is_this_computer(url) and (port or (443 if parts.scheme == "https" else 80)) in own_ports:
        raise SiteRefused("Chaser never opens its own controls.")
    if not SITE.fullmatch(site_of(url)):
        raise SiteRefused("That address isn't written in plain letters. Check it, and use its xn-- form if it's right.")
    return url


class SiteRules:
    """The person's rules, in one small file in the private data folder, and what each running task was cleared for."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._cleared: dict[str, set[str]] = {}
        self._rules: dict[str, dict[str, str]] = {}
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            self._rules = {site: row for site, row in saved.items() if SITE.fullmatch(site) and isinstance(row, dict) and row.get("rule") in RULES}
        except (OSError, ValueError, AttributeError):
            pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        staging = self.path.with_name(f"{self.path.name}.{secrets.token_hex(4)}.tmp")
        staging.write_text(json.dumps(self._rules, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8", newline="\n")
        os.replace(staging, self.path)

    def rule(self, site: str) -> dict[str, str]:
        with self._lock:
            host = site
            while host:
                row = self._rules.get(host)
                if row and (host == site or row["rule"] == "block"):
                    return dict(row)
                host = host.partition(".")[2]
        return {"rule": "ask"}

    def set(self, site: str, rule: str, by: str = "") -> dict[str, str]:
        site = site_of(site) if "://" in site else site.strip().lower().removeprefix("www.")
        if not SITE.fullmatch(site):
            raise ValueError("Name a site, for example github.com")
        if rule not in RULES:
            raise ValueError(f"The rule is one of: {', '.join(RULES)}")
        with self._lock:
            if rule == "ask":
                self._rules.pop(site, None)
            else:
                self._rules[site] = {"rule": rule, "set_by": by or "local_operator", "set_at": datetime.now(UTC).date().isoformat()}
            if rule != "allow":  # a running task loses what it was cleared for
                for cleared in self._cleared.values():
                    cleared.difference_update({other for other in cleared if other == site or other.endswith(f".{site}")})
            self._save()
        return {"site": site, **self.rule(site)}

    def list(self) -> list[dict[str, str]]:
        with self._lock:
            return [{"site": site, **row} for site, row in sorted(self._rules.items())]

    # --- One task ----------------------------------------------------------------------------------

    def clear_for(self, session_id: str, site: str) -> None:
        with self._lock:
            self._cleared.setdefault(session_id, set()).add(site)

    def standing(self, session_id: str, site: str) -> str:
        """block, allow, cleared (a yes in this task) or ask."""
        rule = self.rule(site)["rule"]
        if rule != "ask":
            return rule
        with self._lock:
            return "cleared" if site in self._cleared.get(session_id, set()) else "ask"

    def forget_session(self, session_id: str) -> None:
        with self._lock:
            self._cleared.pop(session_id, None)

    def covered_by(self, site: str) -> str:
        row = self.rule(site)
        return f"your rule: {site} allowed, set by {row['set_by']} on {row['set_at']}" if row["rule"] == "allow" else "your yes earlier in this task"


def always_asks(element: dict[str, Any]) -> str:
    """Why pressing this always waits for a person, or "" when it's only moving around the page."""
    name = str(element.get("name") or "")
    if element.get("search"):
        return ""
    if element.get("submit"):
        return "it sends what's in the form"
    if not name.strip():
        return "it has no name, so Chaser can't tell what it does"
    found = CONSEQUENTIAL.search(name)
    # A plain link goes to a page, and pages have titles like "How to save money". Only a short one that starts with the verb asks.
    if found and not (element.get("kind") == "link" and (found.start() > 0 or len(name.split()) > 4)):
        return "it may send, buy, change or remove something"
    return ""


def private_field(element: dict[str, Any]) -> bool:
    """Passwords, codes and card or identity numbers: the person types those, never Chaser."""
    return (element.get("kind") == "password" or bool(PRIVATE_FIELD.match(str(element.get("autocomplete") or "")))
            or bool(PRIVATE_NAME.search(str(element.get("name") or ""))))
