"""Talking to Chaser, and Chaser talking back. Both stay on this computer.

Hearing uses the best engine that's ready, in this order:

1. whisper.cpp, when the person names one or has Opus Vela Voice installed, which brings its own;
2. faster-whisper, when its optional packages and a checked model folder are set up;
3. Windows' own dictation, which needs nothing extra and gets more words wrong.

What was heard is the person's own request, shown before it's sent. It can start work or answer a question. It can
never approve anything: a yes is always pressed, on the exact action shown.

Speaking uses the voices Windows already has, read out by the page itself. A person can give Chaser a voice of their
own instead: any program that turns a text file into a WAV file.
"""

from __future__ import annotations

import io
import os
import re
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any

RATE = 16_000
SHORTEST, LONGEST = 0.3, 120.0
MAX_SPOKEN = 1200
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SOON = getattr(subprocess, "ABOVE_NORMAL_PRIORITY_CLASS", 0)  # short, and someone is waiting for it, so it goes ahead of background work
WHEN = {"asked": "When I talk to it", "always": "Always", "never": "Never"}
# whisper.cpp's maths library sets memory aside for every thread it might use. On a computer with many, that alone goes over the
# ceiling Chaser's service runs under, and it stops before it has listened. One is enough, and no slower: -t sets the real work.
SMALL = {"OPENBLAS_NUM_THREADS": "1"}
ENGINES = {"whisper-cpp": "whisper.cpp", "faster-whisper": "faster-whisper", "windows": "Windows dictation"}
_busy = threading.Lock()
_loaded: dict[str, Any] = {}

WINDOWS_DICTATION = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech
$engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine
$engine.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
$engine.SetInputToWaveFile($env:CHASER_HEARD)
$words = @()
while ($true) { $part = $engine.Recognize(); if ($part -eq $null) { break }; $words += $part.Text }
$words -join ' '
"""


class VoiceProblem(RuntimeError):
    """Said to the person as it stands."""


def _settings(settings: dict[str, Any]) -> dict[str, Any]:
    chosen = settings.get("voice")
    return chosen if isinstance(chosen, dict) else {}


def _whisper_cpp(settings: dict[str, Any]) -> tuple[Path, Path] | None:
    chosen = _settings(settings).get("whisper") or {}
    if chosen.get("program") and chosen.get("model"):
        pair = Path(chosen["program"]), Path(chosen["model"])
        return pair if all(path.is_file() for path in pair) else None
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    if local not in _loaded:  # looked for once: on a busy computer the search takes seconds
        _loaded[local] = None
        # Installed by a Store app (such as Codex), Windows keeps a program inside that app's own folder.
        for programs in (local / "Programs", *sorted(local.glob("Packages/*/LocalCache/Local/Programs"))):
            root = programs / "Opus Vela Voice" / "resources" / "app" / ".native" / "whisper"
            pair = root / "bin" / "Release" / "whisper-cli.exe", root / "models" / "ggml-base.en-q5_1.bin"
            if all(path.is_file() for path in pair):
                _loaded[local] = pair
                break
    return _loaded[local]


def engine(settings: dict[str, Any]) -> str | None:
    if _whisper_cpp(settings):
        return "whisper-cpp"
    if settings.get("voice_model_dir"):
        from chaser_agent.chaser_inputs import voice_ready

        if voice_ready(settings)[0]:
            return "faster-whisper"
    return "windows" if os.name == "nt" else None


def status(settings: dict[str, Any]) -> dict[str, Any]:
    chosen = _settings(settings)
    ears = engine(settings)
    own = bool(chosen.get("command"))
    return {"hears_with": ears, "hears_with_label": ENGINES.get(ears or "", "Nothing yet"), "basic": ears == "windows", "longest": LONGEST,
            "speaks": chosen.get("speak") if chosen.get("speak") in WHEN else "asked", "speaks_choices": WHEN, "own_voice": own,
            "own_voice_name": str(chosen.get("name") or "Your own voice") if own else "", "send_after": 2.0 if chosen.get("confirm") is not True else None}


def _check(sound: bytes) -> float:
    try:
        with wave.open(io.BytesIO(sound), "rb") as take:
            if take.getnchannels() != 1 or take.getsampwidth() != 2 or take.getframerate() != RATE:
                raise VoiceProblem("The recording isn't in the format Chaser listens to.")
            seconds = take.getnframes() / RATE
            loudest = max((abs(int.from_bytes(frame, "little", signed=True)) for frame in _samples(take)), default=0)
    except (wave.Error, EOFError) as exc:
        raise VoiceProblem("The recording was empty.") from exc
    if seconds < SHORTEST:
        raise VoiceProblem("That was too short to hear. Hold the keys while you talk.")
    if seconds > LONGEST + 1:
        raise VoiceProblem(f"Chaser listens for up to {int(LONGEST)} seconds at a time.")
    if loudest < 260:
        raise VoiceProblem("Chaser heard nothing. Check that the right microphone is on.")
    return seconds


def _samples(take: wave.Wave_read) -> Any:
    data = take.readframes(take.getnframes())
    step = 2 * max(1, len(data) // 2 // 40_000)  # enough to tell speech from silence without reading every sample
    return (data[at:at + 2] for at in range(0, len(data) - 1, step))


def _run(command: list[str], timeout: float, environment: dict[str, str] | None = None) -> str:
    try:
        done = subprocess.run(command, capture_output=True, timeout=timeout, creationflags=NO_WINDOW | SOON, stdin=subprocess.DEVNULL,
                              env={**os.environ, **(environment or {})}, cwd=str(Path(command[0]).parent) if Path(command[0]).is_absolute() else None)
    except subprocess.TimeoutExpired as exc:
        raise VoiceProblem("It took too long. This computer may be very busy.") from exc
    except OSError as exc:
        raise VoiceProblem("The speech program couldn't be started.") from exc
    if done.returncode != 0:
        raise VoiceProblem("The speech program stopped with an error.")
    return done.stdout.decode("utf-8", errors="replace")


def tidy(text: str) -> str:
    """Whisper writes sounds as [BLANK_AUDIO] or (music). Those weren't said."""
    return " ".join(re.sub(r"\[[^\]]{0,40}\]|\((?:[a-z ]{0,30})\)|\*[^*]{0,40}\*", " ", text).split())


