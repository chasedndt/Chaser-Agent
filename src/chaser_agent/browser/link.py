"""A connection to a Chromium browser's own control channel (the Chrome DevTools Protocol), standard library only.

The channel is a WebSocket on this computer. Chrome chooses the port and a long random path, and refuses any
request that comes from a web page, so only a program running as this person could find it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import socket
import struct
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

MAX_MESSAGE = 40_000_000
GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class LinkLost(RuntimeError):
    """The browser closed, or never answered."""


class CommandFailed(RuntimeError):
    """The browser answered that it couldn't."""


class Socket:
    """The client side of RFC 6455, as far as a browser on this computer needs it."""

    def __init__(self, url: str, timeout: float = 20.0) -> None:
        parts = urlsplit(url)
        if parts.scheme != "ws" or parts.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise LinkLost("The browser's control channel must be on this computer.")
        try:
            self._socket = socket.create_connection((parts.hostname, parts.port or 80), timeout=min(timeout, 20))
        except OSError as exc:
            raise LinkLost("The browser isn't listening.") from exc
        self._socket.settimeout(timeout)
        self._send_lock = threading.Lock()
        key = base64.b64encode(secrets.token_bytes(16))
        request = (f"GET {parts.path or '/'} HTTP/1.1\r\nHost: {parts.hostname}:{parts.port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key.decode()}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        try:
            self._socket.sendall(request.encode("ascii"))
            head = b""
            while not head.endswith(b"\r\n\r\n"):
                byte = self._socket.recv(1)
                if not byte or len(head) > 16_384:
                    raise LinkLost("The browser closed the connection.")
                head += byte
        except TimeoutError as exc:
            self.close()
            raise LinkLost("The browser didn't let Chaser in. If Chrome is asking for permission, answer it there.") from exc
        except OSError as exc:
            self.close()
            raise LinkLost("The browser closed the connection.") from exc
        accept = base64.b64encode(hashlib.sha1(key + GUID).digest())  # noqa: S324 - the protocol names SHA-1
        if not head.startswith(b"HTTP/1.1 101") or accept not in head:
            self.close()
            raise LinkLost("The browser refused the connection.")
        self._socket.settimeout(None)

    def _exactly(self, count: int) -> bytes:
        chunks = []
        while count:
            chunk = self._socket.recv(min(count, 1 << 20))
            if not chunk:
                raise LinkLost("The browser closed.")
            chunks.append(chunk)
            count -= len(chunk)
        return b"".join(chunks)

    def _frame(self, opcode: int, payload: bytes) -> None:
        size = len(payload)
        head = bytes([0x80 | opcode])
        if size < 126:
            head += bytes([0x80 | size])
        elif size < 65_536:
            head += bytes([0x80 | 126]) + struct.pack(">H", size)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", size)
        mask = os.urandom(4)
        masked = (int.from_bytes(payload, "big") ^ int.from_bytes((mask * (size // 4 + 1))[:size], "big")).to_bytes(size, "big") if size else b""
        with self._send_lock:
            self._socket.sendall(head + mask + masked)

    def send(self, text: str) -> None:
        try:
            self._frame(0x1, text.encode("utf-8"))
        except OSError as exc:
            raise LinkLost("The browser closed.") from exc

    def receive(self) -> str:
        parts: list[bytes] = []
        size = 0
        try:
            while True:
                first, second = self._exactly(2)
                opcode, length = first & 0x0F, second & 0x7F
                if length == 126:
                    length = struct.unpack(">H", self._exactly(2))[0]
                elif length == 127:
                    length = struct.unpack(">Q", self._exactly(8))[0]
                size += length
                if size > MAX_MESSAGE or second & 0x80:
                    raise LinkLost("The browser sent something unexpected.")
                payload = self._exactly(length)
                if opcode == 0x8:
                    raise LinkLost("The browser closed.")
                if opcode == 0x9:
                    self._frame(0xA, payload)
                    size -= length
                    continue
                if opcode == 0xA:
                    size -= length
                    continue
                parts.append(payload)
                if first & 0x80:
                    return b"".join(parts).decode("utf-8", errors="replace")
        except OSError as exc:
            raise LinkLost("The browser closed.") from exc

    def close(self) -> None:
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._socket.close()


class Link:
    """Commands out, answers and events in. One reader thread; a slow listener never holds up an answer."""

    def __init__(self, url: str, on_event: Callable[[str, dict[str, Any], str], None], timeout: float = 20.0) -> None:
        self._socket = Socket(url, timeout)
        self._on_event = on_event
        self._lock = threading.Lock()
        self._next = 0
        self._waiting: dict[int, dict[str, Any]] = {}
        self.closed = threading.Event()
        threading.Thread(target=self._read, daemon=True, name="chaser-browser").start()

    def _read(self) -> None:
        try:
            while True:
                message = json.loads(self._socket.receive())
                if "id" in message:
                    with self._lock:
                        slot = self._waiting.pop(message["id"], None)
                    if slot is not None:
                        slot["message"] = message
                        slot["done"].set()
                    continue
                try:
                    self._on_event(message.get("method", ""), message.get("params") or {}, message.get("sessionId") or "")
                except Exception:  # noqa: BLE001 - one bad event must not end the connection
                    pass
        except (LinkLost, ValueError):
            pass
        finally:
            self.closed.set()
            with self._lock:
                waiting, self._waiting = list(self._waiting.values()), {}
            for slot in waiting:
                slot["done"].set()

    def post(self, method: str, params: dict[str, Any] | None = None, session: str = "") -> dict[str, Any]:
        """Send a command without waiting. Safe from the reader thread, where waiting for an answer never would be."""
        slot: dict[str, Any] = {"done": threading.Event(), "message": None}
        with self._lock:
            self._next += 1
            number = self._next
            self._waiting[number] = slot
        body: dict[str, Any] = {"id": number, "method": method, "params": params or {}}
        if session:
            body["sessionId"] = session
        self._socket.send(json.dumps(body))
        return slot

    def call(self, method: str, params: dict[str, Any] | None = None, session: str = "", timeout: float = 20.0,
             cancel: threading.Event | None = None) -> dict[str, Any]:
        if self.closed.is_set():
            raise LinkLost("The browser closed.")
        slot = self.post(method, params, session)
        end = time.monotonic() + timeout
        while not slot["done"].wait(0.1 if cancel is not None else max(0.0, end - time.monotonic())):
            if cancel is not None and cancel.is_set():
                raise CommandFailed("Stopped.")
            if time.monotonic() >= end:
                raise CommandFailed("The browser took too long to answer.")
        message = slot["message"]
        if message is None:
            raise LinkLost("The browser closed.")
        if "error" in message:
            raise CommandFailed(str(message["error"].get("message") or "The browser refused that.")[:300])
        return message.get("result") or {}

    def close(self) -> None:
        self._socket.close()
