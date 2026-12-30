"""Messaging channels: talk to Chaser from Telegram, Discord, Slack or email, as governed doors rather than open bridges.

- Only allowlisted accounts are heard; everyone else is ignored and noted in the log.
- A message starts or continues a session through the same local API the terminal uses, so every
  approval still stops the work. The approval reaches the person in the same app with the tool, its
  arguments and the first characters of the request's digest; the answer is checked against the
  request that is waiting now and signed "<name> (Telegram)" into the session's hash-chained receipt.
- None needs a public address: Telegram is long-polled; Discord and Slack are read from the bot's direct
  message with each allowed person over their web APIs; email is read over IMAP and answered over SMTP.
  Email counts a sender only when their mail server vouches for them (DKIM or SPF pass), because a From
  line alone can be forged. Tokens and passwords are saved encrypted for this Windows account.
- Photos and image attachments come through as context, saved and hashed into the receipt.

- Each message and reply is kept in a record (delivery.py) until it is dealt with or the app confirms it, so a
  crash, a restart or a lost connection neither loses one nor acts on it twice.

Replies go back only to the account that asked, which is the person's own door; anything a tool
would send anywhere else still needs its own approval.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from chaser_agent import chaser_home, cloud_key
from chaser_agent.agent.visible import visible_text as visible
from chaser_agent.attention import asked_for
from chaser_agent.delivery import Delivery, NotSent, Proof, ServiceDown

PLATFORMS = {
    "telegram": {"label": "Telegram", "env": "TELEGRAM_BOT_TOKEN", "where": "Message @BotFather, send /newbot, copy the token."},
    "discord": {"label": "Discord", "env": "DISCORD_BOT_TOKEN",
                "where": "discord.com/developers/applications → New Application → Bot → Reset Token. Then invite the bot to a server you're in."},
    "slack": {"label": "Slack", "env": "SLACK_BOT_TOKEN",
              "where": "api.slack.com/apps → Create App → OAuth & Permissions: add bot scopes chat:write, im:history, im:write, files:read; install, copy the xoxb- token."},
    "signal": {"label": "Signal", "env": "CHASER_SIGNAL_UNUSED",
               "where": "Run signal-cli-rest-api on this computer (github.com/bbernhard/signal-cli-rest-api) and link it to a Signal number."},
    "matrix": {"label": "Matrix", "env": "MATRIX_ACCESS_TOKEN",
               "where": "Make a Matrix account for Chaser and copy its access token (Element: Settings → Help & About → Access token)."},
    "email": {"label": "Email", "env": "CHASER_EMAIL_PASSWORD",
              "where": "Use an app password from your mail provider (Gmail, Outlook and iCloud all offer them), not your main password."},
}
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
MAX_IMAGE = 3 * 1024 * 1024
WAITING = {"awaiting_human", "awaiting_approval"}
DONE = {"finished", "failed", "cancelled", "budget_stopped", "interrupted"}
YES, NO = {"yes", "y", "approve", "ok"}, {"no", "n", "reject"}
LIMIT = 3500  # most of them cap a message near 4000 characters
ARGS_SHOWN = 6000  # an approval longer than this can't be read properly in a chat, so it is answered in Chaser itself


# --- Tokens and settings ------------------------------------------------------------

def _token_path(platform: str) -> Path:
    return chaser_home.home() / "keys" / f"channel-{platform}.dpapi"


def save_token(platform: str, token: str) -> None:
    token = cloud_key.validate(token)
    target = _token_path(platform)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".partial")
    temporary.write_text(cloud_key._dpapi(token.encode("utf-16-le"), protect=True).hex(), encoding="ascii")
    os.replace(temporary, target)


def load_token(platform: str, environ: dict[str, str] | None = None) -> str:
    environ = os.environ if environ is None else environ
    if environ.get(PLATFORMS[platform]["env"], "").strip():
        return environ[PLATFORMS[platform]["env"]].strip()
    try:
        raw = _token_path(platform).read_text(encoding="ascii").strip()
        return cloud_key._dpapi(bytes.fromhex(raw), protect=False).decode("utf-16-le") if raw else ""
    except (OSError, ValueError, UnicodeError, cloud_key.KeyStoreUnavailable):
        return ""


def forget_token(platform: str) -> None:
    _token_path(platform).unlink(missing_ok=True)


def configured(settings: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The channels set up and switched on, with their allowlists."""
    return {name: value for name, value in (settings.get("channels") or {}).items()
            if name in PLATFORMS and value.get("enabled", True) and value.get("allow")}


# --- HTTP ---------------------------------------------------------------------------

def _request(url: str, *, method: str = "GET", body: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
             timeout: float = 35) -> tuple[int, Any]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:  # noqa: S310 - the platform's own API
            text = reply.read().decode("utf-8")
            return reply.status, json.loads(text) if text else {}
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
        except ValueError:
            return exc.code, {}
    except urllib.error.URLError:
        return 0, {"unsent": True}  # it never got as far as the app
    except (TimeoutError, ConnectionError, OSError, ValueError):
        return 0, {}  # it broke off while waiting for the answer, so the app may have acted on it


def _taken(label: str, status: int, value: Any, ok: bool) -> None:
    """Raise unless the app said it has the message."""
    if ok:
        return
    if status == 0:
        raise NotSent(f"{label} couldn't be reached", unsure=not (isinstance(value, dict) and value.get("unsent")))
    said = str((value or {}).get("description") or (value or {}).get("error") or (value or {}).get("message") or "") if isinstance(value, dict) else ""
    raise NotSent(f"{label} answered HTTP {status}{': ' + said[:160] if said else ''}", unsure=status >= 500, refused=status < 500 and status not in {408, 425, 429})


def _short(once: str) -> str:
    return hashlib.sha256((once or os.urandom(16).hex()).encode("utf-8")).hexdigest()[:24]


@dataclass
class Inbound:
    user: str          # the sender's account id: what the allowlist holds
    chat: str          # where to reply
    text: str = ""
    name: str = ""
    button: str = ""   # Telegram button data, for approvals
    button_id: str = ""
    images: list[dict[str, Any]] = field(default_factory=list)  # {name, media_type, data (base64)}
    key: str = ""             # the app's own id for this message, so reading it twice is noticed
    at: float | None = None   # when it was written, by the app's clock


def _image(name: str, media_type: str, raw: bytes) -> dict[str, Any] | None:
    import base64

    if media_type not in IMAGE_TYPES or not raw or len(raw) > MAX_IMAGE:
        return None
    return {"name": name[:60], "media_type": media_type, "data": base64.b64encode(raw).decode("ascii")}