def hear(sound: bytes, settings: dict[str, Any]) -> dict[str, Any]:
    """One recording (16 kHz, mono, 16-bit WAV) to words. The recording is deleted as soon as it's been read."""
    seconds = _check(sound)
    ears = engine(settings)
    if ears is None:
        raise VoiceProblem("Chaser has nothing to listen with yet. See Settings, Voice.")
    if not _busy.acquire(timeout=1):
        raise VoiceProblem("Chaser is still working out what you said before.")
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="chaser-heard-") as folder:
            take = Path(folder) / "heard.wav"
            take.write_bytes(sound)
            if ears == "whisper-cpp":
                program, model = _whisper_cpp(settings) or (Path(), Path())
                text = _run([str(program), "-m", str(model), "-f", str(take), "-nt", "-np", "-t", str(max(1, min(4, (os.cpu_count() or 4) // 2)))], 120, SMALL)  # more threads are slower when the computer is busy
            elif ears == "windows":
                text = _run([str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"), "-NoProfile", "-NonInteractive",
                             "-Command", WINDOWS_DICTATION], 120, {"CHASER_HEARD": str(take)})
            else:
                text = _faster_whisper(sound, settings["voice_model_dir"])
    finally:
        _busy.release()
    text = tidy(text)
    if not text:
        raise VoiceProblem("Chaser couldn't make out any words. Try again, a little closer to the microphone.")
    return {"text": text[:4000], "engine": ears, "engine_label": ENGINES[ears], "seconds": round(seconds, 1), "took": round(time.monotonic() - started, 2)}


def _faster_whisper(sound: bytes, folder: str) -> str:
    import numpy as np

    from chaser_agent.local_stt import OfflineTranscriber

    model = _loaded.get(folder)
    if model is None:
        model = _loaded[folder] = OfflineTranscriber(Path(folder)).model
    with wave.open(io.BytesIO(sound), "rb") as take:
        audio = np.frombuffer(take.readframes(take.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    parts, _ = model.transcribe(audio, language="en", beam_size=1, condition_on_previous_text=False)
    return " ".join(part.text.strip() for part in parts)


def spoken(text: str) -> str:
    """What's worth saying aloud: plain sentences, without links, code or marks, and short."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "a link", text)
    text = " ".join(re.sub(r"[*_`#>|]+", " ", text).split())
    if len(text) <= MAX_SPOKEN:
        return text
    cut = text[:MAX_SPOKEN]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return cut[: end + 1] if end > 200 else cut


def say(text: str, settings: dict[str, Any]) -> bytes:
    """The text in the person's chosen voice, as a WAV file, from the program they named."""
    command = _settings(settings).get("command")
    if not (isinstance(command, list) and command and all(isinstance(part, str) for part in command)):
        raise VoiceProblem("No voice of your own is set up.")
    text = spoken(text)
    if not text:
        raise VoiceProblem("There's nothing to say.")
    with tempfile.TemporaryDirectory(prefix="chaser-says-") as folder:
        words, out = Path(folder) / "words.txt", Path(folder) / "said.wav"
        words.write_text(text, encoding="utf-8")
        _run([part.replace("{text}", str(words)).replace("{out}", str(out)) for part in command], 120)
        if not out.is_file() or out.read_bytes()[:4] != b"RIFF":
            raise VoiceProblem("The voice program made no sound file.")
        return out.read_bytes()
