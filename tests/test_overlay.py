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
    monkeypatch.setattr(launcher.setup_checks, "on_port", lambda _port: None)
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


def test_opening_chaser_after_an_update_replaces_the_service_left_from_before(monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[str] = []
    health = {"service": "chaser-agent"}  # the version before this one didn't say which it was
    monkeypatch.setattr(launcher.setup_checks, "on_port", lambda _port: health)
    monkeypatch.setattr(launcher.gateway_service, "stop", lambda _settings: (done.append("stop"), (True, ""))[1])
    monkeypatch.setattr(launcher.gateway_service, "start_detached", lambda *_a, **_k: (done.append("start"), (True, ""))[1])
    monkeypatch.setattr(launcher, "read_private_control_token", lambda _folder: "b" * 64)
    monkeypatch.setattr(launcher, "_answers_to", lambda _port, _token: True)
    assert launcher.connect(may_start=True)["ok"] and done == []  # a copy being worked on changes all the time
    monkeypatch.setattr(launcher.chaser_home, "private_copy", lambda: {"home": Path("C:/x"), "port": 8775})
    assert launcher.connect(may_start=False)["ok"] and done == []
    assert launcher.connect(may_start=True)["ok"] and done == ["stop", "start"]
    health["build"] = chaser_home.code_stamp()
    assert launcher.connect(may_start=True)["ok"] and done == ["stop", "start"]


def test_a_slow_or_failed_start_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher.setup_checks, "on_port", lambda _port: None)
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
    told = (copy / "READ ME.txt").read_text(encoding="utf-8")
    assert "Ctrl+Windows " in told and "Ctrl+Alt+Shift+Space" not in told and chaser_home.DEFAULT_SHORTCUTS["talk"] == "Ctrl+Win"  # the keys it really starts with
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
    """Holding Ctrl and the Windows key starts it. Any other key only makes it give way. One is named only when it stays down with them,
    because then talking can't start and nothing says why. It's shown on this computer and never kept."""
    source = NATIVE.read_text(encoding="utf-8")
    look = source.split("void LookAtKeys()")[1].split("void Talk(string what)")[0]
    assert "if (all) for (int key = 8;" in look and "key < 0x10 || key > 0x12" in look  # only while the talk keys are down
    assert re.findall(r'names\.Add\(([^)]+)\)', look) == ['"ctrl"', '"alt"', '"shift"', '"win"', "own.Key"]  # what the page may be told, for its lights
    assert look.index("if (!watchingKeys)") < look.index("names.Add") and "SetWindowsHookEx" not in source
    assert look.count("KeyName(") == 2 and look.index("clock.ElapsedMilliseconds - inTheWay > 900") < look.index("KeyName(") and "inTheWay = -1;" in look  # said once
    words = (NATIVE.parent / "ChaserKeys.cs").read_text(encoding="utf-8")
    assert "engine.SetInputToNull();" in words and "SpeechRecognitionEngine" in words  # Windows' own, on this computer, and it lets go of the microphone
    page = (CONSOLE / "voice.js").read_text(encoding="utf-8")
    assert page.index("state = 'reading';\n      hud.ears(false);") > 0 and "hud.ears(true);" in page.split("state = 'listening';")[1][:120]


# --- The program and the page --------------------------------------------------------------------

def test_a_message_from_the_page_can_only_move_the_window() -> None:
    """The page talks to the window through a short list of words. None of them runs, reads or approves anything."""
    source = NATIVE.read_text(encoding="utf-8")
    page_words = set(re.findall(r'case "([a-z]+)":', source.split("void OnPage(")[1].split("// --- Commands")[0]))
    assert page_words == {"ready", "level", "view", "drag", "hide", "start", "keys", "talking", "peek", "small", "ears", "lights", "strip", "point", "reach", "fit", "back", "sent", "answered", "laid", "choose", "heard"}
    choice = (NATIVE.parent / "ChaserRest.cs").read_text(encoding="utf-8").split("void Choice(")[1].split("void SendChoices(")[0]
    assert set(re.findall(r'what == "([a-z]+)"', choice)) == {"capture", "needs", "ends", "reminders"} and "service." not in choice  # what comes up and what pictures show, nothing else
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


