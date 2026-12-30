"""The service keeps its folder and port to itself, survives its launcher, and leaves a record when it's cut off."""

from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from http.server import HTTPServer
from pathlib import Path

import pytest

from chaser_agent import service_record
from chaser_agent.local_http import LocalHTTPServer
from chaser_agent.service_record import AlreadyRunning, ServiceRecord, ended_by, read, summary, wait_for_port

SOURCE = str(Path(service_record.__file__).resolve().parents[1])
PATIENCE = 300  # A busy computer can take a minute to start one Python.


def started(folder: Path, *, ready: bool = True) -> ServiceRecord:
    record = ServiceRecord(folder, 8765)
    record.claim()
    record.mark("tools_and_saved_tasks")
    if ready:
        record.ready()
    return record


def cut_off(record: ServiceRecord) -> None:
    """What Windows does when a process is killed: its lock goes, and nothing gets to say goodbye."""
    record._done.set()
    record._lock_file.close()


def events(folder: Path) -> list[str]:
    return [row["event"] for row in read(folder)[1]]


# --- one service per folder ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("ready, said", [(False, "still starting"), (True, "already running")])
def test_a_second_service_on_the_same_folder_is_turned_away(tmp_path: Path, ready: bool, said: str) -> None:
    first = started(tmp_path, ready=ready)
    with pytest.raises(AlreadyRunning, match=said):
        ServiceRecord(tmp_path, 8765).claim()
    assert "cut_off" not in events(tmp_path)
    first.stopped("asked to stop")
    cut_off(first)
    assert ServiceRecord(tmp_path, 8765).claim() is None


def test_a_service_that_was_cut_off_is_written_down_by_the_next_one(tmp_path: Path) -> None:
    cut_off(started(tmp_path))
    record = ServiceRecord(tmp_path, 8765)
    before = record.claim()
    assert before is not None and before["pid"] == os.getpid() and before["state"] == "ready"
    assert events(tmp_path) == ["starting", "ready", "cut_off", "starting"]
    seen = summary(tmp_path)
    assert seen["state"] == "starting" and seen["cut_off"] == 1 and seen["last_cut_off"]["computer_restarted"] is False
    record.stopped("asked to stop")
    assert events(tmp_path)[-1] == "stopped" and summary(tmp_path)["state"] == "stopped"


def test_ending_it_on_purpose_is_not_being_cut_off(tmp_path: Path) -> None:
    cut_off(started(tmp_path))
    ended_by(tmp_path, "was stopped with a command")
    assert read(tmp_path)[1][-1]["why"] == "was stopped with a command"
    ended_by(tmp_path, "again")
    assert ServiceRecord(tmp_path, 8765).claim() is None and events(tmp_path) == ["starting", "ready", "stopped", "starting"]


def test_a_service_that_never_had_the_folder_writes_nothing_in_it(tmp_path: Path) -> None:
    ServiceRecord(tmp_path, 8765).stopped("could not start")
    assert list(tmp_path.iterdir()) == []


def test_a_restart_of_the_computer_is_told_apart_from_being_killed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cut_off(started(tmp_path))
    monkeypatch.setattr(service_record, "_booted_at", lambda: time.time() + 60)
    ServiceRecord(tmp_path, 8765).claim()
    assert summary(tmp_path)["last_cut_off"]["computer_restarted"] is True


def test_only_recent_cut_offs_are_counted_and_the_history_stays_short(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (tmp_path / "service-history.jsonl").write_text((json.dumps({"at": old, "event": "cut_off"}) + "\n") * 30, encoding="utf-8")
    monkeypatch.setattr(service_record, "KEEP_LINES", 20)
    record = started(tmp_path)
    assert summary(tmp_path)["cut_off"] == 0 and len(read(tmp_path)[1]) == 20
    assert summary(tmp_path)["start_steps"].keys() == {"tools_and_saved_tasks"} and record._now["ready_at"]


@pytest.mark.parametrize("damage", ["", "not json", "[1]", '{"state": 7}', '{"state": "ready", "last_seen": "yesterday"}'])
def test_a_damaged_note_never_stops_a_service_from_starting(tmp_path: Path, damage: str) -> None:
    for name in ("service.json", "service-history.jsonl"):
        (tmp_path / name).write_text(damage, encoding="utf-8")
    started(tmp_path)
    assert events(tmp_path)[-1] == "ready"


def test_a_busy_disk_never_stops_a_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*_: object) -> None:
        raise PermissionError(13, "in use")
    monkeypatch.setattr(service_record.os, "replace", refused)
    started(tmp_path).stopped("asked to stop")


def test_the_time_a_start_was_asked_for_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(service_record.STARTED_BY_ENV, str(time.time() - 90))
    started(tmp_path)
    assert 89 <= read(tmp_path)[1][0]["asked_seconds_ago"] <= 95
    assert service_record.STARTED_BY_ENV not in os.environ  # What it starts later wasn't asked for then.


# --- one program per port ------------------------------------------------------------------------------------------


