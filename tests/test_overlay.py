"""The desktop overlay: how it's started, reached and built. The window itself is checked by hand on Windows."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import threading
from pathlib import Path

import pytest

from chaser_agent import chaser_cli, chaser_home, shortcuts
from chaser_agent.overlay import __main__ as helper
from chaser_agent.overlay import build as builder
from chaser_agent.overlay import launcher
from chaser_agent.overlay import package as packager

NATIVE = builder.NATIVE / "ChaserOverlay.cs"
CONSOLE = Path(chaser_home.__file__).resolve().parent / "console"
windows_only = pytest.mark.skipif(os.name != "nt", reason="the overlay is a Windows program")


@pytest.fixture(autouse=True)
def own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CHASER_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.delenv(launcher.EXE_ENV, raising=False)
    (tmp_path / "home").mkdir()
    return tmp_path / "home"


# --- The connection ------------------------------------------------------------------------------

def test_the_token_is_never_on_a_command_line(own_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token = "a" * 64
    (own_home / "overlay-app").mkdir()
    (own_home / "overlay-app" / builder.EXE).write_bytes(b"")
    seen: list[list[str]] = []
    monkeypatch.setattr(launcher, "read_private_control_token", lambda _folder: token)
    monkeypatch.setattr(launcher, "send", lambda command, wait=0: {"ok": True} if seen else None)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda command, **_: seen.append(command))
    ok, _, _ = launcher.start("panel")
    assert ok and token not in " ".join(seen[0]) and "--token" not in seen[0]
    assert seen[0][-2:] == ["--level", "panel"]


def test_the_helper_that_prints_the_token_refuses_a_terminal(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(helper, "connect", lambda **_: pytest.fail("it must not even look"))

    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr("sys.stdout", Terminal())
    assert helper.main(["connect"]) == 2


def test_connect_starts_the_service_only_when_it_may(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher.setup_checks, "gateway_health", lambda _port: None)
    monkeypatch.setattr(launcher.gateway_service, "start_detached", lambda *_a, **_k: pytest.fail("a stopped service must stay stopped"))
    assert launcher.connect(may_start=False) == {"chaser_overlay": 1, "ok": False, "message": "Chaser isn't running."}
    monkeypatch.setattr(launcher.gateway_service, "start_detached", lambda *_a, **_k: (True, "running"))
    monkeypatch.setattr(launcher, "read_private_control_token", lambda _folder: "b" * 64)
    monkeypatch.setattr(launcher, "_answers_to", lambda _port, _token: False)
    refused = launcher.connect(may_start=True)
    assert not refused["ok"] and "Another Chaser" in refused["message"] and "token" not in refused
    monkeypatch.setattr(launcher, "_answers_to", lambda _port, _token: True)
    reply = launcher.connect(may_start=True)
    assert reply["ok"] and reply["token"] == "b" * 64 and reply["shortcuts"]["summon"] == "Ctrl+Alt+Shift+C"
    assert json.dumps(reply).startswith('{"chaser_overlay"')  # the program looks for exactly this


def test_a_slow_or_failed_start_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher.setup_checks, "gateway_health", lambda _port: None)
    for fault, words in ((subprocess.TimeoutExpired("powershell", 240), "very busy"), (OSError("Couldn't make it private"), "Couldn't make it private")):
        def fail(*_a, _fault=fault, **_k):
            raise _fault

        monkeypatch.setattr(launcher.gateway_service, "start_detached", fail)
        reply = launcher.connect(may_start=True)
        assert reply["ok"] is False and words in reply["message"]


def test_a_private_copy_keeps_to_its_own_folder_and_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "Chaser"
    source = root / "app" / "src" / "chaser_agent"
    source.mkdir(parents=True)
    (root / "portable.json").write_text(json.dumps({"home": str(tmp_path / "mine"), "port": 8775}), encoding="utf-8")
    monkeypatch.setattr(chaser_home, "__file__", str(source / "chaser_home.py"))
    chaser_home.private_copy.cache_clear()
    try:
        assert chaser_home.home() == tmp_path / "mine" and chaser_home.load()["port"] == 8775  # though CHASER_AGENT_HOME names another
        assert chaser_home.load()["data_dir"] == str(tmp_path / "mine" / "data") and chaser_home.detect_chaseos() is None
        for broken in ('{"home": "relative", "port": 8775}', '{"home": "C:/x"}', '{"home": "C:/x", "port": 80}', "not json"):
            (root / "portable.json").write_text(broken, encoding="utf-8")
            chaser_home.private_copy.cache_clear()
            assert chaser_home.private_copy() == {}
    finally:
        monkeypatch.undo()
        chaser_home.private_copy.cache_clear()


@windows_only
def test_a_private_copy_carries_no_private_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plain = tmp_path / "Python"
    for name in ("python.exe", "LICENSE.txt", "Lib/os.py", "Lib/site-packages/mine.py", "Lib/test/x.py", "Scripts/pip.exe", "DLLs/_ssl.pyd", "DLLs/_tkinter.pyd"):
        (plain / name).parent.mkdir(parents=True, exist_ok=True)
        (plain / name).write_bytes(b"")

    def built(target: Path, **_: object) -> Path:
        (target / builder.EXE).write_bytes(b"MZ")
        return target / builder.EXE

    monkeypatch.setattr(packager.builder, "build", built)
    made = packager.package(tmp_path / "copy", python=plain)
    copy = tmp_path / "copy"
    names = {path.relative_to(copy).as_posix() for path in copy.rglob("*") if path.is_file()}
    assert {"Chaser.exe", "chaser.cmd", "READ ME.txt", "LICENSE", "python/python.exe", "python/LICENSE.txt", "python/DLLs/_ssl.pyd", "app/src/chaser_agent/chaser_home.py"} <= names
    assert not any(part in name for name in names for part in ("site-packages", "Lib/test", "Scripts", "_tkinter", "__pycache__", "settings.json", "control-token", ".env"))
    assert made["signed"] is False and json.loads((copy / "portable.json").read_text(encoding="utf-8")) == {"home": packager.HOME, "port": packager.PORT}
    with pytest.raises(builder.CannotBuild, match="already has something"):
        packager.package(copy, python=plain)


def test_each_settings_folder_has_its_own_overlay(tmp_path: Path) -> None:
    one, two = launcher.channel(tmp_path / "One"), launcher.channel(tmp_path / "Two")
    assert one != two and re.fullmatch(r"chaser-overlay-[0-9a-f]{16}", one)
    assert launcher.channel(Path(str(tmp_path / "one") + os.sep)) == (one if os.name == "nt" else launcher.channel(tmp_path / "one"))


def test_no_overlay_running_is_an_answer_not_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert launcher.send({"do": "status"}) is None and launcher.held_keys() == {}
    assert chaser_cli.main(["overlay", "status"]) == 3
    assert "chaser overlay" in capsys.readouterr().out


# --- Shortcuts -----------------------------------------------------------------------------------

def test_keys_the_overlay_holds_read_as_on_not_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shortcuts, "probe", lambda _chord: "taken")
    chosen = dict(chaser_home.DEFAULT_SHORTCUTS)
    states = {row["name"]: row["state"] for row in shortcuts.overview(chosen, {"summon": chosen["summon"], "stop": "Ctrl+Alt+Shift+Q"})}
    assert states["summon"] == "held" and states["stop"] == "taken"
    assert shortcuts.check_choice("summon", chosen["summon"], chosen) == chosen["summon"]  # choosing the same keys again is fine
    with pytest.raises(ValueError):
        shortcuts.check_choice("summon", "Ctrl+Alt+Shift+Q", chosen)


def test_the_open_keys_avoid_other_assistants_keys() -> None:
    assert chaser_home.DEFAULT_SHORTCUTS["summon"] not in {"Ctrl+Shift+Space", "Alt+Space", "Ctrl+Alt+Space", "Win+C"}
    assert shortcuts.label(chaser_home.DEFAULT_SHORTCUTS["summon"]) == chaser_home.DEFAULT_SHORTCUTS["summon"]


def test_the_window_looks_at_the_talk_keys_and_at_no_others() -> None:
    """Holding Ctrl and the Windows key starts it. Any other key only makes it give way, and which key it was is never kept or sent."""
    source = NATIVE.read_text(encoding="utf-8")
    look = source.split("void LookAtKeys()")[1].split("void Talk(string what)")[0]
    assert "if (all) for (int key = 8;" in look and "other = (key < 0x10" in look  # only while the talk keys are down, and only yes or no
    assert re.findall(r'names\.Add\(([^)]+)\)', look) == ['"ctrl"', '"alt"', '"shift"', '"win"', "own.Key"]  # what the page may be told, for its lights
    assert look.index("if (!watchingKeys)") < look.index("names.Add") and "SetWindowsHookEx" not in source
    words = (NATIVE.parent / "ChaserKeys.cs").read_text(encoding="utf-8")
    assert "engine.SetInputToNull();" in words and "SpeechRecognitionEngine" in words  # Windows' own, on this computer, and it lets go of the microphone
    page = (CONSOLE / "voice.js").read_text(encoding="utf-8")
    assert page.index("state = 'reading';\n      hud.ears(false);") > 0 and "hud.ears(true);" in page.split("state = 'listening';")[1][:120]


# --- The program and the page --------------------------------------------------------------------

def test_a_message_from_the_page_can_only_move_the_window() -> None:
    """The page talks to the window through a short list of words. None of them runs, reads or approves anything."""
    source = NATIVE.read_text(encoding="utf-8")
    page_words = set(re.findall(r'case "([a-z]+)":', source.split("void OnPage(")[1].split("// --- Commands")[0]))
    assert page_words == {"ready", "level", "view", "drag", "hide", "start", "keys", "talking", "peek", "small", "ears", "lights"}
    note_words = set(re.findall(r'act == "([a-z]+)"', source.split("void OnNote(")[1].split("void StartDrag(")[0]))
    assert note_words == {"start", "hide", "close", "drag"}
    pipe_words = set(re.findall(r'act [!=]= "([a-z]+)"', source.split("> Obey(")[1].split("// --- Windows")[0]))
    assert pipe_words == {"show", "hide", "toggle", "level", "capture", "summon", "quit", "status", "peek"}
    assert "AreHostObjectsAllowed = false" in source and "IsInPrivateModeEnabled = true" in source and "AreDevToolsEnabled = false" in source


def test_only_the_microphone_is_allowed_and_only_for_our_own_page() -> None:
    source = NATIVE.read_text(encoding="utf-8")
    rule = source.split("PermissionRequested +=")[1].split("};")[0]
    assert rule.count("CoreWebView2PermissionState.Allow") == 1 and "CoreWebView2PermissionKind.Microphone && OwnPage(args.Uri)" in rule
    # Esc belongs to the app you're in, except while you're talking.
    assert "Native.RegisterHotKey(Handle, HotCancel" in source and "Native.UnregisterHotKey(Handle, HotCancel" in source and "HoldEscape(false)" in source
    # What's inside the start screen leaves the page with it, so it can't be looked up again while a task is open.
    assert "$('welcome').hidden" not in (CONSOLE / "app.js").read_text(encoding="utf-8")
    # The page has other uses for Esc, on the document. While you're talking it cancels, and does nothing else.
    assert "window.addEventListener('keydown'" in (CONSOLE / "voice.js").read_text(encoding="utf-8")


def test_your_voice_can_never_say_yes_to_an_action() -> None:
    script = (CONSOLE / "voice.js").read_text(encoding="utf-8")
    assert "/approvals" not in script and "'approve'" not in script
    spoken = (CONSOLE / "app.js").read_text(encoding="utf-8").split("async function tell(")[1].split("async function send(")[0]
    assert "decide(" not in spoken and "session.pending.kind === 'question'" in spoken


@pytest.mark.parametrize("name", ["look.js", "overlay.js", "panel.js", "voice.js", "app.js"])
def test_the_page_never_turns_reported_words_into_markup(name: str) -> None:
    script = (CONSOLE / name).read_text(encoding="utf-8")
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", script)


def test_the_page_says_chaser_and_draws_no_pills() -> None:
    for name in ("look.js", "overlay.js", "panel.js", "voice.js"):
        script = (CONSOLE / name).read_text(encoding="utf-8")
        shown = re.findall(r"'([^'\n]*)'|`([^`\n]*)`", "\n".join(line for line in script.splitlines() if not line.strip().startswith("//")))
        assert not any("Chaser Agent" in a or "Chaser Agent" in b for a, b in shown), name
    for name in ("look.css", "overlay.css", "app.css", "panel.css"):
        style = (CONSOLE / name).read_text(encoding="utf-8")
        assert all(float(size) <= 12 for size in re.findall(r"border-radius:\s*(\d+(?:\.\d+)?)px", style)) and "999" not in style, name


def test_every_small_shape_shows_what_chaser_is_doing() -> None:
    """Small, there are no words: the picture has to say it's listening, working something out, working, stuck or waiting for you."""
    source, page = NATIVE.read_text(encoding="utf-8"), (CONSOLE / "overlay.js").read_text(encoding="utf-8")
    style, voice = (CONSOLE / "overlay.css").read_text(encoding="utf-8"), (CONSOLE / "voice.js").read_text(encoding="utf-8")
    assert 'which == "icon" || which == "side"' in source and "level === 'icon' || level === 'side'" in page
    named = set(re.findall(r"(\w+): '", page.split("const DOING = {")[1].split("};")[0]))
    assert named == {"opening", "listening", "reading", "shown", "speaking", "working", "needs", "blocked", "done"}
    assert all(f'[data-doing="{name}"]' in style for name in named)
    # The ring is whole on every side at both shapes, follows the window's own corners, and every state moves in its own way.
    assert '[data-level="side"] .signal' not in style and "--round: 8px;" in style and "int corners = full ? 1 : 2;" in source
    moves = {name: re.search(rf'\[data-doing="{name}"\][^{{]*\.signal::(?:before|after) \{{[^}}]*animation: (\w+)', style) for name in named}
    assert all(moves.values()) and all(f"@keyframes {move.group(1)} " in style for move in moves.values())
    assert "feed.waiting && (free ||" in page  # what needs you is never hidden behind "finished"
    faces = set(re.findall(r"'([a-z-]+)'", page.split("now !== told && {")[1].split("}")[0]))
    assert faces == {"awaiting-approval", "tracking", "dormant"} and all((builder.PICTURE.parent / f"{name}.mp4").is_file() for name in faces)
    # Holding the keys keeps the shape it was in: no jump to another size before it can listen.
    talk = source.split("void Talk(string what)")[1].split("void HoldEscape(")[0]
    assert "SetLevel(" not in talk and "if (!contact) { Peek(true);" in talk
    # The keys can be tried before they matter, and what's said then is never sent.
    app = (CONSOLE / "app.js").read_text(encoding="utf-8")
    assert "if (deaf) return;" in voice.split("function talk(")[1][:80] and "voice.deaf(Boolean(capturing));" in (CONSOLE / "app.js").read_text(encoding="utf-8")
    assert "if (practice) { off(); stage('heard', text); return; }" in voice.split("function confirm(text) {")[1].split("words = text;")[0]
    assert "const GUIDE = ['you', 'memory', 'look', 'key', 'shortcuts']" in app and "practiceBox(), talkChoice()," in app
    assert all("voice.practise(null);" in app.split(f"function {name}() {{")[1][:120] for name in ("renderSettings", "closeSettings"))
    # The bars are drawn from the microphone itself, and there's always a way to cancel on screen.
    assert "await new Promise((heard, reject)" in voice.split("async function opened(")[1].split("async function listen(")[0]  # "Listening" waits for sound
    assert "meter(Math.sqrt(" in voice and "'--level', level" in voice and "$('talk-cancel').hidden = false" in voice