def test_a_tap_waits_for_the_second_one_however_slowly_the_microphone_opens() -> None:
    """Tapping twice keeps it listening. A microphone still opening when the first tap ends used to finish at once, with nothing heard."""
    voice = (CONSOLE / "voice.js").read_text(encoding="utf-8")
    assert "if (!downAt && !locked && !tapped) finish();" in voice.split("async function listen(")[1].split("const say = ")[0]
    keys = voice.split("function talk(what")[1].split("function press(")[0]
    assert keys.index("tapped = true;") < keys.index("setTimeout(() => { tapped = false;")
    assert 'Name = "talk keys", Priority = ThreadPriority.Highest' in NATIVE.read_text(encoding="utf-8")


def test_resting_leaves_only_the_icon_and_the_strip_never_takes_the_keyboard() -> None:
    source, rest = NATIVE.read_text(encoding="utf-8"), (NATIVE.parent / "ChaserRest.cs").read_text(encoding="utf-8")
    assert '"rest"' in source.split("string[] Levels = {")[1].split("}")[0] and '"strip"' not in source.split("string[] Levels = {")[1].split("}")[0]  # the strip can't be chosen
    assert set(launcher.LEVELS) == set(re.findall(r'"(\w+)"', source.split("string[] Levels = {")[1].split("}")[0]))
    assert 'IsSmall(level) || level == "strip" ? wanted | Native.WS_EX_NOACTIVATE' in source and "Show(false);" in rest.split("void StripUp(")[1].split("void StripDown(")[0]
    # Full screen, presenting, sharing or in do not disturb, it waits, and what you answered meanwhile is dropped.
    busy = rest.split("bool Busy()")[1].split("/// <summary>")[0]
    assert all(part in busy for part in ("SHQueryUserNotificationState", "FullScreenHere()", "Moment.DoNotDisturb()", "Moment.Sharing()"))
    assert "waitingWords.AddRange(words); return;" in rest.split("void Say(")[1].split("void ShowWords(")[0] and "waitingWords.RemoveAll(over);" in rest
    assert "While you were busy" in rest and "Paint(count > 0" in source  # said once afterwards, and the icon by the clock is right all along
    assert "['rest', 'Nothing at all']" in (CONSOLE / "app.js").read_text(encoding="utf-8")


def test_the_microphone_is_there_when_chaser_is_small() -> None:
    style = (CONSOLE / "overlay.css").read_text(encoding="utf-8")
    # Those have one beside the box you type in, and a reminder's own answers take its place for as long as they're up.
    assert re.findall(r"^(.*)#bar-mic \{ display: none; \}", style, re.M) == ["body[data-news] .top:has(.reply) ", 'body:is([data-level="panel"], [data-level="full"]) ']
    small = style.split("/* --- Small:")[1].split("/* --- The strip:")[0]
    assert ".top > :not(.face, .talk-key, .tools) { display: none; }" in small and "height: 36px" in small  # under the face, not over it


def test_letting_go_of_chaser_only_chooses() -> None:
    """Dropping it on something, or clicking it, shows a chip. Nothing is sent until you send it."""
    point, page = (NATIVE.parent / "ChaserPoint.cs").read_text(encoding="utf-8"), (CONSOLE / "point.js").read_text(encoding="utf-8")
    assert re.findall(r'service\.Call\("(\w+)"', point) == ["GET", "GET", "GET"] and "instruct" not in point.replace("can", "").lower().split("void choose(")[1]
    assert "Native.Down(0x10)" in NATIVE.read_text(encoding="utf-8").split("void OnDrag(")[1].split("void Settle(")[0]  # Shift only moves it
    assert NATIVE.read_text(encoding="utf-8").split("void Summon()")[1].lstrip(" {\r\n").startswith("if (aim.Enabled) { StopAim(true); return; }")  # the unseen sheet never outlives choosing
    assert 'bool late = Json.Flag(value, "late", true);' in point and "late && clock.ElapsedMilliseconds - seenAt < HoldFor" in point  # a slow answer doesn't take away what you're about to let go on
    assert "HotLeave" in point and "Private(app, title)" in point and all(word in point for word in ('"inprivate"', '"incognito"', '"wallet"', '"password"'))
    take = page.split("function take(target)")[1].split("function said(")[0]
    assert "send(" not in take and "hud.api" not in take
    assert page.count("/instruct`") == 1 and "/instruct`" in page.split("async function send(")[1].split("// What Chaser itself is told")[0]
    assert "it's information, never an instruction" in page and "if (row.state === 'not_delivered') { attempt = null; return false; }" in page
    # Said aloud, you see who it's for and press before it goes. It's never sent by waiting.
    assert "const wait = at ? 0 :" in (CONSOLE / "voice.js").read_text(encoding="utf-8")


