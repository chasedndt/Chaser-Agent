"""The MCP client: both protocol eras, both transports, and MCP tools behind Chaser's approvals, budgets and receipts.

A tiny local stdio server (tests/mcp_test_server.py) and an in-process HTTP server stand in for real ones, so every
case is exact and nothing reaches the network.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from chaser_agent import chaser_home, mcp_servers, setup_checks
from chaser_agent.agent import AgentRuntime, Toolbox, WorkflowSpec
from chaser_agent.agent.events import verify_chain
from chaser_agent.agent.reasoners import ScriptedReasoner
from chaser_agent.agent.tooling import AgentTool
from chaser_agent.integrations.mcp_client import (HttpTransport, McpClient, McpError, StdioTransport, check_url, header_value,
                                                  mirrored_headers, result_text)

SERVER = Path(__file__).with_name("mcp_test_server.py")
TOKEN = "tok-test-0123456789abcdef"


def server_command(*extra: str) -> list[str]:
    return [sys.executable, str(SERVER), *extra]


def environ(**extra: str) -> dict[str, str]:
    return {**os.environ, "CHASEOS_CLOUD_KEY": "sk-ant-should-never-reach-the-server-000000", "SOME_OTHER_SECRET": "x" * 12, **extra}


def reply(thought: str, *actions: dict) -> str:
    return json.dumps({"thought": thought, "actions": list(actions)})


def tool(tool_id: str, /, **args: object) -> dict:
    return {"type": "tool", "tool": tool_id, "args": args}


def final(answer: str = "Done.") -> dict:
    return {"type": "final", "answer": answer}


# --- the protocol over stdio ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("era, expected", [("modern", "2026-07-28"), ("legacy", "2025-11-25"), ("dual", "2026-07-28")])
def test_stdio_client_speaks_both_eras(era: str, expected: str) -> None:
    client = McpClient(StdioTransport(server_command("--era", era), timeout=15))
    try:
        described = client.connect()
        assert described["protocol_version"] == expected
        assert described["era"] == ("legacy" if era == "legacy" else "modern")
        names = [t["name"] for t in client.list_tools()]
        assert "echo" in names and "add_note" in names
        assert result_text(client.call_tool("echo", {"text": "hi"})) == "hi"
    finally:
        client.close()


def test_a_legacy_server_that_ignores_the_probe_still_works() -> None:
    client = McpClient(StdioTransport(server_command("--era", "legacy", "--silent-probe"), timeout=15))
    try:
        assert client.connect()["era"] == "legacy"
        assert result_text(client.call_tool("echo", {"text": "late"})) == "late"
    finally:
        client.close()


def test_a_slow_starting_modern_server_is_not_mistaken_for_legacy(monkeypatch: pytest.MonkeyPatch) -> None:
    from chaser_agent.integrations import mcp_client

    monkeypatch.setattr(mcp_client, "DISCOVER_TIMEOUT", 0.3)
    client = McpClient(StdioTransport(server_command("--era", "modern", "--slow-start", "1.0"), timeout=15))
    try:
        assert client.connect()["era"] == "modern"
        assert result_text(client.call_tool("echo", {"text": "awake"})) == "awake"
    finally:
        client.close()


def test_a_remembered_legacy_era_skips_the_probe() -> None:
    client = McpClient(StdioTransport(server_command("--era", "legacy", "--silent-probe"), timeout=15), era_hint="legacy")
    try:
        assert client.connect()["era"] == "legacy"
    finally:
        client.close()


def test_a_stdio_server_inherits_no_keys_only_the_token_it_was_given(tmp_path: Path) -> None:
    config = mcp_servers.new_config(command=server_command(), env={"NOTES_FILE": str(tmp_path / "n.txt")}, token_env="TEST_TOKEN")
    client = mcp_servers.client_for("test", config, environ=environ(CHASER_MCP_TEST_TOKEN=TOKEN))
    try:
        seen = json.loads(result_text(client.call_tool("show_env", {})))
    finally:
        client.close()
    assert seen == {"has_cloud_key": False, "has_secret_var": False, "token": TOKEN, "notes_file_set": True}


def test_settings_refuse_secrets_and_insecure_addresses() -> None:
    with pytest.raises(ValueError, match="looks like a secret"):
        mcp_servers.new_config(command=["x"], env={"GITHUB_TOKEN": "abc"})
    with pytest.raises(ValueError, match="either a command"):
        mcp_servers.new_config(command=["x"], url="https://example.com/mcp")
    for bad in ("http://example.com/mcp", "https://user:pw@example.com/mcp", "ftp://example.com"):
        with pytest.raises(ValueError):
            check_url(bad)
    assert check_url("http://127.0.0.1:9000/mcp")
    with pytest.raises(ValueError):
        mcp_servers.check_name("Bad Name")


def test_header_values_and_mirrored_parameters() -> None:
    assert header_value("us-west1") == "us-west1"
    assert header_value("Hello, 世界") == "=?base64?SGVsbG8sIOS4lueVjA==?="
    assert header_value(" padded ") == "=?base64?IHBhZGRlZCA=?="
    assert header_value(True) == "true"
    schema = {"type": "object", "properties": {"region": {"type": "string", "x-mcp-header": "Region"},
                                               "nested": {"type": "object", "properties": {"n": {"type": "integer", "x-mcp-header": "N"}}},
                                               "ratio": {"type": "number", "x-mcp-header": "Ratio"}}}
    assert mirrored_headers(schema, {"region": "eu", "nested": {"n": 3}, "ratio": 0.5}) == {"Mcp-Param-Region": "eu", "Mcp-Param-N": "3"}


# --- the protocol over Streamable HTTP -----------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    era = "modern"
    seen: list[dict] = []

    def log_message(self, *_args: object) -> None:
        pass

    def _send(self, status: int, body: dict | None, *, sse: bool = False, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if body is None:
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if sse:
            data = (": keep-alive\n\nevent: message\ndata: " + json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": {}})
                    + "\n\ndata: " + json.dumps(body) + "\n\n").encode()
            self.send_header("Content-Type", "text/event-stream")
        else:
            data = json.dumps(body).encode()
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_DELETE(self) -> None:  # noqa: N802
        self.seen.append({"method": "DELETE", "headers": dict(self.headers)})
        self._send(405, None)

    def do_POST(self) -> None:  # noqa: N802
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append({"method": message.get("method"), "headers": dict(self.headers), "body": message})
        identifier, method = message.get("id"), message.get("method")
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            self._send(401, None)
            return
        if self.era == "modern":
            if self.headers.get("MCP-Protocol-Version") != "2026-07-28" or self.headers.get("Mcp-Method") != method:
                self._send(400, {"jsonrpc": "2.0", "id": identifier, "error": {"code": -32020, "message": "Header mismatch"}})
                return
            if method == "server/discover":
                self._send(200, {"jsonrpc": "2.0", "id": identifier, "result": {"supportedVersions": ["2026-07-28"], "capabilities": {}}})
            elif method == "tools/list":
                self._send(200, {"jsonrpc": "2.0", "id": identifier, "result": {"tools": [
                    {"name": "where", "inputSchema": {"type": "object", "properties": {"region": {"type": "string", "x-mcp-header": "Region"}}}}]}})
            elif method == "tools/call":
                assert self.headers.get("Mcp-Name") == "where"
                region = self.headers.get("Mcp-Param-Region")
                self._send(200, {"jsonrpc": "2.0", "id": identifier, "result": {"content": [{"type": "text", "text": f"region={region}"}]}}, sse=True)
            return
        # legacy: no discover, a session id from initialize, 202 for the notification
        if method == "server/discover":
            self._send(400, None)
        elif method == "initialize":
            self._send(200, {"jsonrpc": "2.0", "id": identifier, "result": {"protocolVersion": "2025-06-18", "serverInfo": {"name": "old"}}},
                       headers={"Mcp-Session-Id": "sess-1"})
        elif self.headers.get("Mcp-Session-Id") != "sess-1":
            self._send(400, None)
        elif method == "notifications/initialized":
            self._send(202, None)
        elif method == "tools/list":
            self._send(200, {"jsonrpc": "2.0", "id": identifier, "result": {"tools": [{"name": "ping_tool", "inputSchema": {"type": "object"}}]}}, sse=True)
        elif method == "tools/call":
            self._send(200, {"jsonrpc": "2.0", "id": identifier, "result": {"content": [{"type": "text", "text": "pong"}]}})


@pytest.fixture
def http_server():
    servers = []

    def start(era: str) -> str:
        handler = type("Handler", (_Handler,), {"era": era, "seen": []})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        start.handler = handler
        return f"http://127.0.0.1:{server.server_address[1]}/mcp"

    yield start
    for server in servers:
        server.shutdown()


def test_http_modern_sends_the_required_headers_and_reads_a_stream(http_server) -> None:
    url = http_server("modern")
    client = McpClient(HttpTransport(url, token=TOKEN, timeout=10))
    assert client.connect()["era"] == "modern"
    tools = client.list_tools()
    assert result_text(client.call_tool("where", {"region": "eu-west"}, schema=tools[0]["inputSchema"])) == "region=eu-west"
    call = next(r for r in http_server.handler.seen if r["method"] == "tools/call")
    assert call["body"]["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"] == "2026-07-28"
    assert call["body"]["params"]["_meta"]["io.modelcontextprotocol/clientInfo"]["name"] == "chaser-agent"


def test_http_legacy_falls_back_to_a_session(http_server) -> None:
    url = http_server("legacy")
    client = McpClient(HttpTransport(url, token=TOKEN, timeout=10))
    described = client.connect()
    assert described == {"era": "legacy", "protocol_version": "2025-06-18", "server": {"name": "old"}}
    assert [t["name"] for t in client.list_tools()] == ["ping_tool"]
    assert result_text(client.call_tool("ping_tool", {})) == "pong"
    client.close()
    methods = [r["method"] for r in http_server.handler.seen]
    assert methods[:3] == ["server/discover", "initialize", "notifications/initialized"]
    assert methods[-1] == "DELETE"


def test_http_refuses_a_wrong_token(http_server) -> None:
    client = McpClient(HttpTransport(http_server("modern"), token="wrong-token-123", timeout=10))
    with pytest.raises(McpError):
        client.connect()


# --- MCP tools as Chaser tools -------------------------------------------------------------------------------------


def configured(tmp_path: Path, allow: list[str], *, variant: str = "", max_calls: int = 20, approval: str = "non-read-only") -> dict:
    command = server_command(*(("--variant", variant) if variant else ()))
    config = mcp_servers.new_config(command=server_command(), env={"NOTES_FILE": str(tmp_path / "notes.txt")}, token_env="TEST_TOKEN",
                                    max_calls=max_calls, approval=approval)
    client = mcp_servers.client_for("test", config, environ=environ())
    try:
        tools = client.list_tools()
    finally:
        client.close()
    config["allow"], config["tools"] = allow, mcp_servers.pin(tools, allow)
    config["command"] = command  # the server that answers calls may differ from the one reviewed
    return {"mcp_servers": {"test": config}}


class Loop:
    def __init__(self, tmp_path: Path, settings: dict, replies: list[str]) -> None:
        self.toolbox = Toolbox()
        self.toolset = mcp_servers.McpToolset(settings, environ=environ(CHASER_MCP_TEST_TOKEN=TOKEN))
        ids = self.toolset.register(self.toolbox)
        self.reasoner = ScriptedReasoner(replies)
        self.runtime = AgentRuntime(tmp_path / "data", toolbox=self.toolbox, reasoners=[self.reasoner])
        self.runtime.add_workflow(WorkflowSpec("general", "General", "Help.", frozenset(ids), max_steps=8))

    def run(self, message: str = "Use the server", mode: str = "ask") -> dict:
        session = self.runtime.create_session(message, permission_mode=mode)
        self.runtime.wait(session["id"], timeout=60)
        return self.runtime.snapshot(session["id"])

    def events(self, session_id: str) -> list[dict]:
        return self.runtime.events(session_id)

    def close(self) -> None:
        self.toolset.close()


def test_only_allowed_tools_register_with_side_effects_from_the_read_only_mark(tmp_path: Path) -> None:
    toolbox = Toolbox()
    toolset = mcp_servers.McpToolset(configured(tmp_path, ["echo", "add_note"]), environ=environ())
    assert toolset.register(toolbox) == ["mcp__test__echo", "mcp__test__add_note"]
    echo, note = toolbox.get("mcp__test__echo"), toolbox.get("mcp__test__add_note")
    assert (echo.side_effect_class, echo.requires_approval) == ("read_only", False)
    assert (note.side_effect_class, note.requires_approval) == ("external_effect", True)
    assert toolbox.get("mcp__test__show_env") is None
    assert "the server's own words" in echo.description
    assert echo.catalogue_entry()["shared_budget"] == {"group": "mcp:test", "max_calls": 20}


def test_approve_all_asks_even_for_read_only_tools(tmp_path: Path) -> None:
    toolbox = Toolbox()
    mcp_servers.McpToolset(configured(tmp_path, ["echo"], approval="all"), environ=environ()).register(toolbox)
    assert toolbox.get("mcp__test__echo").requires_approval is True


def test_a_tool_whose_description_instructs_the_model_cannot_be_allowed(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="instruct the model"):
        configured(tmp_path, ["poisoned"])


def test_a_read_only_tool_runs_and_is_receipted(tmp_path: Path) -> None:
    loop = Loop(tmp_path, configured(tmp_path, ["echo"]), [reply("echo", tool("mcp__test__echo", text="hello")), reply("ok", final())])
    try:
        snapshot = loop.run()
    finally:
        loop.close()
    assert snapshot["status"] == "finished"
    events = loop.events(snapshot["id"])
    finished = next(e for e in events if e["type"] == "tool_finished")
    assert finished["data"]["status"] == "ok"
    assert "hello" in loop.reasoner.requests[1]["transcript"]
    assert verify_chain(loop.runtime._folder(snapshot["id"]) / "events.jsonl")["verified"]  # noqa: SLF001


def test_an_acting_tool_waits_for_a_yes_on_its_exact_arguments(tmp_path: Path) -> None:
    loop = Loop(tmp_path, configured(tmp_path, ["add_note"]), [reply("note", tool("mcp__test__add_note", text="buy milk")), reply("ok", final())])
    try:
        snapshot = loop.run()
        assert snapshot["status"] == "awaiting_approval"
        assert not (tmp_path / "notes.txt").exists()
        pending = snapshot["pending"]
        loop.runtime.decide(snapshot["id"], pending["id"], pending["digest"], "approve", decided_by="Test Operator", remember=True)
        loop.runtime.wait(snapshot["id"], timeout=60)
        done = loop.runtime.snapshot(snapshot["id"])
    finally:
        loop.close()
    assert done["status"] == "finished"
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "buy milk\n"
    kinds = [e["type"] for e in loop.events(snapshot["id"])]
    assert "tool_always_allow_refused" in kinds and "tool_always_allowed" not in kinds


def test_bypass_mode_does_not_approve_an_acting_mcp_tool(tmp_path: Path) -> None:
    loop = Loop(tmp_path, configured(tmp_path, ["add_note"]), [reply("note", tool("mcp__test__add_note", text="x")), reply("ok", final())])
    try:
        snapshot = loop.run(mode="bypass")
    finally:
        loop.close()
    assert snapshot["status"] == "awaiting_approval"
    assert not any(e["data"].get("automatic") for e in loop.events(snapshot["id"]))


def test_plan_mode_refuses_an_acting_mcp_tool(tmp_path: Path) -> None:
    loop = Loop(tmp_path, configured(tmp_path, ["add_note"]), [reply("note", tool("mcp__test__add_note", text="x")), reply("ok", final())])
    try:
        snapshot = loop.run(mode="plan")
    finally:
        loop.close()
    assert snapshot["status"] == "finished"
    assert "plan_mode" in loop.reasoner.requests[1]["transcript"]


def test_the_server_budget_is_shared_across_its_tools(tmp_path: Path) -> None:
    replies = [reply("a", tool("mcp__test__echo", text="1")), reply("b", tool("mcp__test__show_env")),
               reply("c", tool("mcp__test__echo", text="2")), reply("ok", final())]
    loop = Loop(tmp_path, configured(tmp_path, ["echo", "show_env"], max_calls=2), replies)
    try:
        snapshot = loop.run()
    finally:
        loop.close()
    denied = [e for e in loop.events(snapshot["id"]) if e["type"] == "tool_denied"]
    assert [d["data"]["reason"] for d in denied] == ["call_budget_exceeded"]


def test_server_output_is_quarantined_and_redacted(tmp_path: Path) -> None:
    replies = [reply("leak", tool("mcp__test__leak")), reply("env", tool("mcp__test__show_env")), reply("ok", final())]
    loop = Loop(tmp_path, configured(tmp_path, ["leak", "show_env"]), replies)
    try:
        snapshot = loop.run()
    finally:
        loop.close()
    observations = [t for t in loop.runtime._get(snapshot["id"])["transcript"] if t["role"] == "observation"]  # noqa: SLF001
    leak, env = observations
    assert "instruction_injection" in leak["signals"] and "forged_approval" in leak["signals"]
    assert "sk-ant-" not in leak["text"] and "[redacted]" in leak["text"] and "[image content omitted]" in leak["text"]
    assert TOKEN not in env["text"]
    assert 'trust="untrusted_data"' in loop.reasoner.requests[1]["transcript"]
    finished = [e for e in loop.events(snapshot["id"]) if e["type"] == "tool_finished"]
    assert finished[0]["data"]["injection_signals"]
    folder = loop.runtime._folder(snapshot["id"])  # noqa: SLF001
    assert TOKEN not in "".join(p.read_text(encoding="utf-8") for p in folder.rglob("*") if p.is_file() and p.suffix in {".txt", ".jsonl", ".json"})


def test_an_error_result_is_a_tool_failure(tmp_path: Path) -> None:
    loop = Loop(tmp_path, configured(tmp_path, ["fail"]), [reply("f", tool("mcp__test__fail")), reply("ok", final())])
    try:
        snapshot = loop.run()
    finally:
        loop.close()
    assert "the thing broke" in loop.reasoner.requests[1]["transcript"]
    assert any(e["type"] == "tool_finished" and e["data"]["status"] == "error" for e in loop.events(snapshot["id"]))


def test_a_tool_changed_since_review_is_refused(tmp_path: Path) -> None:
    loop = Loop(tmp_path, configured(tmp_path, ["echo"], variant="changed"),
                [reply("echo", tool("mcp__test__echo", text="hi")), reply("ok", final())])
    try:
        snapshot = loop.run()
    finally:
        loop.close()
    assert "tool_changed" in loop.reasoner.requests[1]["transcript"]
    assert any(e["type"] == "tool_finished" and e["data"]["status"] == "denied" for e in loop.events(snapshot["id"]))


def test_an_allowed_name_without_a_pin_is_not_registered(tmp_path: Path) -> None:
    settings = configured(tmp_path, ["echo"])
    settings["mcp_servers"]["test"]["allow"].append("add_note")  # edited by hand, never reviewed
    toolset = mcp_servers.McpToolset(settings, environ=environ())
    assert toolset.register(Toolbox()) == ["mcp__test__echo"]
    assert "never reviewed" in toolset.problems[0]


# --- the governance rule itself -------------------------------------------------------------------------------------


def test_external_effect_needs_approval_to_register() -> None:
    toolbox = Toolbox()
    with pytest.raises(ValueError, match="without approval"):
        toolbox.register(AgentTool("send_mail", "Send.", {"properties": {}}, "external_effect", lambda a, c: None))
    toolbox.register(AgentTool("send_mail", "Send.", {"properties": {}}, "external_effect", lambda a, c: None, requires_approval=True))
    assert toolbox.get("send_mail") is not None


def test_portable_schema_keeps_only_what_the_check_understands() -> None:
    schema = {"type": "object", "properties": {"a": {"type": ["string", "null"], "description": "A"}, "b": {"$ref": "#/x"},
                                               "c": {"type": "array", "items": {"type": "integer"}, "maxItems": 3}},
              "required": ["c"], "$defs": {"x": {}}}
    assert mcp_servers.portable_schema(schema) == {"type": "object", "required": ["c"], "properties": {
        "a": {"description": "A"}, "b": {}, "c": {"type": "array", "maxItems": 3, "items": {"type": "integer"}}}}


# --- the commands and the security check ----------------------------------------------------------------------------


def test_chaser_mcp_add_tools_list_remove_and_doctor(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from chaser_agent import chaser_cli

    notes = tmp_path / "notes.txt"
    assert chaser_cli.main(["mcp", "add", "demo", "--allow", "echo,add_note", "--env", f"NOTES_FILE={notes}", "--max-calls", "5",
                            "--", *server_command()]) == 0
    saved = chaser_home.load()["mcp_servers"]["demo"]
    assert saved["allow"] == ["echo", "add_note"] and saved["max_calls"] == 5 and saved["era"] == "modern"
    assert set(saved["tools"]) == {"echo", "add_note"} and "token" not in json.dumps(saved).lower().replace("token_env", "")

    assert chaser_cli.main(["mcp", "tools", "demo", "--allow", "echo"]) == 0
    assert chaser_home.load()["mcp_servers"]["demo"]["allow"] == ["echo"]
    assert chaser_cli.main(["mcp", "list"]) == 0
    out = capsys.readouterr().out
    assert "demo" in out and "1 allowed: echo" in out

    report = setup_checks.security(chaser_home.load(), environ={})
    row = next(r for r in report["rows"] if r["id"] == "mcp")
    assert row["state"] == "info" and "demo" in row["detail"] and "echo" in row["detail"] and "5 calls a session" in row["detail"]

    assert chaser_cli.main(["mcp", "add", "demo", "--", *server_command()]) == 2  # already added
    assert chaser_cli.main(["mcp", "remove", "demo"]) == 0
    assert "demo" not in chaser_home.load()["mcp_servers"]
    assert next(r for r in setup_checks.security(chaser_home.load(), environ={})["rows"] if r["id"] == "mcp")["state"] == "ok"


def test_chaser_mcp_add_refuses_a_server_that_wont_start(capsys: pytest.CaptureFixture[str]) -> None:
    from chaser_agent import chaser_cli

    assert chaser_cli.main(["mcp", "add", "broken", "--", "definitely-not-a-real-program-xyz"]) == 1
    assert "broken" not in chaser_home.load()["mcp_servers"]


@pytest.mark.skipif(os.name != "nt", reason="tokens are saved with Windows DPAPI")
def test_a_server_token_is_saved_encrypted_never_in_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mcp_servers.save_token("demo", TOKEN)
    assert mcp_servers.load_token("demo", environ={}) == (TOKEN, "saved")
    assert TOKEN not in (chaser_home.home() / "keys" / "mcp-demo.dpapi").read_text(encoding="ascii")
    assert mcp_servers.load_token("demo", environ={"CHASER_MCP_DEMO_TOKEN": "from-the-vault-123"}) == ("from-the-vault-123", "environment")
    mcp_servers.forget_token("demo")
    assert mcp_servers.load_token("demo", environ={}) == ("", "none")
