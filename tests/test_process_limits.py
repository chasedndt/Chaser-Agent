"""The memory ceiling really stops a runaway child and leaves ordinary work alone, and what a person waits for goes ahead of background work."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from threading import Event

import pytest

from chaser_agent.agent.reasoners import _run_cancellable
from chaser_agent.integrations.mcp_stdio import McpStdioClient

ABOVE_NORMAL, BELOW_NORMAL = 0x8000, 0x4000
PYTHON = getattr(sys, "_base_executable", None) or sys.executable  # A virtual environment's python.exe is only a launcher for this one.
MINE = "import ctypes; k = ctypes.WinDLL('kernel32'); k.GetCurrentProcess.restype = ctypes.c_void_p; k.GetPriorityClass.argtypes = [ctypes.c_void_p]; mine = lambda: k.GetPriorityClass(k.GetCurrentProcess())"
SERVER = MINE + """
import json, sys
for line in sys.stdin:
    asked = json.loads(line)
    result = {"initialize": {}, "tools/list": {"tools": [{"name": "priority", "description": "Mine.", "inputSchema": {}}]}}.get(asked["method"], {"content": [{"type": "text", "text": str(mine())}]})
    print(json.dumps({"jsonrpc": "2.0", "id": asked.get("id"), "result": result}), flush=True)
"""
ALLOCATE = "import sys\ntry:\n    block = bytearray({mb} * 1024 * 1024)\nexcept MemoryError:\n    sys.exit(42)\nprint('ok')"


def _run(limit_mb: int, allocate_mb: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "chaser_agent.process_limits", "--process-mb", str(limit_mb), "--",
         sys.executable, "-c", ALLOCATE.format(mb=allocate_mb)],
        capture_output=True, text=True, timeout=90, check=False,
    )


def test_a_child_over_the_ceiling_cannot_allocate() -> None:
    assert _run(256, 1024).returncode == 42


def test_a_child_under_the_ceiling_runs_normally() -> None:
    done = _run(512, 16)
    assert done.returncode == 0
    assert done.stdout.strip() == "ok"


def test_limits_must_be_positive() -> None:
    from chaser_agent.process_limits import limit_memory

    try:
        limit_memory(process_mb=0)
    except ValueError:
        return
    raise AssertionError("A zero limit should be refused")


@pytest.mark.skipif(os.name != "nt", reason="Windows priorities")
def test_a_service_started_behind_background_work_moves_ahead_of_it() -> None:
    done = subprocess.run([sys.executable, "-c", MINE + "; from chaser_agent.process_limits import go_ahead; print(mine(), go_ahead(), mine())"],
                          capture_output=True, text=True, timeout=90, check=False, creationflags=BELOW_NORMAL)
    assert done.stdout.split() == [str(BELOW_NORMAL), "True", str(ABOVE_NORMAL)], done.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows priorities")
def test_a_question_goes_ahead_before_it_loads_anything_else() -> None:
    # Loading is most of what a short command does, and at normal priority half a second of it took 28 on a busy computer.
    watch = ("import runpy, sys; from chaser_agent import process_limits\n"
             "def raised(): print('ahead' if 'chaser_agent.source_card' not in sys.modules else 'late', flush=True)\n"
             "process_limits.go_ahead = raised; sys.argv = ['chaser', *sys.argv[1:]]\n"
             "runpy.run_module('chaser_agent.cli', run_name='__main__')")
    for command, said in (["ask", "--help"], "ahead"), (["rank", "--help"], "usage:"):
        done = subprocess.run([sys.executable, "-c", watch, *command], capture_output=True, text=True, timeout=300, check=False)
        assert done.stdout.split()[0] == said, done.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows priorities")
def test_a_models_program_and_a_tool_server_go_ahead_of_background_work(tmp_path: Path) -> None:
    code, said = _run_cancellable([PYTHON, "-c", MINE + "; print(mine())"], stdin="", timeout=60, cancel=Event())
    assert (code, said.strip()) == (0, str(ABOVE_NORMAL))
    (tmp_path / "server.py").write_text(SERVER, encoding="utf-8")
    client = McpStdioClient([PYTHON, str(tmp_path / "server.py")], allowed_tools=frozenset({"priority"}), timeout=60)
    try:
        assert client.call("priority", {}) == str(ABOVE_NORMAL)
    finally:
        client.close()