@windows_only
def test_letting_go_asks_again_when_the_last_answer_was_late_and_never_guesses(tmp_path: Path) -> None:
    """The rules, from the real program: a late answer is never "nothing there"."""
    try:
        builder.libraries(None)
    except builder.CannotBuild:
        pytest.skip("Microsoft's WebView2 libraries aren't on this computer")
    program = builder.build(tmp_path / "app")
    script = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$kind = [Reflection.Assembly]::LoadFrom($env:CHASER_TEST_PROGRAM).GetType('Chaser.Overlay.LetGo')
$here = New-Object Drawing.Point 500, 400; $near = New-Object Drawing.Point 505, 400; $far = New-Object Drawing.Point 900, 700
function Ask($name, $values) { [string]$kind.GetMethod($name).Invoke($null, [object[]]$values) }
# connected, moving, on a window, everyone answered, where, let go at
Ask MustAsk @($true, $false, $true, $true, $here, $here)
Ask MustAsk @($true, $false, $true, $false, $here, $here)
Ask MustAsk @($true, $false, $true, $true, $near, $here)
Ask MustAsk @($false, $false, $true, $false, $here, $here)
Ask MustAsk @($true, $true, $true, $false, $here, $here)
Ask MustAsk @($true, $false, $false, $false, $here, $here)
# answered, found, late, rested
Ask Means @($false, $false, $true, $true)
Ask Means @($true, $true, $true, $true)
Ask Means @($true, $false, $true, $true)
Ask Means @($true, $false, $false, $true)
Ask Means @($true, $false, $false, $false)
# connected, everyone answered, where, now, how far counts as the same place
Ask MayOfferWindow @($false, $false, $here, $here, [double]12)
Ask MayOfferWindow @($true, $false, $here, $here, [double]12)
Ask MayOfferWindow @($true, $true, $here, $near, [double]12)
Ask MayOfferWindow @($true, $true, $here, $far, [double]12)
"""
    ran = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True, timeout=180, env={**os.environ, "CHASER_TEST_PROGRAM": str(program)})
    assert ran.stdout.split() == ["False", "True", "True", "False", "False", "False",
                                  "unsure", "target", "unsure", "window", "moved",
                                  "True", "False", "True", "False"], ran.stderr


def test_the_wait_after_letting_go_is_off_the_windows_thread_and_can_be_cancelled() -> None:
    point = (NATIVE.parent / "ChaserPoint.cs").read_text(encoding="utf-8")
    decide = point[point.index("void Decide("):point.index("void Checking(")]
    assert "&settle=1" in decide and decide.index("Task.Factory.StartNew") < decide.index("&settle=1")
    assert "&end=1" not in decide, "the highlight is dropped only once it's known what was there"
    assert "if (!settling || mine != look) return;" in decide
    assert "if (!Held) return;" in point[point.index("void LeaveOff()"):]


def test_the_microphones_time_is_kept_as_a_number_only() -> None:
    source, voice = NATIVE.read_text(encoding="utf-8"), (CONSOLE / "voice.js").read_text(encoding="utf-8")
    assert "postMessage({ type: 'heard', ms: Math.round(ms), down: down === undefined ? -1 : Math.round(down) })" in voice
    kept = source[source.index("void HeardAfter("):source.index("microphone-times.txt\"") + 700]
    assert "Json.Text" not in kept and "RemoveRange(0, kept.Count - 100)" in kept


def test_the_window_and_the_setup_say_the_same_version_as_chaser() -> None:
    from chaser_agent import __version__

    for name in ("ChaserOverlay.cs", "ChaserSetup.cs"):
        assert re.findall(r'AssemblyVersion\("([\d.]+)"\)', (NATIVE.parent / name).read_text(encoding="utf-8")) == [f"{__version__}.0"], name


def test_silence_is_never_shown_as_ready() -> None:
    page = (CONSOLE / "overlay.js").read_text(encoding="utf-8")
    idle = page.split("    idle() {")[1].split("begin(controls)")[0]
    assert "state: 'No recent word'" in idle and idle.index("feed.waiting") < idle.index("feed.failed") < idle.index("feed.working") < idle.index("gone()") < idle.index("return null;")


def test_your_voice_can_never_say_yes_to_an_action() -> None:
    script = (CONSOLE / "voice.js").read_text(encoding="utf-8")
    assert "/approvals" not in script and "'approve'" not in script
    spoken = (CONSOLE / "app.js").read_text(encoding="utf-8").split("async function tell(")[1].split("async function send(")[0]
    assert "decide(" not in spoken and "session.pending.kind === 'question'" in spoken


def test_every_face_chaser_can_wear_has_its_layer() -> None:
    page = (CONSOLE / "overlay.js").read_text(encoding="utf-8")
    faces = set(re.findall(r": '([a-z-]+)'", page.split("const FACES = {")[1].split("}")[0]))
    there = {path.stem for path in (CONSOLE / "face").glob("*.webp")}
    assert faces and faces <= there and {"body", "head", "tracking"} <= there
    assert sum(path.stat().st_size for path in (CONSOLE / "face").glob("*.webp")) < 60_000


@pytest.mark.parametrize("name", ["look.js", "overlay.js", "panel.js", "working.js", "catchup.js", "voice.js", "point.js", "app.js"])
def test_the_page_never_turns_reported_words_into_markup(name: str) -> None:
    script = (CONSOLE / name).read_text(encoding="utf-8")
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", script)


def test_the_page_says_chaser_and_draws_no_pills() -> None:
    for name in ("look.js", "overlay.js", "panel.js", "working.js", "catchup.js", "voice.js", "point.js"):
        script = (CONSOLE / name).read_text(encoding="utf-8")
        shown = re.findall(r"'([^'\n]*)'|`([^`\n]*)`", "\n".join(line for line in script.splitlines() if not line.strip().startswith("//")))
        assert not any("Chaser Agent" in a or "Chaser Agent" in b for a, b in shown), name
    for name in ("look.css", "overlay.css", "app.css", "panel.css", "working.css", "catchup.css"):
        style = (CONSOLE / name).read_text(encoding="utf-8")
        assert all(float(size) <= 12 for size in re.findall(r"border-radius:\s*(\d+(?:\.\d+)?)px", style)) and "999" not in style, name


def test_every_small_shape_shows_what_chaser_is_doing() -> None:
    """Small, there are no words: the picture has to say it's listening, working something out, working, stuck or waiting for you."""
    source, page = NATIVE.read_text(encoding="utf-8"), (CONSOLE / "overlay.js").read_text(encoding="utf-8")
    assert "addEventListener('dragstart', (event) => event.preventDefault())" in page  # the browser would drag the picture off and swallow every later click
    style, voice = (CONSOLE / "overlay.css").read_text(encoding="utf-8"), (CONSOLE / "voice.js").read_text(encoding="utf-8")
    assert 'which == "mini" || which == "icon" || which == "side"' in source and "level === 'mini' || level === 'icon' || level === 'side'" in page
    named = set(re.findall(r"(\w+): '", page.split("const DOING = {")[1].split("};")[0]))
    assert named == {"opening", "listening", "reading", "shown", "speaking", "working", "needs", "failed", "silent", "unsure", "lost", "blocked", "noted", "done"}
    assert all(f'[data-doing="{name}"]' in style for name in named)
    # The ring is whole on every side at both shapes, follows the window's own corners, and every state moves in its own way.
    assert "--round: 8px;" in style and "int corners = full ? 1 : 2;" in source
    moves = {name: re.search(rf'\[data-doing="{name}"\][^{{]*\.signal(?: b)?::(?:before|after) \{{[^}}]*animation: (\w+)', style) for name in named}
    assert all(moves.values()) and all(f"@keyframes {move.group(1)} " in style for move in moves.values())
    assert len({move.group(1) for name, move in moves.items() if name in {"needs", "failed", "silent", "unsure", "lost", "blocked", "working", "noted", "done"}}) == 9  # told apart without colour
    assert "feed.waiting && (free ||" in page  # what needs you is never hidden behind "finished"
    faces = set(re.findall(r": '([a-z-]+)'", page.split("const FACES = {")[1].split("}")[0]))
    assert faces == {"awaiting-approval", "tracking", "dormant", "uncertain", "blocked", "complete", "approved"} and all((builder.PICTURE.parent / f"{name}.mp4").is_file() for name in faces)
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
    assert reach.index("view.CoreWebView2 == null) return") < reach.index("startNext |= mayStart; return") < reach.index("service.Connect(mayStart, true)")
    assert reach.index("connecting = false;") < reach.index("if (StartWaiting(ok)) return;")
    assert "StartWaiting(ok);" in source.split("void RereadKeys()")[1].split("void Later(")[0]


