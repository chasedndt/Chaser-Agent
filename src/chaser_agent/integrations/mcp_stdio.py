"""A minimal MCP client over stdio, standard library only.

A server's tool list is a menu, not a grant. Callers pick the exact tools they
expose and wrap each one with their own scope checks; a tool the caller did not
name cannot be called through this client even when the server offers it.

A tool's definition is pinned the first time this client sees it. If the server
later describes the tool differently, calls to it are refused until the operator
starts again with the new definition. That catches a changed definition, not a server
that changes what it does while describing itself the same way.
"""

from __future__ import annotations

import hashlib
import json
import queue
import subprocess
import threading
from typing import Any

from chaser_agent.process_limits import AHEAD

PROTOCOL_VERSION = "2025-06-18"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class McpError(RuntimeError):
    pass


def tool_digest(tool: dict[str, Any]) -> str:
    """Everything the server says about a tool except its transport metadata."""
    canonical = json.dumps({key: value for key, value in tool.items() if key != "_meta"}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class McpStdioClient:
    def __init__(self, command: list[str], *, allowed_tools: frozenset[str], timeout: float = 90.0, env: dict[str, str] | None = None, pinned: dict[str, str] | None = None) -> None:
        self.command = command
        self.allowed_tools = allowed_tools
        self.timeout = timeout
        self.env = env
        # Tool name to definition digest. Pass the digests from an earlier run to hold a server to them across restarts.
        self.pinned = dict(pinned or {})
        self._changed: set[str] = set()
        self._definitions_stale = False
        self._process: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._next_id = 0
        self._lines: queue.Queue[str | None] = queue.Queue()

    @staticmethod
    def _pump(process: subprocess.Popen[str], lines: queue.Queue[str | None]) -> None:
        # Each process keeps its own queue, or the end of an old one would look like the end of its replacement.
        assert process.stdout is not None
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    def _notice(self, message: dict[str, Any]) -> None:
        if message.get("method") == "notifications/tools/list_changed":
            self._definitions_stale = True

    def _read_waiting_notices(self) -> None:
        while True:
            try:
                line = self._lines.get_nowait()
            except queue.Empty:
                return
            if line is None:
                self._lines.put(None)
                return
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict):
                self._notice(message)

    def _all_tools(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(50):
            page = self._request("tools/list", {"cursor": cursor} if cursor else {})
            tools = page.get("tools")
            if not isinstance(tools, list) or not all(isinstance(tool, dict) for tool in tools):
                raise McpError("MCP server returned a tool list that can't be read")
            found += tools
            cursor = page.get("nextCursor")
            if not cursor:
                return found
        raise McpError("MCP server's tool list did not end")

    def _check_definitions(self) -> list[dict[str, Any]]:
        self._definitions_stale = False
        try:
            tools = [tool for tool in self._all_tools() if tool.get("name") in self.allowed_tools]
        except McpError:
            self._definitions_stale = True
            raise
        self._changed = {tool["name"] for tool in tools if self.pinned.setdefault(tool["name"], tool_digest(tool)) != tool_digest(tool)}
        return tools

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert self._process is not None and self._process.stdin is not None
        self._next_id += 1
        identifier = self._next_id
        self._process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": identifier, "method": method, "params": params}, ensure_ascii=True) + "\n")
        self._process.stdin.flush()
        while True:
            try:
                line = self._lines.get(timeout=self.timeout)
            except queue.Empty as exc:
                self.close()
                raise McpError(f"MCP server did not answer {method} in time") from exc
            if line is None:
                self.close()
                raise McpError("MCP server closed its output")
            try:
                message = json.loads(line)
            except ValueError:
                continue  # Servers may write noise; only JSON-RPC replies count.
            if not isinstance(message, dict):
                continue
            if message.get("id") != identifier:
                self._notice(message)
                continue
            if "error" in message:
                error = message["error"]
                raise McpError(str(error.get("message", "MCP error") if isinstance(error, dict) else error)[:400])
            if not isinstance(message.get("result"), dict):
                raise McpError(f"MCP server answered {method} without a result")
            return message["result"]

    def start(self) -> None:
        if self._process is not None and self._process.poll() is None:
            return
        self._lines = queue.Queue()
        self._process = subprocess.Popen(
            self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", errors="replace", env=self.env, creationflags=NO_WINDOW | AHEAD,
        )
        threading.Thread(target=self._pump, args=(self._process, self._lines), daemon=True).start()
        self._request("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "chaser-agent", "version": "0.2"}})
        self._definitions_stale = True

    def list_tools(self) -> list[dict[str, Any]]:
        with self._lock:
            self.start()
            return self._check_definitions()

    def call(self, name: str, arguments: dict[str, Any]) -> Any:
        if name not in self.allowed_tools:
            raise McpError(f"{name} is not exposed through this client")
        with self._lock:
            self.start()
            self._read_waiting_notices()
            if self._definitions_stale:
                self._check_definitions()
            if name in self._changed:
                raise McpError(f"{name} is described differently from when it was first used, so it was not called. Check the new description, then restart to accept it")
            result = self._request("tools/call", {"name": name, "arguments": arguments})
        content = result.get("content", [])
        if not isinstance(content, list) or not all(isinstance(part, dict) for part in content) or not ("content" in result or "structuredContent" in result):
            raise McpError(f"{name} returned a result that can't be read")
        text = "".join(part.get("text", "") for part in content if part.get("type") == "text")
        if result.get("isError"):
            raise McpError(text[:400] or "The tool reported an error")
        return result.get("structuredContent", text)

    def close(self) -> None:
        process = self._process
        self._process = None
        if process is None:
            return
        try:
            if process.stdin:
                process.stdin.close()
            process.terminate()
            process.wait(5)
        except (OSError, subprocess.SubprocessError):
            process.kill()
