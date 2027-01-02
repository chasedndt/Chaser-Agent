"""The terminal side: the menu, chat, the supervisor and starting at sign-in. No real model, no registry writes."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from chaser_agent import agent_cli, chaser_home, gateway_service, setup_checks, terminal_ui
from chaser_agent.chaser_chat import Chat


# --- The menu ------------------------------------------------------------------

def test_the_menu_marks_the_chosen_item_and_never_waits_without_a_console() -> None:
    items = [terminal_ui.Item("c", "Chat with Chaser"), terminal_ui.Item("s", "Settings", "key, folder")]
    text = terminal_ui.render("Chaser Agent", items, 1, ["● running"], lambda t, _tone: t)
    assert "▸ s  Settings" in text and "  c  Chat with Chaser" in text and "key, folder" in text and "● running" in text
    assert terminal_ui.select("Chaser Agent", items, interactive=False) is None


def test_the_hud_window_is_found_by_its_short_and_old_titles() -> None:
    assert agent_cli.is_hud_title("Chaser") and agent_cli.is_hud_title("Needs your yes · Chaser")
    assert agent_cli.is_hud_title("Chaser Agent") and not agent_cli.is_hud_title("Chaser notes - Notepad")


# --- Chat ---------------------------------------------------------------------

class FakeService:
    """Answers like the service for one session that asks, then wants approval, then finishes."""

    def __init__(self) -> None:
        self.posts: list[tuple[str, dict]] = []
        self.stage = 0

    def __call__(self, method: str, path: str, body=None):
        if method == "POST":
            self.posts.append((path, body))
            if path == "/v1/agent/sessions":
                return 201, {"id": "as-1", "events": 0}
            self.stage += 1
            return 202, {}
        if "/events" in path:
            events = {0: [{"seq": 1, "type": "reasoner_reply", "data": {"thought": "Reading first."}},
                          {"seq": 2, "type": "tool_started", "data": {"tool": "read_document", "args": {"path": "brief.md"}}}],
                      2: [{"seq": 3, "type": "turn_finished", "data": {"status": "finished", "answer": "Done, nothing was sent."}}]}
            return 200, {"events": events.get(self.stage, []) if self.stage != 2 or not getattr(self, "_told", False) else []}
        if path == "/v1/agent/sessions/as-1":
            if self.stage == 0:
                return 200, {"status": "awaiting_human", "pending": {"kind": "question", "id": "q1", "question": "Which colour?", "options": ["Blue", "Green"]}}
            if self.stage == 1:
                return 200, {"status": "awaiting_approval", "pending": {"kind": "approval", "id": "a1", "tool": "mail_create_draft", "args": {"to": "sam@example.org"}, "digest": "d" * 64}}
            told, self._told = getattr(self, "_told", False), True
            return 200, {"status": "finished", "pending": None} if told else {"status": "reasoning", "pending": None}
        return 404, {}


def test_chat_answers_questions_and_signs_approvals_with_your_name() -> None:
    out, replies, service = io.StringIO(), iter(["2", "y"]), FakeService()
    chat = Chat({"reviewer": "Sam", "data_dir": "x", "port": 1}, lambda t, _tone: t, call=service, ask=lambda _p: next(replies), out=out, sleep=lambda _s: None)
    assert chat.send("Draft the reply") == "finished"
    answer, approval = service.posts[1], service.posts[2]
    assert answer == ("/v1/agent/sessions/as-1/answers", {"question_id": "q1", "answer": "Green"})
    assert approval[1] == {"approval_id": "a1", "digest": "d" * 64, "decision": "approve", "decided_by": "Sam (terminal)"}
    text = out.getvalue()
    assert "Reading first." in text and "read_document" in text and "sam@example.org" in text and "Done, nothing was sent." in text


def test_leaving_an_approval_for_later_sends_nothing() -> None:
    service = FakeService()
    service.stage = 1
    chat = Chat({"reviewer": "", "data_dir": "x", "port": 1}, lambda t, _tone: t, call=service, ask=lambda _p: "", out=io.StringIO(), sleep=lambda _s: None)
    chat.session = "as-1"
    assert chat.follow() == "awaiting_approval" and service.posts == []


def test_slash_commands_switch_route_start_fresh_and_quit() -> None:
    out = io.StringIO()
    chat = Chat({"reviewer": "", "data_dir": "x", "port": 1}, lambda t, _tone: t, call=lambda *a: (200, {}), ask=lambda _p: "", out=out, sleep=lambda _s: None)
    chat.session = "as-9"
    assert chat.command("/route chaseos-cloud") and chat.route == "chaseos-cloud"
    assert chat.command("/new") and chat.session is None
    assert chat.command("/nonsense") and "Try /help" in out.getvalue()
    assert chat.command("/quit") is False


# --- The supervisor -----------------------------------------------------------

def test_the_supervisor_restarts_a_service_that_stops_and_cleans_up(tmp_path: Path) -> None:
    settings = {"data_dir": str(tmp_path), "port": 1}
    waits: list[float] = []
    restarts = gateway_service.supervise(settings, max_restarts=2, sleep=waits.append, command=[sys.executable, "-c", "import sys; sys.exit(3)"])
    log = (tmp_path / "service.log").read_text(encoding="utf-8")
    assert restarts == 2 and log.count("the service stopped (code 3)") == 3
    assert [w for w in waits if w >= 1] == [2, 5]  # waits grow while it keeps failing
    assert not any((tmp_path / name).exists() for name in (gateway_service.SUPERVISOR_PID, gateway_service.SERVICE_PID, gateway_service.STOP_FILE))


def test_a_stop_request_ends_the_supervisor_without_a_restart(tmp_path: Path) -> None:
    settings = {"data_dir": str(tmp_path), "port": 1}

    def stop_soon(_seconds: float) -> None:
        (tmp_path / gateway_service.STOP_FILE).write_text("stop", encoding="ascii")

    restarts = gateway_service.supervise(settings, sleep=stop_soon, command=[sys.executable, "-c", "import time; time.sleep(30)"])
    assert restarts == 0 and "stopped on request" in (tmp_path / "service.log").read_text(encoding="utf-8")


def test_a_service_that_is_there_but_stopped_answering_is_restarted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    replies = iter([{"service": "chaser-agent"}, None, None, {"service": "chaser-agent"}])  # slow for a moment, then back
    asked: list[int] = []

    def health(_port: int, **_options) -> dict | None:
        asked.append(1)
        return next(replies, None)

    monkeypatch.setattr(gateway_service.setup_checks, "gateway_health", health)
    restarts = gateway_service.supervise({"data_dir": str(tmp_path), "port": 1}, max_restarts=0, sleep=lambda _s: None, check_every=0,
                                         command=[sys.executable, "-c", "import time; time.sleep(60)"])
    assert restarts == 0 and len(asked) == 4 + gateway_service.SILENT_CHECKS
    assert "has not answered 10 times in a row" in (tmp_path / "service.log").read_text(encoding="utf-8")


def test_a_service_that_is_still_starting_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []

    def health(_port: int, **_options) -> None:
        asked.append(1)
        if len(asked) > 3 * gateway_service.SILENT_CHECKS:
            (tmp_path / gateway_service.STOP_FILE).write_text("stop", encoding="ascii")

    monkeypatch.setattr(gateway_service.setup_checks, "gateway_health", health)
    gateway_service.supervise({"data_dir": str(tmp_path), "port": 1}, sleep=lambda _s: None, check_every=0,
                              command=[sys.executable, "-c", "import time; time.sleep(60)"])
    assert "has not answered" not in (tmp_path / "service.log").read_text(encoding="utf-8")


def test_a_service_too_busy_to_answer_is_still_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Seen for real: an update asked for 1.5 seconds, heard nothing, and left the old service running."""
    import socket
    import threading
    import time

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    silent = f"import socket,time\ns=socket.socket(); s.bind(('127.0.0.1',{port})); s.listen(); time.sleep(120)"
    settings = {"data_dir": str(tmp_path), "port": port}
    keeper = threading.Thread(target=gateway_service.supervise, args=(settings,), kwargs={"command": [sys.executable, "-c", silent]}, daemon=True)
    keeper.start()
    deadline = time.monotonic() + 60
    while setup_checks.port_free(port) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not setup_checks.port_free(port)
    monkeypatch.setattr(setup_checks, "gateway_health", lambda _port, timeout=1.5: None)
    assert gateway_service.stop(settings) == (True, gateway_service.STOPPED)
    keeper.join(30)
    assert setup_checks.port_free(port) and not keeper.is_alive() and "stopped on request" in (tmp_path / "service.log").read_text(encoding="utf-8")