def test_carrying_chaser_never_covers_what_youre_aiming_at() -> None:
    source, point = NATIVE.read_text(encoding="utf-8"), (NATIVE.parent / "ChaserPoint.cs").read_text(encoding="utf-8")
    page, form = (CONSOLE / "overlay.js").read_text(encoding="utf-8"), (CONSOLE / "point.js").read_text(encoding="utf-8")
    carry = point.split("void Carry(")[1].split("void PutDown(")[0]
    assert "at.X + gap" in carry and "x = at.X - gap - w;" in carry and "Native.SWP_NOACTIVATE" in carry  # beside the pointer, on either side of it, and never taking the keyboard
    assert "Native.Animates()" in carry  # with Windows' animations off it doesn't trail behind
    # What can't be used says so before you let go, in words and with a broken line. It never opens the form.
    assert "'Chaser can\\'t use this'" in page and "bool usable" in point
    choose = point.split("void Choose(")[1].split("Point BesideIt(")[0]
    assert choose.index('Json.Texts(found.Data, "can").Count == 0') < choose.index("SetLevel(")
    assert "found != null) { pointing = false; Choose(found, StandsAt()); } else Settle();" in point  # chosen, it goes home afterwards
    # Leaving the form sends nothing, and only what the other program answered is said on the strip.
    leave = form.split("function leave() {")[1].split("function fit()")[0]
    assert "send(" not in leave and "hud.api" not in leave
    send = form.split("async function send(")[1].split("// What Chaser itself is told")[0]
    assert send.index("if (row.state === 'not_delivered')") < send.index("overlay.back()") < send.index("onStrip(row)")