def test_no_other_program_can_listen_on_the_services_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("chaser_agent.local_http.assert_private_runtime_path", lambda _path: None)
    server = LocalHTTPServer(data_dir=tmp_path, token="0" * 64, port=0)
    try:
        assert server.server_name == "127.0.0.1"
        assert wait_for_port("127.0.0.1", server.server_port, seconds=0) is False
        with pytest.raises(OSError):  # As Python's own web server does it, which Windows used to let in.
            HTTPServer(("127.0.0.1", server.server_port), None)
    finally:
        port = server.server_port
        server.server_close()
    assert wait_for_port("127.0.0.1", port, seconds=5) is True


# --- the real command ----------------------------------------------------------------------------------------------


def serve(folder: Path, port: int, log: Path) -> subprocess.Popen:
    with log.open("ab") as out:
        return subprocess.Popen([sys.executable, "-X", "utf8", "-m", "chaser_agent.cli", "serve", "--data-dir", str(folder), "--port", str(port)],
                                stdout=out, stderr=out, stdin=subprocess.DEVNULL, env={**os.environ, "PYTHONPATH": SOURCE})


def test_the_real_service_refuses_a_twin_and_records_being_killed(tmp_path: Path) -> None:
    folder, log = tmp_path / "data", tmp_path / "service.log"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    first = serve(folder, port, log)
    try:
        wait_until(lambda: read(folder)[0].get("state") == "ready", first)
        wait_until(lambda: b"Agent tools" in log.read_bytes(), first)  # It says so at once, not when its output buffer fills.
        twin = serve(folder, port, log)
        assert twin.wait(PATIENCE) == 3 and b"already running with this data folder" in log.read_bytes()
        assert read(folder)[0]["pid"] == first.pid or os.name == "nt"  # On Windows the process may be a launcher for the real one.
    finally:
        first.kill()
        first.wait(PATIENCE)
    again = serve(folder, port, log)
    try:
        wait_until(lambda: events(folder)[-1:] == ["ready"] and "cut_off" in events(folder), again)
        assert events(folder) == ["starting", "ready", "cut_off", "starting", "ready"]
        assert set(read(folder)[1][-1]["steps"]) == {"folder_and_port", "tools_and_saved_tasks", "server"}
    finally:
        again.kill()
        again.wait(PATIENCE)


def wait_until(ready, process: subprocess.Popen) -> None:
    deadline = time.monotonic() + PATIENCE
    while not ready():
        assert time.monotonic() < deadline and process.poll() is None, "it did not get there"
        time.sleep(0.2)


# --- living longer than its launcher -------------------------------------------------------------------------------

CHILD = "import sys; from chaser_agent.process_limits import hold_ancestors; print(hold_ancestors(), flush=True); sys.stdin.readline()"
LAUNCHER = ("import subprocess, sys; child = subprocess.Popen([sys.executable, '-c', sys.argv[1]], stdin=sys.stdin, stdout=subprocess.PIPE, text=True);"
            "print(child.stdout.readline().strip(), flush=True)")


@pytest.mark.skipif(os.name != "nt", reason="Only Windows kills by numbers it has used again")
def test_a_finished_launchers_number_stays_taken_while_the_service_runs() -> None:
    launcher = subprocess.Popen([sys.executable, "-c", LAUNCHER, CHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": SOURCE})
    assert int(launcher.stdout.readline()) >= 2  # Its launcher, and this test above that.
    launcher.wait(PATIENCE)
    launcher._handle.Close()  # This test was holding it too.
    assert number_is_taken(launcher.pid)
    launcher.stdin.close()  # The service ends.
    deadline = time.monotonic() + 30
    while number_is_taken(launcher.pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not number_is_taken(launcher.pid)


OWNER = ("import subprocess, sys, threading; from chaser_agent.agent.reasoners import _run_capturing;"
         "_run_capturing([sys.executable, '-c', 'import os, time; print(os.getpid(), file=open(' + repr(sys.argv[1]) + ', \"w\"), flush=True); time.sleep(600)'],"
         " stdin='', timeout=600, cancel=threading.Event())")


@pytest.mark.skipif(os.name != "nt", reason="Windows ends the group when its last owner goes")
def test_nothing_it_started_keeps_running_after_the_service_is_killed(tmp_path: Path) -> None:
    mark = tmp_path / "pid.txt"
    owner = subprocess.Popen([sys.executable, "-c", OWNER, str(mark)], env={**os.environ, "PYTHONPATH": SOURCE})
    wait_until(lambda: mark.is_file() and mark.read_text().strip(), owner)
    worker = int(mark.read_text())
    assert number_is_taken(worker)
    subprocess.run(["taskkill", "/F", "/PID", str(owner.pid)], capture_output=True, check=False)  # That process only, not its tree.
    owner.kill()
    deadline = time.monotonic() + 60
    while number_is_taken(worker) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not number_is_taken(worker)


def number_is_taken(pid: int) -> bool:
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = ctypes.c_void_p
    process = kernel32.OpenProcess(0x1000, False, pid)
    if process:
        kernel32.CloseHandle(ctypes.c_void_p(process))
    return bool(process)