def _download(url: str, headers: dict[str, str] | None = None) -> bytes:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=30) as reply:  # noqa: S310
            return reply.read(MAX_IMAGE + 1)
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
        return b""


class Telegram:
    """The Bot API over long polling: no webhook, no public address."""

    platform, label = "telegram", "Telegram"

    def __init__(self, token: str, request: Callable[..., tuple[int, Any]] = _request) -> None:
        self.base, self.request, self.offset = f"https://api.telegram.org/bot{token}", request, 0

    def whoami(self) -> tuple[bool, str]:
        status, value = self.request(f"{self.base}/getMe", timeout=15)
        ok = status == 200 and value.get("ok")
        return bool(ok), ("@" + value["result"].get("username", "")) if ok else f"Telegram refused the token (HTTP {status or 'no connection'})."

    def poll(self, wait: int = 25) -> list[Inbound]:
        query = urllib.parse.urlencode({"timeout": wait, "offset": self.offset, "allowed_updates": json.dumps(["message", "callback_query"])})
        status, value = self.request(f"{self.base}/getUpdates?{query}", timeout=wait + 10)
        if status != 200 or not value.get("ok"):
            time.sleep(5)
            return []
        out = []
        for update in value.get("result") or []:
            self.offset = max(self.offset, int(update["update_id"]) + 1)
            if "callback_query" in update:
                query = update["callback_query"]
                sender = query.get("from") or {}
                out.append(Inbound(str(sender.get("id")), str((query.get("message") or {}).get("chat", {}).get("id")), name=sender.get("first_name", ""),
                                   button=query.get("data", ""), button_id=query.get("id", ""), key=str(update["update_id"])))
            elif "message" in update and (update["message"].get("text") or update["message"].get("photo")):
                message = update["message"]
                if message["chat"].get("type", "private") != "private":
                    continue  # a group would show answers and approvals to everyone in it
                sender = message.get("from") or {}
                images = [i for i in [self._photo(message["photo"][-1])] if i] if message.get("photo") else []
                text = message.get("text") or message.get("caption") or ("What's in this picture?" if images else "")
                out.append(Inbound(str(sender.get("id")), str(message["chat"]["id"]), text, sender.get("first_name", ""), images=images,
                                   key=str(update["update_id"]), at=message.get("date")))
        return out

    def _photo(self, photo: dict[str, Any]) -> dict[str, Any] | None:
        status, value = self.request(f"{self.base}/getFile?file_id={urllib.parse.quote(str(photo.get('file_id')))}", timeout=20)
        path = (value.get("result") or {}).get("file_path") if status == 200 else None
        if not path:
            return None
        return _image(Path(path).name, "image/jpeg", _download(self.base.replace("/bot", "/file/bot", 1) + "/" + path))

    def send(self, chat: str, text: str, buttons: list[tuple[str, str]] | None = None, once: str = "") -> Proof:
        body: dict[str, Any] = {"chat_id": chat, "text": text[:LIMIT]}
        if buttons:
            body["reply_markup"] = {"inline_keyboard": [[{"text": label, "callback_data": data} for label, data in buttons]]}
        status, value = self.request(f"{self.base}/sendMessage", method="POST", body=body, timeout=20)
        _taken(self.label, status, value, status == 200 and bool(value.get("ok")))
        result = value.get("result") or {}
        return Proof(str(result.get("message_id") or ""), result.get("date"))

    def acknowledge(self, button_id: str, text: str) -> None:
        if button_id:
            self.request(f"{self.base}/answerCallbackQuery", method="POST", body={"callback_query_id": button_id, "text": text[:180]}, timeout=20)


class Discord:
    """The bot's direct messages with each allowlisted person, read over REST: no gateway connection, no public address."""

    platform, label = "discord", "Discord"
    limit = 1800
    API = "https://discord.com/api/v10"

    def __init__(self, token: str, allow: list[str], request: Callable[..., tuple[int, Any]] = _request, state: dict[str, Any] | None = None) -> None:
        self.headers = {"Authorization": f"Bot {token}", "User-Agent": "DiscordBot (https://chaseos.ai, 1)"}
        self.request, self.allow = request, allow
        self.state = state if state is not None else {}
        self.me = ""

    def whoami(self) -> tuple[bool, str]:
        status, value = self.request(f"{self.API}/users/@me", headers=self.headers, timeout=15)
        if status == 200:
            self.me = str(value.get("id"))
            return True, value.get("username", "")
        return False, f"Discord refused the token (HTTP {status or 'no connection'})."

    def _dm(self, user: str) -> str:
        channels = self.state.setdefault("dm", {})
        if user not in channels:
            status, value = self.request(f"{self.API}/users/@me/channels", method="POST", body={"recipient_id": user}, headers=self.headers, timeout=20)
            if status != 200:
                return ""
            channels[user] = str(value["id"])
        return channels[user]

    def poll(self, wait: int = 3) -> list[Inbound]:
        if not self.me:
            self.whoami()
        out = []
        for user in self.allow:
            channel = self._dm(user)
            if not channel:
                continue
            after = self.state.setdefault("after", {}).get(channel)
            query = f"?limit=20&after={after}" if after else "?limit=1"
            status, rows = self.request(f"{self.API}/channels/{channel}/messages{query}", headers=self.headers, timeout=20)
            if status != 200 or not isinstance(rows, list):
                continue
            for row in sorted(rows, key=lambda r: int(r["id"])):
                self.state["after"][channel] = row["id"]
                author = row.get("author") or {}
                images = [i for a in row.get("attachments") or [] if str(a.get("content_type", "")).split(";")[0] in IMAGE_TYPES
                          for i in [_image(a.get("filename", "image"), a["content_type"].split(";")[0], _download(a["url"]))] if i]
                if after and str(author.get("id")) != self.me and (row.get("content") or images):
                    out.append(Inbound(str(author.get("id")), channel, row.get("content") or "What's in this picture?", author.get("username", ""), images=images,
                                       key=str(row["id"]), at=((int(row["id"]) >> 22) + 1420070400000) / 1000))
            if not after and not rows:
                self.state["after"][channel] = "0"
        time.sleep(wait)
        return out

    def send(self, chat: str, text: str, buttons: list[tuple[str, str]] | None = None, once: str = "") -> Proof:
        if buttons:
            text += "\n\nReply **yes** or **no**."
        # Discord drops a repeat that carries the same nonce, so trying again can't post it twice.
        status, value = self.request(f"{self.API}/channels/{chat}/messages", method="POST", headers=self.headers, timeout=20,
                                     body={"content": text[:self.limit + 90], "nonce": _short(once), "enforce_nonce": True})
        _taken(self.label, status, value, status in {200, 201} and bool((value or {}).get("id")))
        return Proof(str(value["id"]), ((int(value["id"]) >> 22) + 1420070400000) / 1000)

    def acknowledge(self, button_id: str, text: str) -> None:
        return None

    def greet(self, user: str, text: str) -> bool:
        channel = self._dm(user)
        if channel:
            self.send(channel, text)
        return bool(channel)