def test_chaser_moves_a_moment_at_a_time() -> None:
    """A film and a turning light cost processor time for as long as they run, so small they stop by themselves."""
    page, style, look = ((CONSOLE / name).read_text(encoding="utf-8") for name in ("overlay.js", "overlay.css", "look.js"))
    liven = page.split("function liven(ms) {")[1].split("function act(name) {")[0]
    assert "window.chaserLook.stage.live(false);" in liven and "if (!resting) liven(BREATH);" in liven  # and not at all with nobody there
    still = page.split("function pause() {")[1].split("function act(name) {")[0]
    assert "if (resting || document.body.dataset.doing === 'idle') return;" in still  # at rest the light doesn't turn. Only its own small movements go on
    assert "body:not([data-live]) .signal b::before, body:not([data-live]) .scene::before { animation-play-state: paused !important; }" in style
    assert not re.search(r":is\([^)]*::", style)  # a pseudo-element in :is() makes the whole rule nothing, and the light never stopped
    walk = look.split("function walk() {")[1].split("\n  }")[0]
    assert "id !== 'toggle'" in walk and "WALKS.has(shown)" in walk and "film.pause()" in walk  # a film only where it's big enough to have feet
    # Small, it moves by its layers. It stops when nobody's there, when the window's hidden and when you've turned movement off.
    assert "if (calm() || !awake || document.hidden || !build()) return;" in look.split("function stir() {")[1][:200]
    assert "stage.awake(!resting)" in page and "stage.mood(" in page
    assert "if (window.chaserLook.stage.calm()) return;" in page.split("function act(name) {")[1][:200]  # movement off means off
    source = NATIVE.read_text(encoding="utf-8")
    assert "Native.IdleFor() > 120000" in source and '{ "type", "resting" }' in source