@windows_only
def test_missing_webview2_libraries_say_what_to_do(tmp_path: Path) -> None:
    with pytest.raises(builder.CannotBuild, match="--webview2"):
        builder.libraries(tmp_path)


@windows_only
def test_the_program_compiles_and_runs(tmp_path: Path) -> None:
    try:
        builder.libraries(None)
    except builder.CannotBuild:
        pytest.skip("Microsoft's WebView2 libraries aren't on this computer")
    exe = builder.build(tmp_path / "app")
    assert exe.is_file() and {path.name for path in exe.parent.iterdir()} == {builder.EXE, builder.LOADER, builder.LICENCE, *builder.MANAGED}
    # The build has already run the program once, to draw its own icon, and stops if that fails.
    assert exe.read_bytes()[:2] == b"MZ"


@windows_only
def test_a_command_reaches_the_pipe_and_its_answer_comes_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Stands in for the program with a pipe of its own, so this needs no window."""
    script = ("$p = New-Object IO.Pipes.NamedPipeServerStream($env:PIPE); 'ready'; $p.WaitForConnection(); $b = ''; while (($c = $p.ReadByte()) -ne 10) { $b += [char]$c }; "
              "$r = [Text.Encoding]::UTF8.GetBytes('{\"ok\":true,\"heard\":' + $b + '}' + [char]10); $p.Write($r, 0, $r.Length); $p.WaitForPipeDrain(); $p.Dispose()")
    server = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], stdout=subprocess.PIPE, text=True, env={**os.environ, "PIPE": launcher.channel()})
    guard = threading.Timer(90, server.kill)
    guard.start()
    try:
        assert server.stdout is not None and server.stdout.readline().strip() == "ready"
        assert launcher.send({"do": "level", "level": "bar"}, wait=30) == {"ok": True, "heard": {"do": "level", "level": "bar"}}
        server.wait(30)
    finally:
        guard.cancel()
        server.kill()


def test_a_start_asked_for_during_a_quiet_check_is_kept_and_no_check_runs_before_the_page_is_ready() -> None:
    source = (builder.NATIVE / "ChaserOverlay.cs").read_text(encoding="utf-8")
    reach = source.split("void Reach(bool mayStart)")[1].split("void RereadKeys()")[0]
    assert reach.index("view.CoreWebView2 == null) return") < reach.index("startNext |= mayStart; return") < reach.index("service.Connect(mayStart)")
    assert reach.index("connecting = false;") < reach.index("if (StartWaiting(ok)) return;")
    assert "StartWaiting(ok);" in source.split("void RereadKeys()")[1].split("void Later(")[0]