def test_another_program_that_does_not_answer_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_checks, "port_free", lambda _port: False)
    monkeypatch.setattr(setup_checks, "gateway_health", lambda _port, timeout=1.5: None)
    monkeypatch.setattr(gateway_service, "_listening_pid", lambda _port: 4242)
    monkeypatch.setattr(gateway_service, "_kill_tree", lambda _pid: pytest.fail("it isn't known to be Chaser"))
    ok, message = gateway_service.stop({"data_dir": str(tmp_path), "port": 1})
    assert not ok and "left it alone" in message


def test_a_refused_file_check_does_not_end_the_supervisor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Seen for real on a very busy computer: one WinError 1450 ended the supervisor, so nothing brought Chaser back."""
    real, looks = Path.exists, []

    def refuses_twice(path: Path, **options) -> bool:
        if path.name == gateway_service.STOP_FILE:
            looks.append(path)
            if len(looks) <= 2:
                raise OSError(1450, "Insufficient system resources exist to complete the requested service")
        return real(path, **options)

    monkeypatch.setattr(Path, "exists", refuses_twice)
    restarts = gateway_service.supervise({"data_dir": str(tmp_path), "port": 1}, max_restarts=1, sleep=lambda _s: None,
                                         command=[sys.executable, "-c", "import sys; sys.exit(3)"])
    assert restarts == 1 and len(looks) > 2


def test_a_service_that_cannot_be_started_is_tried_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []

    def refuse(*_args, **_options):
        raise OSError(1450, "Insufficient system resources exist to complete the requested service")

    monkeypatch.setattr(gateway_service.subprocess, "Popen", refuse)
    restarts = gateway_service.supervise({"data_dir": str(tmp_path), "port": 1}, max_restarts=2, sleep=waits.append, command=["never"])
    assert restarts == 2 and waits == [2, 5]
    assert "trouble starting the service" in (tmp_path / "service.log").read_text(encoding="utf-8")


class _SlowToEnd:
    """A service on a computer so busy that it's still there long after it was told to end."""

    def __init__(self, slow: int) -> None:
        self.pid, self.returncode, self.slow, self.told = 4242, None, slow, []

    def poll(self) -> int | None:
        return self.returncode

    def kill(self) -> None:
        self.told.append("kill")

    terminate = kill

    def wait(self, seconds: float) -> int:
        if len(self.told) <= self.slow:
            raise gateway_service.subprocess.TimeoutExpired("chaser", seconds)
        self.returncode = 1
        return 1