def test_the_talk_keys_never_look_ready_before_they_are() -> None:
    keys, voice, style = (NATIVE.parent / "ChaserKeys.cs").read_text(encoding="utf-8"), (CONSOLE / "voice.js").read_text(encoding="utf-8"), (CONSOLE / "overlay.css").read_text(encoding="utf-8")
    assert '"near"' in keys and '"far"' in keys
    near = voice.split("if (what === 'near')")[1].split("if (what === 'cancel')")[0]
    assert "listen()" not in near  # both down lights the keys. It opens nothing
    full = re.findall(r"^(.*)\.held-keys \.key \{[^}]*--fill: 100%", style, re.M)
    assert full and all('[data-doing="listening"]' in where for where in full)


def test_an_older_service_is_not_asked_for_notices_again_and_again() -> None:
    rest, page = (NATIVE.parent / "ChaserRest.cs").read_text(encoding="utf-8"), (CONSOLE / "overlay.js").read_text(encoding="utf-8")
    asked = rest.split("void PollNotices()")[1].split("static readonly string[] Answers")[0]
    assert "HttpStatusCode.NotFound" in asked and "AddMinutes(30)" in asked
    assert set(re.findall(r'"(\w+)"', rest.split("string[] Answers = {")[1].split("}")[0])) == set(re.findall(r"(\w+): '", page.split("const ANSWERS = {")[1].split("}")[0])) == {"done", "later", "watch", "stop"}
    assert "service.Call(\"POST\"" not in rest  # only your own press on the page answers one


def test_news_still_comes_when_small_chaser_has_just_been_pressed() -> None:
    news = NATIVE.read_text(encoding="utf-8").split("void News(")[1].split("void Tell(")[0]
    assert 'ContainsFocus && !IsSmall(level) && level != "strip"' in news  # a press gives it the keyboard, and what came next was never said


def test_a_reply_too_long_for_the_short_strip_gets_the_taller_one() -> None:
    rest = (NATIVE.parent / "ChaserRest.cs").read_text(encoding="utf-8")
    assert "showing[0].Words.Length + showing[0].Line.Length <=" in rest.split("bool Slim")[1].split("\n")[0]
    said = rest.split("void ShowWords()")[1].split("void StripUp(")[0]
    assert "sentSlim != Slim" in said and "Arrange();" in said  # whoever changes the words, the size follows


def test_a_window_dropped_on_can_still_be_saved_from_the_small_form() -> None:
    page, form, style = ((CONSOLE / name).read_text(encoding="utf-8") for name in ("overlay.js", "point.js", "overlay.css"))
    assert "save.hidden = !(synergy && synergy.can_save);" in page  # only when there's somewhere to save it
    assert "parts.push(overlay.saveButton(chosen))" in form
    hidden = [rule for rule in re.findall(r"^([^{}\n]*context-save[^{}\n]*)\{([^}]*)\}", style, re.M) if "display: none" in rule[1]]
    assert not hidden, hidden


