"""Keeping Chaser running: a supervisor that restarts the service if it stops, and an optional start at sign-in.

    chaser gateway            starts the supervisor in the background, which starts the service
    chaser gateway run        the supervisor in this terminal (what sign-in and `start` run)
    chaser gateway install    start Chaser whenever you sign in to Windows (per user, no admin)
    chaser gateway uninstall  stop doing that

The supervisor restarts the service after a crash, waiting longer each time (2 s up to a minute), and
starts over once the service has stayed up for two minutes. A service that is still there but has stopped answering
is restarted too. A stop request is a file in the data
folder, so stopping is clean and never races a restart. Only one supervisor looks after a data folder at a time, and if it
has gone, the window brings Chaser back, unless you were the one who stopped it. The supervisor itself runs no jobs: the service
answers the HUD, the terminal and its packs, and starts the schedules the person set with `chaser schedule`.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from chaser_agent import service_record, setup_checks

SUPERVISOR_PID = "gateway.pid"
SERVICE_PID = "service.pid"
STOP_FILE = "gateway.stop"
LOCK_FILE = "gateway.lock"  # held while a supervisor runs. The system lets go of it however that process ends.
OFF_FILE = "gateway.off"  # you stopped Chaser, so nothing brings it back until you start it
REVIVED_FILE = "gateway.revived"  # when a window last brought it back
REVIVE_EVERY = 120  # seconds between tries at that
END_WAIT = 30  # seconds to wait for the service to end before asking again
BACKOFF = (2, 5, 15, 30, 60)
CHECK_EVERY = 30  # seconds between asking the service whether it's there
SILENT_CHECKS = 10  # five minutes of no answer: a busy computer can be slow for a minute or two, and a restart cuts work off
STOP_WAIT = 60  # seconds for the supervisor to stop the service: it takes a while on a busy computer
STOPPED = "Chaser stopped. Its work and receipts are kept."
HEALTHY_AFTER = 120  # seconds up before a crash counts as new, not part of a loop
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "Chaser Agent"
# A hidden console, never DETACHED_PROCESS: with no console to share, Windows opened a blank terminal window for the
# supervisor when Python came from a virtual environment, and closing that window ended Chaser.
FLAGS = (getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)) if os.name == "nt" else 0
# The same for the service it starts.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BREAKAWAY = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000) if os.name == "nt" else 0


def source_root() -> Path:
    return Path(__file__).resolve().parents[1]


def service_command(settings: dict[str, Any]) -> list[str]:
    command = [sys.executable, "-X", "utf8", "-m", "chaser_agent.cli", "serve", "--data-dir", str(settings["data_dir"]),
               "--port", str(settings["port"]), "--memory-limit-mb", str(settings.get("memory_limit_mb") or 0)]
    for pack in settings.get("packs") or []:
        command += ["--pack", str(pack)]
    return command


def _env() -> dict[str, str]:
    path = os.pathsep.join(p for p in (str(source_root()), os.environ.get("PYTHONPATH", "")) if p)
    return {**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": path}


def _note(log: Path, text: str) -> None:
    try:
        with open(log, "a", encoding="utf-8") as stream:
            stream.write(f"{datetime.now(UTC).isoformat(timespec='seconds')} supervisor: {text}\n")
    except OSError:
        pass  # a line in the log is never worth losing the service for


def _asked_to_stop(stop: Path) -> bool:
    """A very busy Windows can refuse even this look. That isn't a request to stop, and it's asked again shortly."""
    try:
        return stop.exists()
    except OSError:
        return False


def _end(child: Any, log: Path, *, politely: bool = False) -> None:
    """End the service, however long that takes. Seen for real: a computer so busy that the process was still there 30
    seconds after it was told to end. The supervisor took that as an error and ended too, and nothing brought Chaser back."""
    tries = 0
    while child.poll() is None:
        try:
            child.terminate() if politely and not tries else child.kill() if tries < 2 else _kill_tree(child.pid)
        except (OSError, subprocess.SubprocessError) as problem:
            _note(log, f"trouble ending the service: {problem}")
        try:
            child.wait(END_WAIT)
        except subprocess.TimeoutExpired:
            tries += 1
            _note(log, f"the service is still ending after {tries * END_WAIT} s. This computer is very busy. Asking it again")


def _hold(folder: Path) -> Any:
    """The open lock file if this process may look after the folder, or None if another supervisor already does."""
    handle = open(folder / LOCK_FILE, "a+b")
    if service_record._lock(handle):
        return handle
    handle.close()
    return None


def looked_after(settings: dict[str, Any]) -> bool:
    """Whether a supervisor is there, which will bring the service back by itself."""
    try:
        handle = _hold(Path(settings["data_dir"]))
    except OSError:
        return False
    if handle is None:
        return True
    handle.close()
    return False


def may_revive(settings: dict[str, Any]) -> bool:
    """Whether Chaser is off and nobody meant it to be: it has run here, you didn't stop it, and no supervisor is on it."""
    folder = Path(settings["data_dir"])
    try:
        if (folder / OFF_FILE).exists() or not (folder / "service.json").exists():
            return False
        tried = folder / REVIVED_FILE
        if tried.exists() and 0 <= time.time() - tried.stat().st_mtime < REVIVE_EVERY:
            return False
    except OSError:
        return False
    return setup_checks.port_free(int(settings["port"])) and not looked_after(settings)