@pytest.mark.parametrize("asked", ["restart", "stop"])
def test_a_service_that_is_slow_to_end_does_not_end_the_supervisor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: str) -> None:
    """Seen for real on 31 December: wait(30) ran out, the supervisor crashed on it, and Chaser stayed off for two days."""
    children = [_SlowToEnd(slow=3), _SlowToEnd(slow=0)]
    started: list[_SlowToEnd] = []

    def start(*_args, **_options) -> _SlowToEnd:
        started.append(children[len(started)])
        return started[-1]

    replies = iter([{"service": "chaser-agent"}])
    monkeypatch.setattr(gateway_service.subprocess, "Popen", start)
    monkeypatch.setattr(gateway_service, "_kill_tree", lambda _pid: started[-1].kill())
    monkeypatch.setattr(gateway_service.setup_checks, "gateway_health", lambda _port, **_options: next(replies, None))
    if asked == "stop":
        monkeypatch.setattr(gateway_service, "_asked_to_stop", lambda _stop: bool(started))
    restarts = gateway_service.supervise({"data_dir": str(tmp_path), "port": 1}, max_restarts=1, sleep=lambda _s: None, check_every=0, command=["service"]) \
        if asked == "stop" else _supervise_once(tmp_path, started)
    log = (tmp_path / "service.log").read_text(encoding="utf-8")
    assert len(started[0].told) == 4 and "still ending after 90 s" in log
    assert (restarts, len(started)) == ((0, 1) if asked == "stop" else (1, 2))