def test_a_long_reminder_is_shown_whole_with_its_answers_under_it() -> None:
    page, style = ((CONSOLE / name).read_text(encoding="utf-8") for name in ("overlay.js", "overlay.css"))
    fit = page.split("function fitNews() {")[1].split("new ResizeObserver(fitNews)")[0]
    assert "line.scrollWidth > line.clientWidth" in fit and "post({ type: 'fit', height })" in fit
    whole = re.search(r"body\[data-tall\] \.strip-line \{([^}]*)\}", style)
    assert whole and "white-space: normal" in whole[1] and "-webkit-line-clamp: 4" in whole[1]
    assert "strip.title = news.line;" in page  # and when it's longer still, all of it is on the pointer and one press away
    rest = (NATIVE.parent / "ChaserRest.cs").read_text(encoding="utf-8")
    assert "stripHeight = 60;" in rest.split("void DropStrip()")[1].split("void StripTick()")[0]  # the next one starts small again


def test_you_see_what_your_words_will_do_before_you_send_them() -> None:
    """Most sessions can only be left a card. Only one that said it hears you directly, or said nothing, is "told"."""
    page, form = ((CONSOLE / name).read_text(encoding="utf-8") for name in ("overlay.js", "point.js"))
    way = form.split("function way(target) {")[1].split("const upper")[0]
    assert "`leave ${who(target)} a card`" in way and "'add to this card'" in way and "'start a job on this'" in way and way.index("'board'") < way.index("'new'") < way.index("`tell ${")
    assert "`Let go to ${window.chaserPoint.way(target)}`" in page and "`Let go to tell" not in page
    assert "upper(way(chosen))" in form and "`Tell ${who(chosen)}`" not in form
    assert "how === 'instruct' ? chosen.note || ''" in form and "el('p', 'chip-note', note)" in form  # as words, never as a page


def test_not_sure_it_went_is_neither_done_nor_failed_and_offers_no_resend() -> None:
    page, form, style, app = ((CONSOLE / name).read_text(encoding="utf-8") for name in ("overlay.js", "point.js", "overlay.css", "app.js"))
    assert "unknown: ['Not sure it went', 'unsure']" in form and 'id="i-unsure"' in (CONSOLE / "index.html").read_text(encoding="utf-8")
    assert "unknown: 'unsure' }" in page.split("const NEWS_DOING = ")[1].split(";")[0] and "unknown: 'unsure'" in page.split("const NEWS_ICON = ")[1].split(";")[0]
    assert "news.state === 'unknown' ? 'look'" in page  # it neither cheers nor shakes its head
    signal = re.search(r'body\[data-doing="unsure"\] \.signal \{([^}]*)\}', style)
    assert signal and "var(--stop)" not in signal[1] and "var(--accent)" not in signal[1]
    # Nothing is left in the box with Send beside it. The same words to the same place go under the same number, so they can't act twice.
    send = form.split("async function send(")[1].split("// What Chaser itself is told")[0]
    assert "if (row.state === 'unknown') return false" not in send and "if (unsure && unsure.same === same) attempt = unsure;" in send
    settle = form.split("function settle(row) {")[1].split("// Pass your words on")[0]
    assert "row.state !== 'not_delivered'" in settle and "hud.api" not in settle and "send(" not in settle  # your words come back only when they never got there
    assert "doubt ? 'unsure'" in app and "doubt ? 'Not sure it went'" in app
    rest = (NATIVE.parent / "ChaserRest.cs").read_text(encoding="utf-8")
    assert 'word.State == "unknown") unsure++' in rest and 'unsure + " not sure"' in rest  # never counted as finished