class Slack:
    """The bot's direct messages with each allowed person, read with the Web API: no Socket Mode, no public address."""

    platform, label = "slack", "Slack"
    API = "https://slack.com/api"

    def __init__(self, token: str, allow: list[str], request: Callable[..., tuple[int, Any]] = _request, state: dict[str, Any] | None = None) -> None:
        self.token, self.allow, self.request = token, allow, request
        self.headers = {"Authorization": f"Bearer {token}"}
        self.state = state if state is not None else {}
        self.me = ""

    def whoami(self) -> tuple[bool, str]:
        status, value = self.request(f"{self.API}/auth.test", method="POST", body={}, headers=self.headers, timeout=15)
        if status == 200 and value.get("ok"):
            self.me = str(value.get("user_id"))
            return True, f"{value.get('user')} in {value.get('team')}"
        return False, f"Slack refused the token ({value.get('error') if isinstance(value, dict) else status})."

    def _dm(self, user: str) -> str:
        channels = self.state.setdefault("dm", {})
        if user not in channels:
            status, value = self.request(f"{self.API}/conversations.open", method="POST", body={"users": user}, headers=self.headers, timeout=20)
            if not (status == 200 and value.get("ok")):
                return ""
            channels[user] = str(value["channel"]["id"])
        return channels[user]

    def poll(self, wait: int = 3) -> list[Inbound]:
        if not self.me:
            self.whoami()
        out = []
        for user in self.allow:
            channel = self._dm(user)
            if not channel:
                continue
            oldest = self.state.setdefault("oldest", {}).get(channel)
            query = urllib.parse.urlencode({"channel": channel, "limit": 20, **({"oldest": oldest} if oldest else {"limit": 1})})
            status, value = self.request(f"{self.API}/conversations.history?{query}", headers=self.headers, timeout=20)
            if not (status == 200 and value.get("ok")):
                continue
            rows = sorted(value.get("messages") or [], key=lambda m: float(m["ts"]))
            for row in rows:
                self.state["oldest"][channel] = row["ts"]
                if oldest and row.get("user") == user and not row.get("bot_id"):
                    images = [i for f in row.get("files") or [] if f.get("mimetype") in IMAGE_TYPES
                              for i in [_image(f.get("name", "image"), f["mimetype"], _download(f["url_private"], self.headers))] if i]
                    out.append(Inbound(user, channel, row.get("text") or "What's in this picture?", user, images=images,
                                       key=f"{channel}:{row['ts']}", at=float(row["ts"])))
            if not oldest and not rows:
                self.state["oldest"][channel] = f"{time.time():.6f}"
        time.sleep(wait)
        return out

    def send(self, chat: str, text: str, buttons: list[tuple[str, str]] | None = None, once: str = "") -> Proof:
        if buttons:
            text += "\n\nReply *yes* or *no*."
        status, value = self.request(f"{self.API}/chat.postMessage", method="POST", body={"channel": chat, "text": text[:LIMIT]}, headers=self.headers, timeout=20)
        _taken(self.label, status, value, status == 200 and bool(value.get("ok")))
        return Proof(str(value.get("ts") or ""), float(value["ts"]) if value.get("ts") else None)

    def acknowledge(self, button_id: str, text: str) -> None:
        return None

    def greet(self, user: str, text: str) -> bool:
        channel = self._dm(user)
        if channel:
            self.send(channel, text)
        return bool(channel)


class Signal:
    """Signal through a signal-cli REST server on this computer: Chaser polls it, nothing listens publicly."""

    platform, label = "signal", "Signal"

    def __init__(self, config: dict[str, Any], allow: list[str], request: Callable[..., tuple[int, Any]] = _request) -> None:
        self.base = str(config.get("base_url") or "http://127.0.0.1:8080").rstrip("/")
        self.number, self.allow, self.request = str(config.get("number") or ""), allow, request

    def whoami(self) -> tuple[bool, str]:
        status, value = self.request(f"{self.base}/v1/about", timeout=10)
        return (True, self.number) if status == 200 else (False, f"No signal-cli REST server answered at {self.base} (HTTP {status or 'no connection'}).")

    def poll(self, wait: int = 3) -> list[Inbound]:
        status, rows = self.request(f"{self.base}/v1/receive/{urllib.parse.quote(self.number)}", timeout=40)
        out = []
        for row in rows if status == 200 and isinstance(rows, list) else []:
            envelope = row.get("envelope") or {}
            sender = str(envelope.get("sourceNumber") or envelope.get("source") or "")
            message = (envelope.get("dataMessage") or {})
            images = []
            for attachment in message.get("attachments") or []:
                kind = str(attachment.get("contentType", "")).split(";")[0]
                if kind in IMAGE_TYPES and attachment.get("id"):
                    image = _image(attachment.get("filename") or "image", kind, _download(f"{self.base}/v1/attachments/{attachment['id']}"))
                    if image:
                        images.append(image)
            text = message.get("message") or ("What's in this picture?" if images else "")
            if sender and text:
                out.append(Inbound(sender, sender, text, envelope.get("sourceName", ""), images=images,
                                   key=f"{sender}:{envelope.get('timestamp') or ''}", at=envelope["timestamp"] / 1000 if envelope.get("timestamp") else None))
        time.sleep(wait)
        return out

    def send(self, chat: str, text: str, buttons: list[tuple[str, str]] | None = None, once: str = "") -> Proof:
        if buttons:
            text += "\n\nReply yes or no."
        status, value = self.request(f"{self.base}/v2/send", method="POST", body={"message": text[:LIMIT], "number": self.number, "recipients": [chat]}, timeout=20)
        _taken(self.label, status, value, status in {200, 201})
        stamp = str((value or {}).get("timestamp") or "") if isinstance(value, dict) else ""
        return Proof(stamp, int(stamp) / 1000 if stamp.isdecimal() else None)

    def acknowledge(self, button_id: str, text: str) -> None:
        return None