def _supervise_once(folder: Path, started: list) -> int:
    def sleep(_seconds: float) -> None:
        if len(started) == 2:
            started[1].returncode = 3  # the new one runs, and ends, so the test does too
    return gateway_service.supervise({"data_dir": str(folder), "port": 1}, max_restarts=1, sleep=sleep, check_every=0, command=["service"])


def test_only_one_supervisor_looks_after_a_folder(tmp_path: Path) -> None:
    settings = {"data_dir": str(tmp_path), "port": 1}
    held = gateway_service._hold(tmp_path)
    assert gateway_service.looked_after(settings)
    assert gateway_service.supervise(settings, max_restarts=0, sleep=lambda _s: None, command=["never"]) == 0
    assert "another supervisor already looks after" in (tmp_path / "service.log").read_text(encoding="utf-8")
    held.close()
    assert not gateway_service.looked_after(settings)


def test_chaser_is_only_brought_back_when_nobody_meant_it_to_be_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = {"data_dir": str(tmp_path), "port": 1}
    monkeypatch.setattr(setup_checks, "port_free", lambda _port: True)
    assert not gateway_service.may_revive(settings)  # it has never run here
    (tmp_path / "service.json").write_text("{}", encoding="utf-8")
    assert gateway_service.may_revive(settings)
    held = gateway_service._hold(tmp_path)
    assert not gateway_service.may_revive(settings)  # its supervisor is on it
    held.close()
    monkeypatch.setattr(gateway_service, "start_detached", lambda _settings, wait: (True, "back"))
    assert gateway_service.revive(settings) == (True, "back") and not gateway_service.may_revive(settings)  # not again straight away
    (tmp_path / gateway_service.REVIVED_FILE).unlink()
    assert gateway_service.stop(settings)[0] and not gateway_service.may_revive(settings)  # you stopped it


@pytest.mark.skipif(sys.platform != "win32", reason="Windows opens the terminal window")
def test_the_background_supervisor_has_a_hidden_console_so_no_window_can_end_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[int] = []

    class Stopped:
        def __init__(self, _command, **options) -> None:
            started.append(options["creationflags"])

        def poll(self) -> int:
            return 1

    monkeypatch.setattr(gateway_service.subprocess, "Popen", Stopped)
    monkeypatch.setattr(setup_checks, "gateway_health", lambda *_args, **_options: None)
    monkeypatch.setattr(setup_checks, "port_free", lambda _port: True)
    gateway_service.start_detached({"data_dir": str(tmp_path), "port": 1})
    # DETACHED_PROCESS (0x8) would leave it without one, and Windows then opens a blank window that ends it when closed.
    assert len(started) == 1 and started[0] & 0x08000000 and not started[0] & 0x8


class FakeRegistry:
    HKEY_CURRENT_USER, KEY_SET_VALUE, REG_SZ = object(), 2, 1

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    class _Key:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def OpenKey(self, *_args):  # noqa: N802
        return self._Key()

    CreateKey = OpenKey  # noqa: N815

    def QueryValueEx(self, _key, name):  # noqa: N802
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name], self.REG_SZ

    def SetValueEx(self, _key, name, _reserved, _kind, value):  # noqa: N802
        self.values[name] = value

    def DeleteValue(self, _key, name):  # noqa: N802
        del self.values[name]