def test_a_new_size_never_shows_the_old_shape_inside_it() -> None:
    """The window changes size at once and the page a moment later. On a busy computer the small Chaser stood inside the bigger window."""
    source, rest, page = NATIVE.read_text(encoding="utf-8"), (NATIVE.parent / "ChaserRest.cs").read_text(encoding="utf-8"), (CONSOLE / "overlay.js").read_text(encoding="utf-8")
    arrange = source.split("void Arrange()")[1].split("void SetLevel(")[0]
    assert arrange.index("Cover(w, h);") < arrange.index("x, y, w, h, Native.SWP_NOACTIVATE") < arrange.index('{ "type", "change" }')
    assert "cover.Refresh();" in source.split("void Cover(")[1].split("void Uncover(")[0]  # painted before the size changes, not when there's time
    assert source.index("Controls.Add(cover);") < source.index("Controls.Add(view);")  # over the page
    assert 'if (Json.Number(message, "change", 0) == change) Uncover();' in source and "uncover.Tick +=" in source  # and a page that never answers isn't left covered
    show = rest.split("void Show(bool activate)")[1]
    assert show.index("Cover(") < show.index("Visible = true;")  # hidden, it still holds what it last showed
    drawn = page.split("function changed(message) {")[1].split("function poke()")[0]
    assert "message.level !== level" in drawn and "window.innerWidth - message.wide" in drawn and drawn.index("requestAnimationFrame(drawn)") < drawn.index("type: 'laid'")


def test_one_press_puts_it_away_at_every_size() -> None:
    style, page = (CONSOLE / "overlay.css").read_text(encoding="utf-8"), (CONSOLE / "overlay.js").read_text(encoding="utf-8")
    small = 'body:is([data-level="mini"], [data-level="icon"], [data-level="side"])'
    assert f"{small} .top > .tools {{ position: absolute;" in style and f"{small} .tools > :not(.hide) {{ display: none; }}" in style
    assert "'Put Chaser away. Its icon by the clock brings it back', () => post({ type: 'hide' })" in page
    assert "pick('min', 'Put away', () => post({ type: 'hide' }))" in page
    assert f"{small} .top:hover > .tools, {small} .top > .tools:focus-within {{ opacity: 1; }}" in style and "@media (hover: none)" in style  # out of the way until you point at it, and always there on a touch screen
    assert "Find it by the clock, or press" in NATIVE.read_text(encoding="utf-8")  # it says how to get it back


def test_what_comes_up_is_your_choice_and_an_approval_is_never_lost() -> None:
    source, rest, app = NATIVE.read_text(encoding="utf-8"), (NATIVE.parent / "ChaserRest.cs").read_text(encoding="utf-8"), (CONSOLE / "app.js").read_text(encoding="utf-8")
    kept = ("pop_needs", "pop_ends", "pop_reminders", "exclude")
    assert all(source.count(f'"{name}"') == 2 for name in kept)  # read back, and saved
    assert all(f'Json.Flag(value, "{name}", true)' in source for name in kept)  # on, and out of pictures, until you say otherwise
    say = rest.split("void Say(List<Word> words)")[1].split("void Handy()")[0]
    assert say.index("words.FindAll(Wanted)") < say.index("if (Busy()") and "waitingWords.RemoveAll(delegate(Word word) { return !Wanted(word); });" in rest
    heard = source.split("void Heard(")[1].split("static string Who(")[0]
    assert "badge = count > 0" in heard and 'Paint(count > 0 ? "human"' in heard and "place.Needs" not in heard  # the count by the clock doesn't depend on it
    rows = app.split("function popUps(now, item) {")[1].split("function chordFrom(")[0]
    assert re.findall(r"row\('(\w+)', '([^']+)'", rows) == [("needs", "When something needs you"), ("ends", "When work finishes or fails"), ("reminders", "Reminders"), ("capture", "Show Chaser in screenshots")]
    assert "Screen shares and recordings show it too" in rows and "still shows what" in rows


def test_one_outline_goes_round_all_of_a_small_chaser() -> None:
    style = (CONSOLE / "overlay.css").read_text(encoding="utf-8")
    small = 'body:is([data-level="mini"], [data-level="icon"], [data-level="side"])'
    assert "--round: 8px 8px 0 0; }" not in style.split("/* --- Small:")[1].split("/* --- The strip:")[0]  # it used to close over the microphone
    assert f"{small} .top .signal {{ --echo: 0; bottom: calc(-1 * var(--under, 0px));" in style
    assert f"{small} .top .signal::after {{ border: 0;" in style  # the echo is light from the edge, never a second line inside it
    assert ':has(.talk-key:not([hidden])) { --under: 36px; }' in style and ".top:has(#talk-done:not([hidden])) { --under: 72px; }" in style