class Matrix:
    """A Matrix account for Chaser, read with /sync and answered in the same room. Encrypted rooms aren't read yet."""

    platform, label = "matrix", "Matrix"

    def __init__(self, token: str, config: dict[str, Any], allow: list[str], request: Callable[..., tuple[int, Any]] = _request,
                 state: dict[str, Any] | None = None) -> None:
        self.base = str(config.get("homeserver") or "https://matrix.org").rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"}
        self.allow, self.request = allow, request
        self.state = state if state is not None else {}
        self.me = ""

    def whoami(self) -> tuple[bool, str]:
        status, value = self.request(f"{self.base}/_matrix/client/v3/account/whoami", headers=self.headers, timeout=15)
        if status == 200:
            self.me = str(value.get("user_id"))
            return True, self.me
        return False, f"{self.base} refused the token (HTTP {status or 'no connection'})."

    def poll(self, wait: int = 25) -> list[Inbound]:
        if not self.me:
            self.whoami()
        since = self.state.get("since")
        query = urllib.parse.urlencode({"timeout": wait * 1000 if since else 0, **({"since": since} if since else {})})
        status, value = self.request(f"{self.base}/_matrix/client/v3/sync?{query}", headers=self.headers, timeout=wait + 15)
        if status != 200:
            time.sleep(5)
            return []
        self.state["since"] = value.get("next_batch")
        out = []
        rooms = value.get("rooms") or {}
        for room_id, room in (rooms.get("invite") or {}).items():
            inviter = next((e.get("sender") for e in (room.get("invite_state") or {}).get("events") or [] if e.get("type") == "m.room.member"), None)
            if inviter in self.allow:  # join only rooms an allowed person invited Chaser to
                self.request(f"{self.base}/_matrix/client/v3/join/{urllib.parse.quote(room_id)}", method="POST", body={}, headers=self.headers, timeout=20)
        if not since:
            return []  # the first sync only finds where to start
        for room_id, room in (rooms.get("join") or {}).items():
            for event in (room.get("timeline") or {}).get("events") or []:
                content = event.get("content") or {}
                if event.get("type") == "m.room.message" and event.get("sender") != self.me and content.get("msgtype") == "m.text":
                    out.append(Inbound(str(event.get("sender")), room_id, str(content.get("body") or ""), str(event.get("sender")),
                                       key=str(event.get("event_id") or ""), at=event["origin_server_ts"] / 1000 if event.get("origin_server_ts") else None))
        return out

    def send(self, chat: str, text: str, buttons: list[tuple[str, str]] | None = None, once: str = "") -> Proof:
        if buttons:
            text += "\n\nReply yes or no."
        # The same transaction id is only ever posted once, so trying again can't repeat it.
        status, value = self.request(f"{self.base}/_matrix/client/v3/rooms/{urllib.parse.quote(chat)}/send/m.room.message/{_short(once)}", method="PUT",
                                     body={"msgtype": "m.text", "body": text[:LIMIT]}, headers=self.headers, timeout=20)
        _taken(self.label, status, value, status == 200 and bool((value or {}).get("event_id")))
        return Proof(str(value["event_id"]))

    def acknowledge(self, button_id: str, text: str) -> None:
        return None


# The name each mail provider signs its own check with. Anyone can write such a line into a mail, so only the
# reader's own provider counts, and only the line it added itself, which is always the first.
CHECKED_BY = {"imap.gmail.com": "mx.google.com", "imap.googlemail.com": "mx.google.com", "outlook.office365.com": "", "imap-mail.outlook.com": "",
              "imap.mail.me.com": "icloud.com", "imap.fastmail.com": "messagingengine.com", "imap.mail.yahoo.com": "mail.yahoo.com"}


def sender_vouched(message: Any, address: str, checked_by: str | None = None) -> bool:
    """True when the reader's own mail provider recorded a DKIM or SPF pass for exactly this sender.

    `checked_by` is the name that provider signs its check with, or "" for one that leaves it out. None: not known, so nobody is vouched for.
    """
    found = message.get_all("Authentication-Results") or []
    if checked_by is None or not found:
        return False
    text = " ".join(str(found[0]).lower().split())
    signed, _, rest = text.partition(";")
    signed = signed.split(" ")[0]
    if checked_by:
        name = checked_by.lower()
        if not (signed == name or signed.endswith("." + name)):
            return False
        text = rest
    elif "=" not in signed:  # this provider adds no name, so a line with one isn't its own
        return False
    address = address.lower()
    domain = re.escape(address.rsplit("@", 1)[-1])
    end = r"(?=[\s;,)>]|$)"
    for part in text.split(";"):
        if re.search(r"\bdkim=pass\b", part) and re.search(rf"\bheader\.(?:d={domain}|i=@{domain}){end}", part):
            return True
        if re.search(r"\bspf=pass\b", part) and re.search(rf"\bsmtp\.mailfrom=(?:{re.escape(address)}|{domain}){end}", part):
            return True
    return False