def revive(settings: dict[str, Any], *, wait: float = 60) -> tuple[bool, str]:
    folder = Path(settings["data_dir"])
    (folder / REVIVED_FILE).write_text("tried", encoding="ascii")
    _note(folder / "service.log", "Chaser was off and nobody had stopped it, so its window is starting it again")
    return start_detached(settings, wait=wait)


def supervise(settings: dict[str, Any], *, max_restarts: int | None = None, sleep: Callable[[float], None] = time.sleep,
              command: list[str] | None = None, healthy_after: float = HEALTHY_AFTER,
              check_every: float = CHECK_EVERY) -> int:
    """Run the service and restart it when it stops, until asked to stop. Returns how many times it restarted."""
    folder = Path(settings["data_dir"])
    if not folder.exists():
        setup_checks.make_private_folder(folder)
    log, stop = folder / "service.log", folder / STOP_FILE
    held = _hold(folder)
    if held is None:
        _note(log, "another supervisor already looks after Chaser here, so this one isn't needed")
        return 0
    for name in (STOP_FILE, OFF_FILE):
        (folder / name).unlink(missing_ok=True)
    (folder / SUPERVISOR_PID).write_text(str(os.getpid()), encoding="ascii")
    if command is None:  # the real service, not a test's stand-in: serve any messaging channels beside it
        from chaser_agent import channels

        channels.start_background(settings, lambda line: _note(log, line))
    restarts, failures = 0, 0
    try:
        while True:
            started = time.monotonic()
            child = None
            try:
                with open(log, "ab") as out, open(str(log) + ".err", "ab") as err:
                    child = subprocess.Popen(command or service_command(settings), cwd=str(folder), env=_env(),
                                             stdin=subprocess.DEVNULL, stdout=out, stderr=err, creationflags=NO_WINDOW)
                (folder / SERVICE_PID).write_text(str(child.pid), encoding="ascii")
            except OSError as problem:  # couldn't start it just now: wait and try again, like any other stop
                _note(log, f"trouble starting the service: {problem}")
            answered, silent, asked = False, 0, time.monotonic()
            while child is not None and child.poll() is None:
                if _asked_to_stop(stop):
                    _end(child, log, politely=True)
                    break
                if time.monotonic() - asked >= check_every:
                    try:
                        there = setup_checks.gateway_health(int(settings["port"]), timeout=10) is not None
                    except Exception as problem:  # noqa: BLE001 - whatever went wrong in asking, the service is still looked after
                        _note(log, f"trouble asking whether the service is there: {type(problem).__name__}: {problem}")
                        there = False
                    answered, silent, asked = answered or there, 0 if there else silent + 1, time.monotonic()
                    if answered and silent >= SILENT_CHECKS:  # one that never answered is still starting
                        _note(log, f"the service has not answered {silent} times in a row, so it is being restarted")
                        _end(child, log)
                        break
                sleep(0.5)
            if _asked_to_stop(stop):
                _note(log, "stopped on request")
                return restarts
            failures = 1 if time.monotonic() - started >= healthy_after else failures + 1
            wait = BACKOFF[min(failures - 1, len(BACKOFF) - 1)]
            _note(log, f"the service stopped (code {child.returncode if child else 'none'}); starting it again in {wait} s")
            if max_restarts is not None and restarts >= max_restarts:
                return restarts
            restarts += 1
            sleep(wait)
            if _asked_to_stop(stop):
                _note(log, "stopped on request")
                return restarts
    finally:
        for name in (SUPERVISOR_PID, SERVICE_PID, STOP_FILE):
            try:
                (folder / name).unlink(missing_ok=True)
            except OSError:
                pass  # a very busy Windows can refuse this too, and the next supervisor writes its own
        held.close()


def start_detached(settings: dict[str, Any], *, wait: float = 60) -> tuple[bool, str]:
    """Start the supervisor in the background and wait until the service answers."""
    port = int(settings["port"])
    health = setup_checks.on_port(port)
    if health and health.get("service") == "chaser-agent":
        return True, f"Chaser is already running on http://127.0.0.1:{port}/"
    if not setup_checks.port_free(port):
        return False, f"Another program is using port {port}. Choose another with: chaser setup"
    folder = Path(settings["data_dir"])
    if not folder.exists():
        setup_checks.make_private_folder(folder)
    (folder / OFF_FILE).unlink(missing_ok=True)
    log = folder / "service.log"
    if looked_after(settings):  # it's between two tries at the service: a second supervisor would only get in its way
        return _answer(port, wait, log)
    command = [sys.executable, "-X", "utf8", "-m", "chaser_agent", "gateway", "run"]
    with open(str(log) + ".supervisor", "ab") as out:
        try:
            # Out of the terminal's job too, so closing the terminal that started it doesn't end Chaser.
            process = subprocess.Popen(command, cwd=str(folder), env=_env(), stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                       creationflags=FLAGS | BREAKAWAY, start_new_session=os.name != "nt", close_fds=True)
        except OSError:
            process = subprocess.Popen(command, cwd=str(folder), env=_env(), stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                       creationflags=FLAGS, start_new_session=os.name != "nt", close_fds=True)
    return _answer(port, wait, log, lambda: process.poll() is not None and not looked_after(settings))