@pytest.mark.skipif(sys.platform != "win32", reason="starting at sign-in is set up on Windows")
def test_starting_at_sign_in_runs_the_supervisor_without_a_window(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = FakeRegistry()
    monkeypatch.setitem(sys.modules, "winreg", registry)
    assert gateway_service.installed() is None
    command = gateway_service.install()
    assert command.endswith("-m chaser_agent gateway run") and registry.values[gateway_service.RUN_VALUE] == command
    assert gateway_service.installed() == command
    assert gateway_service.uninstall() and gateway_service.installed() is None and not gateway_service.uninstall()


def test_following_a_log_prints_its_end_then_new_lines(tmp_path: Path) -> None:
    log = tmp_path / "service.log"
    log.write_text("one\ntwo\nthree\n", encoding="utf-8")
    out = io.StringIO()
    calls = {"n": 0}

    def tick(_seconds: float) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            with open(log, "a", encoding="utf-8") as stream:
                stream.write("four\n")
        else:
            raise KeyboardInterrupt

    import chaser_agent.gateway_service as module

    original = module.time.sleep
    module.time.sleep = tick
    try:
        with pytest.raises(KeyboardInterrupt):
            gateway_service.follow([log], lines=2, out=out)
    finally:
        module.time.sleep = original
    assert out.getvalue() == "two\nthree\nfour\n"


# --- ChaseOS, if this computer has it -----------------------------------------

def test_an_existing_chaseos_setup_is_found_and_offered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "operations").mkdir()
    (tmp_path / "operations" / "chaser-agent-service.json").write_text(json.dumps(
        {"data_dir": "D:\\chaser", "port": 8765, "pack": "D:\\pack.py", "memory_limit_mb_per_process": 1500}), encoding="utf-8")
    monkeypatch.setenv("CHASEOS_ROOT", str(tmp_path))
    found = chaser_home.detect_chaseos()
    assert found["data_dir"] == "D:\\chaser" and found["packs"] == ["D:\\pack.py"] and found["port"] == 8765


def test_the_checks_use_the_services_own_sign_in_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_checks.shutil, "which", lambda _name: "C:\\claude.exe")
    routes = [{"id": "claude-cli", "available": False, "reason": "This machine's claude CLI is not logged in."},
              {"id": "chaseos-cloud", "available": False}]
    rows = {r["id"]: r for r in setup_checks.run(chaser_home.load(), environ={}, routes=routes)["rows"]}
    assert rows["claude_code"]["state"] == "warn" and "not logged in" in rows["claude_code"]["detail"]
    assert rows["routes"]["state"] == "fail"


def test_a_key_held_by_the_running_service_counts_as_added() -> None:
    routes = [{"id": "chaseos-cloud", "available": True}, {"id": "claude-cli", "available": False, "reason": "not logged in"}]
    rows = {r["id"]: r for r in setup_checks.run(chaser_home.load(), environ={}, routes=routes)["rows"]}
    assert rows["cloud_key"]["state"] == "ok" and rows["cloud_key"]["detail"] == "In use by the running Chaser"
    assert rows["routes"]["detail"] == "ChaseOS Cloud"


# --- Chaser in pixels -----------------------------------------------------------

def test_the_pixel_art_comes_from_the_approved_avatar_export() -> None:
    import hashlib

    from chaser_agent import chaser_art

    source = Path(__file__).resolve().parents[1] / chaser_art.SOURCE
    assert "canon-core" in chaser_art.SOURCE and hashlib.sha256(source.read_bytes()).hexdigest() == chaser_art.SOURCE_SHA256
    assert len({len(row) for row in chaser_art.PIXELS}) == 1 and all(c == "." or int(c, 36) < len(chaser_art.PALETTE) for row in chaser_art.PIXELS for c in row)


def test_the_art_draws_two_pixels_a_character_and_steps_aside_without_colour(monkeypatch: pytest.MonkeyPatch) -> None:
    import re

    from chaser_agent import chaser_art, terminal_art

    lines = terminal_art.mascot()
    visible = [re.sub(r"\x1b\[[0-9;]*m", "", line) for line in lines]
    assert len(lines) == (len(chaser_art.PIXELS) + 1) // 2 and {len(v) for v in visible} == {terminal_art.width()}
    assert "\x1b[38;2;" in "".join(lines) and set("".join(visible)) <= {"▀", "▄", " "}
    monkeypatch.setattr(terminal_art.shutil, "get_terminal_size", lambda *_: __import__("os").terminal_size((120, 40)))
    beside = terminal_art.beside(["Chaser Agent", "status"], colour=True)
    assert len(beside) == len(lines) and any("Chaser Agent" in line for line in beside)
    assert terminal_art.beside(["Chaser Agent"], colour=False) == ["Chaser Agent"]
    monkeypatch.setenv("CHASER_NO_ART", "1")
    assert terminal_art.beside(["Chaser Agent"], colour=True) == ["Chaser Agent"]