class Email:
    """An inbox Chaser reads over IMAP and answers over SMTP, both over TLS. Only vouched-for allowed senders count."""

    platform, label = "email", "Email"

    def __init__(self, password: str, config: dict[str, Any], allow: list[str], state: dict[str, Any] | None = None,
                 imap_factory: Callable[..., Any] | None = None, smtp_factory: Callable[..., Any] | None = None) -> None:
        import imaplib
        import smtplib

        self.password, self.config, self.allow = password, config, [a.lower() for a in allow]
        self.state = state if state is not None else {}
        self.imap_factory = imap_factory or (lambda: imaplib.IMAP4_SSL(config["imap_host"], int(config.get("imap_port") or 993)))
        self.smtp_factory = smtp_factory or (lambda: smtplib.SMTP_SSL(config["smtp_host"], int(config.get("smtp_port") or 465), timeout=30))
        self.checked_by = config["auth_server"] if config.get("auth_server") else CHECKED_BY.get(str(config.get("imap_host") or "").lower())
        self.read: list[bytes] = []

    def whoami(self) -> tuple[bool, str]:
        try:
            box = self.imap_factory()
            box.login(self.config["address"], self.password)
            box.logout()
            return True, self.config["address"]
        except Exception as exc:  # imaplib raises its own error types
            return False, f"Couldn't sign in to {self.config.get('imap_host')}: {type(exc).__name__}"

    def poll(self, wait: int = 30) -> list[Inbound]:
        import email
        import email.utils

        out = []
        try:
            box = self.imap_factory()
            box.login(self.config["address"], self.password)
            box.select("INBOX")
            _, found = box.uid("SEARCH", None, "UNSEEN")
            for number in (found[0] or b"").split()[:20]:
                _, parts = box.uid("FETCH", number, "(BODY.PEEK[])")  # still unread: settle() marks it once it is safely kept
                message = email.message_from_bytes(parts[0][1])
                address = email.utils.parseaddr(message.get("From", ""))[1].lower()
                if address not in self.allow:
                    continue  # left unread for the person; not ours to answer
                key = str(message.get("Message-ID") or number.decode("ascii", "replace"))
                self.read.append(number)
                if not sender_vouched(message, address, self.checked_by):
                    out.append(Inbound("unverified:" + address, address, "", key=key))
                    continue
                text, images = "", []
                for part in message.walk():
                    kind = part.get_content_type()
                    if kind == "text/plain" and not text:
                        text = (part.get_payload(decode=True) or b"").decode(part.get_content_charset() or "utf-8", errors="replace")
                    elif kind in IMAGE_TYPES:
                        image = _image(part.get_filename() or "image", kind, part.get_payload(decode=True) or b"")
                        if image:
                            images.append(image)
                text = "\n".join(line for line in text.splitlines() if not line.startswith(">")).strip()
                self.threads[address] = {"subject": message.get("Subject", "Chaser"), "id": message.get("Message-ID", "")}
                out.append(Inbound(address, address, text or "What's in this picture?", address, images=images, key=key))
            box.logout()
        except Exception as exc:  # a mail hiccup must not stop the loop
            out.append(Inbound("error", "", f"{type(exc).__name__}"))
        time.sleep(wait)
        return [m for m in out if m.user != "error"]

    @property
    def threads(self) -> dict[str, Any]:
        return self.state.setdefault("threads", {})

    def settle(self) -> None:
        """Mark what was read as read, now that it is kept. If this fails it is read again and recognised."""
        if not self.read:
            return
        box = self.imap_factory()
        box.login(self.config["address"], self.password)
        box.select("INBOX")
        for number in self.read:
            box.uid("STORE", number, "+FLAGS", "(\\Seen)")
        box.logout()
        self.read.clear()

    def send(self, chat: str, text: str, buttons: list[tuple[str, str]] | None = None, once: str = "") -> Proof:
        from email.message import EmailMessage

        thread = self.threads.get(chat, {})
        message = EmailMessage()
        subject = thread.get("subject") or "Chaser"
        message["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
        message["From"], message["To"] = self.config["address"], chat
        message["Message-ID"] = f"<{_short(once)}@{self.config['address'].rsplit('@', 1)[-1]}>"  # a repeat carries the same id
        if thread.get("id"):
            message["In-Reply-To"] = message["References"] = thread["id"]
        if buttons:
            text += f"\n\nTo decide, reply with yes {buttons[0][1].split(':')[-1][:8]} or no {buttons[0][1].split(':')[-1][:8]}."
        message.set_content(text)
        try:
            server = self.smtp_factory()
        except OSError as problem:
            raise NotSent(f"the mail server couldn't be reached ({type(problem).__name__})") from problem
        with server:
            server.login(self.config["address"], self.password)
            server.send_message(message)  # raises unless the server took it
        return Proof(str(message["Message-ID"]))

    def acknowledge(self, button_id: str, text: str) -> None:
        return None


# --- The door ------------------------------------------------------------------------

@dataclass
class Bridge:
    """Turns messages into sessions and sessions back into messages, one conversation per chat."""

    adapter: Any
    allow: list[str]
    call: Callable[[str, str, dict[str, Any] | None], tuple[int, Any]]
    reviewer: str = ""
    log: Callable[[str], None] = lambda _line: None
    state: dict[str, Any] = field(default_factory=dict)
    post: Delivery | None = None  # the record of what came in and what must go out; without one, replies go straight out
    _n: int = 0                   # the message being dealt with, in that record
    _key: str = ""
    _said: int = 0

    @property
    def signer(self) -> str:
        return f"{self.reviewer or 'local_operator'} ({self.adapter.label})"

    def chats(self) -> dict[str, dict[str, Any]]:
        return self.state.setdefault("chats", {})

    def say(self, where: str, text: str, buttons: list[tuple[str, str]] | None = None, key: str = "") -> None:
        """Send something, in as many parts as the app needs. With a record, it is kept until the app confirms it."""
        room = getattr(self.adapter, "limit", LIMIT)
        parts = [text[at:at + room] for at in range(0, len(text), room)] or [text]
        if self.post is None:
            for part in parts[:-1]:
                self.adapter.send(where, part)
            self.adapter.send(where, parts[-1], buttons=buttons)
            return
        if not key:
            self._said += 1
            key = f"{self._key or os.urandom(8).hex()}:{self._said}"
        for n, part in enumerate(parts):
            last = n == len(parts) - 1
            self.post.say(self.adapter.platform, key if last else f"{key}/{n}", where, part, buttons if last else None)

    def ask(self, method: str, route: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        """The service's answer. When it isn't running, whatever this was for waits instead of failing."""
        status, value = self.call(method, route, body)
        if self.post is not None and status == 503 and ((value or {}).get("error") or {}).get("code") == "service_unreachable":
            raise ServiceDown
        return status, value

    def receive(self, messages: list[Inbound]) -> None:
        """Keep what was read before acting on any of it."""
        for message in messages:
            if message.user not in self.allow:
                self.handle(message)  # only notes it in the log; a stranger's words are never kept
                continue
            self.post.take(self.adapter.platform, message.key or os.urandom(8).hex(), message.chat, asdict(message))

    def work(self) -> None:
        """Act on what is kept, oldest first. One that fails is tried again; one that was cut off is never decided twice."""
        for row in self.post.to_do(self.adapter.platform):
            message = Inbound(**row["body"])
            self._n, self._key, self._said = row["n"], f"to:{message.key}", 0
            try:
                if row["acting"]:
                    self.say(message.chat, "I was cut off while passing on your answer, so I haven't used it again. Send /waiting to see whether it still needs you.")
                else:
                    self.handle(message)
                self.post.done(row["n"])
            except ServiceDown:
                self.post.later(row["n"], "Chaser isn't running")
                if row["tries"] == 1:  # not on the first miss: a restart takes a few seconds
                    self.say(message.chat, "Chaser is restarting. I've kept your message and will start on it as soon as it's back.", key=f"{self._key}:kept")
                return
            except Exception as problem:  # noqa: BLE001 - one bad message must not stop the rest, or vanish
                self.log(f"{self.adapter.label}: trouble with a message: {type(problem).__name__}: {problem}")
                if self.post.later(row["n"], f"{type(problem).__name__}: {problem}") >= 4:
                    self.say(message.chat, "Something went wrong with that message and I couldn't start it. Please send it again.", key=f"{self._key}:failed")
                    self.post.done(row["n"], "failed")
            finally:
                self._n, self._key, self._said = 0, "", 0

    def _too_early(self, message: Inbound, chat: dict[str, Any], pending: dict[str, Any]) -> bool:
        """An answer written before this question reached the person was for something else, so it doesn't count."""
        if self.post is None or message.at is None:
            return False
        asked = self.post.sent(self.adapter.platform, f"{chat['session']}:ask:{pending['id']}")
        if asked is not None and message.at >= asked["sent_at"] - 1:
            return False
        chat["asked"] = None  # put it to them (again)
        self.say(message.chat, "You wrote that before this reached you, so I haven't used it as the answer. Please answer the one below.")
        if asked is not None:
            self._put(message.chat, chat, pending, key=f"{chat['session']}:ask:{pending['id']}:{message.key}")
            chat["asked"] = pending["id"]
        return True

    def handle(self, message: Inbound) -> None:
        if message.user.startswith("unverified:"):
            self.log(f"{self.adapter.label}: ignored mail claiming to be {message.user[11:]}: its server didn't vouch for the sender (no DKIM or SPF pass)")
            return
        if message.user not in self.allow:
            self.log(f"{self.adapter.label}: ignored a message from {message.user}, who isn't on the allowlist")
            return
        self.state.setdefault("users", {})[message.user] = message.chat  # where a scheduled run reaches this person
        chat = self.chats().setdefault(message.chat, {"session": None, "seen": 0, "asked": None})
        if message.button:
            self._button(message, chat)
            return
        text = message.text.strip()
        lowered = text.lower()
        if lowered in {"/start", "/help"}:
            self.say(message.chat, "Chaser here. Tell me what you need. /new starts fresh, /waiting shows what needs you, "
                                            "/stop stops the current task, /stopall stops everything. Send a photo to show me something. I'll ask before anything leaves your computer.")
            return
        if lowered == "/new":
            chat.update(session=None, seen=0, asked=None)
            self.say(message.chat, "Fresh conversation. What do you need?")
            return
        if lowered == "/stop" and chat["session"]:
            status, _ = self.ask("POST", f"/v1/agent/sessions/{chat['session']}/cancel", {})
            self.say(message.chat, "Stopped." if status == 202 else "Nothing to stop.")
            return
        if lowered == "/stopall":
            from chaser_agent.chaser_work import stop_everything

            stopped = stop_everything(self.ask)
            self.say(message.chat, f"Stopped {len(stopped)} task(s)." if stopped else "Nothing was running.")
            return
        if lowered == "/waiting":
            self._waiting(message.chat)
            return
        pending = self._pending(chat)
        first, _, rest = lowered.partition(" ")
        if pending and pending.get("kind") == "approval" and (first in YES or first in NO):
            # Email waits longer and threads cross, so there the answer must carry the digest's start.
            if self.adapter.platform == "email" and not (rest.strip() and str(pending.get("digest", "")).startswith(rest.strip()[:8])):
                self.say(message.chat, f"Reply with yes {str(pending.get('digest', ''))[:8]} or no {str(pending.get('digest', ''))[:8]} so I know which request you mean.")
                return
            if self.adapter.platform != "email" and self._too_early(message, chat, pending):
                return
            if first in YES and self._too_long(pending):
                self.say(message.chat, "That request is too long to show here in full, so please say yes to it in Chaser on your computer. You can say no here.")
                return
            self._decide(message.chat, chat, pending, "approve" if first in YES else "reject")
            return
        if pending and pending.get("kind") == "question":
            if self._too_early(message, chat, pending):
                return
            options = pending.get("options") or []
            answer = options[int(text) - 1] if text.isdecimal() and 1 <= int(text) <= len(options) else text
            self._about_to(f"answer {pending['id']}")
            status, value = self.ask("POST", f"/v1/agent/sessions/{chat['session']}/answers", {"question_id": pending["id"], "answer": answer})
            if status != 202:
                self.say(message.chat, f"That didn't go through: {self._error(value)}")
            return
        extra = {"asked_by": self.signer, **({"images": message.images} if message.images else {}),
                 **({"message_key": f"{self.adapter.platform}:{message.key}"} if self.post is not None and message.key else {})}
        if chat["session"]:
            status, value = self.ask("POST", f"/v1/agent/sessions/{chat['session']}/messages", {"message": text, **extra})
            if status == 409:
                self.say(message.chat, "I'm still on the last task. Answer it, or send /stop.")
                return
        else:
            status, value = self.ask("POST", "/v1/agent/sessions", {"message": text, "reasoner": "auto", **extra,
                                                                     "started_by": {"kind": "channel", "name": self.adapter.label}})
            if status == 201:
                chat.update(session=value["id"], seen=0, asked=None)
        if status not in {201, 202}:
            self.say(message.chat, f"I couldn't start that: {self._error(value)}")

    def _about_to(self, what: str) -> None:
        if self.post is not None and self._n:
            self.post.acting(self._n, what)

    @staticmethod
    def _too_long(pending: dict[str, Any]) -> bool:
        return len(visible(json.dumps(pending.get("args") or {}, ensure_ascii=False, indent=1))) > ARGS_SHOWN

    def _pending(self, chat: dict[str, Any]) -> dict[str, Any] | None:
        if not chat.get("session"):
            return None
        status, snap = self.ask("GET", f"/v1/agent/sessions/{chat['session']}", None)
        return snap.get("pending") if status == 200 and snap.get("status") in WAITING else None

    def _button(self, message: Inbound, chat: dict[str, Any]) -> None:
        kind, _, rest = message.button.partition(":")
        approval_id, _, digest = rest.partition(":")
        pending = self._pending(chat)
        if not pending or pending.get("id") != approval_id or not str(pending.get("digest", "")).startswith(digest):
            self.adapter.acknowledge(message.button_id, "That request isn't waiting any more; nothing was decided.")
            return
        if kind == "y" and self._too_long(pending):
            self.adapter.acknowledge(message.button_id, "Too long to show here in full. Please say yes to it in Chaser on your computer.")
            return
        self._decide(message.chat, chat, pending, "approve" if kind == "y" else "reject", button_id=message.button_id)

    def _decide(self, where: str, chat: dict[str, Any], pending: dict[str, Any], decision: str, *, button_id: str = "") -> None:
        self._about_to(f"{decision} {pending['id']}")
        status, value = self.ask("POST", f"/v1/agent/sessions/{chat['session']}/approvals", {
            "approval_id": pending["id"], "digest": pending["digest"], "decision": decision, "decided_by": self.signer})
        word = "Approved" if decision == "approve" else "Rejected"
        text = f"{word}, signed {self.signer}." if status == 202 else f"That didn't go through: {self._error(value)}"
        self.adapter.acknowledge(button_id, text)
        self.say(where, text)

    def _waiting(self, where: str) -> None:
        _, value = self.ask("GET", "/v1/agent/sessions", None)
        rows = [r for r in (value or {}).get("sessions") or [] if r.get("status") in WAITING]
        self.say(where, "Nothing is waiting for you." if not rows else
                          "Waiting for you:\n" + "\n".join(f"• {str(r.get('title') or '').splitlines()[0][:80]}" for r in rows[:10]))

    def chat_for(self, user: str) -> str:
        """Where to reach an allowed account unprompted: the chat they last wrote from, or their direct message."""
        known = (self.state.get("users") or {}).get(user)
        if known:
            return str(known)
        direct = getattr(self.adapter, "_dm", None)
        if direct is not None:
            return direct(user)
        return user if self.adapter.platform in {"telegram", "email", "signal"} else ""

    def _busy(self, chat: dict[str, Any]) -> bool:
        if not chat.get("session"):
            return False
        status, snap = self.ask("GET", f"/v1/agent/sessions/{chat['session']}", None)
        return status == 200 and snap.get("status") not in DONE

    def deliver(self) -> None:
        """Scheduled runs meant for this channel: each becomes its chat's conversation once that chat isn't busy.

        Then the run's steps, approvals and answer arrive like any other session's, an approval still needs a yes
        that is checked against the waiting request and signed by name, and a reply carries the run on. Runs go only
        to allowlisted accounts. A run waiting behind a busy chat keeps working; an approval it needs meanwhile
        waits, and the approval timeout still turns an unanswered one into a no.
        """
        status, value = self.ask("GET", "/v1/agent/sessions", None)
        if status != 200:
            return
        rows = [r for r in reversed((value or {}).get("sessions") or []) if (r.get("delivery") or {}).get("platform") == self.adapter.platform]
        if "delivered" not in self.state:  # a new channel: don't replay old briefings, only runs still going
            self.state["delivered"] = [r["id"] for r in rows if r.get("status") in DONE]
        done, queue = self.state["delivered"], self.state.setdefault("queue", [])
        for row in rows:
            if row["id"] in done:
                continue
            done.append(row["id"])
            to = str(row["delivery"].get("to") or (self.allow[0] if self.allow else ""))
            if to not in self.allow:
                self.log(f"{self.adapter.label}: a scheduled run ({row['id']}) was for {to or 'nobody'}, who isn't on the allowlist; not delivered")
                continue
            where = self.chat_for(to)
            if not where:
                self.log(f"{self.adapter.label}: no conversation with {to} yet, so scheduled run {row['id']} wasn't delivered. Message Chaser there once.")
                continue
            queue.append({"session": row["id"], "chat": where, "name": str((row.get("schedule") or {}).get("name") or row.get("title") or "")[:80]})
        del done[:-200]
        later = []
        for item in queue:
            chat = self.chats().setdefault(item["chat"], {"session": None, "seen": 0, "asked": None})
            if self._busy(chat):
                later.append(item)
                continue
            chat.update(session=item["session"], seen=0, asked=None)
            self.say(item["chat"], f"Scheduled: {item['name']}. Reply to carry on with it, or /new to start fresh.", key=f"{item['session']}:scheduled")
        self.state["queue"] = later

    def follow(self) -> None:
        """Forward what each chat's session did since last time: steps briefly, questions, approvals, the answer."""
        self.deliver()
        for where, chat in self.chats().items():
            if not chat.get("session"):
                continue
            status, page = self.ask("GET", f"/v1/agent/sessions/{chat['session']}/events?after={chat['seen']}", None)
            if status != 200:
                continue
            steps, sid, seen = [], chat["session"], chat["seen"]
            for event in page.get("events") or []:
                seen = event["seq"]
                data, kind = event.get("data") or {}, event.get("type")
                if kind == "tool_started" and data.get("tool") != "update_plan":
                    steps.append(str(data.get("tool")))
                elif kind == "turn_finished":
                    if steps:
                        self.say(where, "Steps: " + ", ".join(steps), key=f"{sid}:steps:{seen}")
                        steps = []
                    self.say(where, str(data.get("answer") or data.get("error") or "Done."), key=f"{sid}:answer:{seen}")
                elif kind == "interrupted":
                    self.say(where, f"{data.get('error') or 'Chaser was cut off during that step.'} Reply to carry on.", key=f"{sid}:cut:{seen}")
            if steps:
                self.say(where, "Working: " + ", ".join(steps), key=f"{sid}:steps:{seen}")
            chat["seen"] = seen  # only now that every reply above is kept
            pending = self._pending(chat)
            if pending and pending.get("id") != chat.get("asked"):
                self._put(where, chat, pending, key=f"{sid}:ask:{pending.get('id')}")
                chat["asked"] = pending.get("id")

    def _put(self, where: str, chat: dict[str, Any], pending: dict[str, Any], *, key: str) -> None:
        """Put a waiting question or approval to the person, with everything they'd be saying yes to."""
        if pending.get("kind") != "approval":
            lines = [f"Chaser asks: {pending.get('question')}", *(f"{n}. {o}" for n, o in enumerate(pending.get("options") or [], 1))]
            self.say(where, "\n".join(lines), key=key)
            return
        args = visible(json.dumps(pending.get("args") or {}, ensure_ascii=False, indent=1))
        digest, long = str(pending.get("digest", "")), self._too_long(pending)
        notes = "".join(f"\n{visible(str(note))}" for note in pending.get("notes") or [])
        warning = (f"\n{notes}" if notes else "") + (f"\n\n{pending['warning']}" if pending.get("warning") else "")
        rest = f"\n…{len(args) - 1500} more characters. It's too long to show here in full, so say yes to it in Chaser on your computer. You can say no here." if long else ""
        no = ("No", f"n:{pending['id']}:{digest[:16]}")
        self.say(where, f"Needs your yes: {visible(asked_for(pending))}\n{pending.get('tool')} {args[:1500] if long else args}{rest}{warning}\n\ndigest {digest[:16]}…, signed {self.signer}",
                 buttons=[no] if long else [("Yes", f"y:{pending['id']}:{digest[:16]}"), no], key=key)

    @staticmethod
    def _error(value: Any) -> str:
        return (((value or {}).get("error") or {}).get("message") or "no answer") if isinstance(value, dict) else str(value)


# --- Running them ---------------------------------------------------------------------

def adapter_for(platform: str, settings: dict[str, Any], state: dict[str, Any]) -> Any:
    token = load_token(platform)
    value = (settings.get("channels") or {}).get(platform, {})
    allow = [str(x) for x in value.get("allow") or []]
    if platform == "telegram":
        return Telegram(token)
    if platform == "slack":
        return Slack(token, allow, state=state.setdefault("slack_adapter", {}))
    if platform == "email":
        return Email(token, value, allow, state=state.setdefault("email_adapter", {}))
    if platform == "signal":
        return Signal(value, allow)
    if platform == "matrix":
        return Matrix(token, value, allow, state=state.setdefault("matrix_adapter", {}))
    return Discord(token, allow, state=state.setdefault("discord", {}))


def _state_path(settings: dict[str, Any]) -> Path:
    return Path(settings["data_dir"]) / "channels" / "state.json"


def record(settings: dict[str, Any]) -> Delivery:
    return Delivery(Path(settings["data_dir"]) / "channels" / "delivery.db")


def _keep_state(path: Path, state: dict[str, Any], lock: threading.Lock) -> None:
    """Replace the file in one move, so a power cut leaves the old one or the new one and never half of either."""
    with lock:
        for _ in range(20):
            try:
                text = json.dumps(state)
                break
            except RuntimeError:  # another channel's thread added to it while it was being read
                time.sleep(0.01)
        else:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".partial")
        partial.write_text(text, encoding="utf-8")
        os.replace(partial, path)


def run(settings: dict[str, Any], call: Callable[[str, str, dict[str, Any] | None], tuple[int, Any]], *, log: Callable[[str], None] = print,
        stop: threading.Event | None = None) -> None:
    """Serve every configured channel until stopped. State (offsets, which chat is which session) survives restarts."""
    stop = stop or threading.Event()
    path = _state_path(settings)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    bridges, lock, post = [], threading.Lock(), None
    for platform, value in configured(settings).items():
        if platform != "signal" and not load_token(platform):
            log(f"{PLATFORMS[platform]['label']}: no token saved; run chaser channels add {platform}")
            continue
        adapter = adapter_for(platform, settings, state)
        if isinstance(adapter, Telegram):
            adapter.offset = int(state.get("telegram_offset") or 0)
        if platform == "email" and adapter.checked_by is None:
            log("Email: nobody will be heard yet, because Chaser doesn't know how your mail server signs its sender checks. "
                "Set auth_server for the email channel to the first word of the Authentication-Results line in a mail you received.")
        post = post or record(settings)
        bridges.append(Bridge(adapter, [str(x) for x in value["allow"]], call, settings.get("reviewer") or "", log, state.setdefault(platform, {}), post))
        log(f"{adapter.label}: listening for {len(value['allow'])} allowed account(s)")
    if not bridges:
        return

    def serve(bridge: Bridge) -> None:
        name, stuck = bridge.adapter.platform, 0
        while not stop.is_set():
            before = copy.deepcopy(getattr(bridge.adapter, "state", None)), getattr(bridge.adapter, "offset", None)
            try:
                bridge.receive(bridge.adapter.poll())
                stuck = 0
            except Exception as exc:  # a channel hiccup must not take Chaser down
                log(f"{bridge.adapter.label}: {type(exc).__name__}: {exc}")
                stuck += 1
                if stuck < 3:  # go back to where it was, so nothing read but not kept is skipped. After that, move past it.
                    if before[0] is not None:
                        bridge.adapter.state.clear()
                        bridge.adapter.state.update(before[0])
                    if before[1] is not None:
                        bridge.adapter.offset = before[1]
                stop.wait(10)
            try:
                if isinstance(bridge.adapter, Telegram):
                    state["telegram_offset"] = bridge.adapter.offset
                _keep_state(path, state, lock)
                getattr(bridge.adapter, "settle", lambda: None)()
                bridge.work()
                bridge.follow()
            except ServiceDown:
                pass  # kept, and tried again on the next round
            except Exception as exc:  # noqa: BLE001
                log(f"{bridge.adapter.label}: {type(exc).__name__}: {exc}")
                stop.wait(10)
            try:  # replies go out even while Chaser itself is restarting
                bridge.post.send_waiting(name, bridge.adapter.send, lambda line: log(f"{bridge.adapter.label}: {line}"))
                _keep_state(path, state, lock)
            except Exception as exc:  # noqa: BLE001
                log(f"{bridge.adapter.label}: {type(exc).__name__}: {exc}")
                stop.wait(10)

    post.tidy()
    threads = [threading.Thread(target=serve, args=(b,), daemon=True, name=f"chaser-{b.adapter.platform}") for b in bridges]
    for thread in threads:
        thread.start()
    while not stop.is_set() and any(t.is_alive() for t in threads):
        stop.wait(1)


def service_caller(settings: dict[str, Any]) -> Callable[[str, str, dict[str, Any] | None], tuple[int, Any]]:
    import argparse

    from chaser_agent import agent_cli

    args = argparse.Namespace(data_dir=str(settings["data_dir"]), port=int(settings["port"]))
    return lambda method, route, body=None: agent_cli._call(args, method, route, body)


def start_background(settings: dict[str, Any], log: Callable[[str], None]) -> threading.Thread | None:
    """Used by the gateway's supervisor: serve the channels next to the service, if any are set up."""
    if not configured(settings):
        return None

    def keep_running() -> None:
        while True:
            try:
                run(settings, service_caller(settings), log=log)
                return  # nothing is set up
            except Exception as exc:  # noqa: BLE001 - start again rather than going quiet for good
                log(f"Messaging stopped: {type(exc).__name__}: {exc}. Starting it again in 30 s")
                time.sleep(30)

    thread = threading.Thread(target=keep_running, daemon=True, name="chaser-channels")
    thread.start()
    return thread