def _answer(port: int, wait: float, log: Path, gave_up: Callable[[], bool] = lambda: False) -> tuple[bool, str]:
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if gave_up():
            return False, f"Chaser stopped as it started. See {log}.err"
        health = setup_checks.gateway_health(port, timeout=1)
        if health and health.get("service") == "chaser-agent":
            return True, f"Chaser is running on http://127.0.0.1:{port}/, and comes back by itself if it stops"
        time.sleep(0.5)
    return False, f"Chaser didn't answer within {int(wait)} seconds. See {log}.err"


def _listening_pid(port: int) -> int | None:
    if os.name != "nt":
        return None
    try:
        done = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in done.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1] == f"127.0.0.1:{port}" and parts[3].upper() == "LISTENING":
            return int(parts[4])
    return None


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30)
    else:
        import signal

        os.kill(pid, signal.SIGTERM)


def stop(settings: dict[str, Any]) -> tuple[bool, str]:
    """Stop the service and its supervisor. Only a free port counts as stopped: no answer can just mean a busy computer."""
    port, folder = int(settings["port"]), Path(settings["data_dir"])
    if folder.exists():
        (folder / OFF_FILE).write_text("stopped on purpose", encoding="ascii")
    if setup_checks.port_free(port):
        if folder.exists() and looked_after(settings):  # between two tries at starting it
            (folder / STOP_FILE).write_text("stop", encoding="ascii")
            _until(lambda: not looked_after(settings), STOP_WAIT)
            return True, STOPPED
        return True, "Chaser isn't running."
    health = setup_checks.on_port(port)
    if health and health.get("service") != "chaser-agent":
        return True, "Chaser isn't running."
    supervised = (folder / SUPERVISOR_PID).exists()
    if supervised:
        (folder / STOP_FILE).write_text("stop", encoding="ascii")  # the supervisor stops the service and exits
        if _until(lambda: setup_checks.port_free(port), STOP_WAIT):
            _until(lambda: not (folder / SUPERVISOR_PID).exists(), 10)  # it runs from Chaser's own folder too
            return True, STOPPED
    # No supervisor did it (started by Start-ChaserAgent.ps1 or an older version): stop the process itself. The request
    # to stop stays for a supervisor that is only slow, or it would start the service again. A new one clears it.
    pid = _listening_pid(port)
    if pid is None:
        return (True, STOPPED) if setup_checks.port_free(port) else (False, f"Couldn't find Chaser's process on port {port}.")
    if not health and pid != _recorded(folder / SERVICE_PID):
        return False, f"Something on port {port} isn't answering, so Chaser left it alone. Try again in a minute."
    _kill_tree(pid)
    if _until(lambda: setup_checks.port_free(port), 20):
        return True, STOPPED
    return False, "Chaser is still running. Try again."


def _until(done: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)
    return True


def _recorded(file: Path) -> int | None:
    try:
        return int(file.read_text(encoding="ascii"))
    except (OSError, ValueError):
        return None


# --- Starting at sign-in ----------------------------------------------------------------------

def sign_in_command() -> str:
    """What Windows runs at sign-in: the supervisor, with no console window."""
    windowless = Path(sys.executable).with_name("pythonw.exe")
    python = windowless if windowless.is_file() else Path(sys.executable)
    return f'"{python}" -X utf8 -m chaser_agent gateway run'


def installed() -> str | None:
    """The sign-in command if Chaser starts at sign-in, else None."""
    if os.name != "nt":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return str(winreg.QueryValueEx(key, RUN_VALUE)[0])
    except OSError:
        return None


def install() -> str:
    if os.name != "nt":
        raise OSError("Starting at sign-in is only set up on Windows so far. Run `chaser gateway run` from your own service manager.")
    import winreg

    command = sign_in_command()
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, command)
    return command


def uninstall() -> bool:
    if os.name != "nt" or installed() is None:
        return False
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.DeleteValue(key, RUN_VALUE)
    return True


def follow(paths: list[Path], *, lines: int = 40, poll: float = 0.5, out=sys.stdout) -> None:
    """Print the last lines of each log, then new lines as they're written, until Ctrl+C."""
    positions: dict[Path, int] = {}
    for path in paths:
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace").splitlines()
            out.write("\n".join(text[-lines:]) + ("\n" if text else ""))
            positions[path] = path.stat().st_size
    out.flush()
    while True:
        time.sleep(poll)
        for path in paths:
            if not path.is_file():
                continue
            size = path.stat().st_size
            start = positions.get(path, 0)
            if size < start:
                start = 0  # the log was replaced
            if size > start:
                with open(path, "rb") as stream:
                    stream.seek(start)
                    out.write(stream.read().decode("utf-8", errors="replace").replace("\r\n", "\n"))
                out.flush()
            positions[path] = size
