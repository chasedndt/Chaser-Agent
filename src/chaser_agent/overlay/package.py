"""A private copy of Chaser in one folder: Chaser.exe, its own Python, and the app. Nothing to install.

    chaser overlay package FOLDER

Double-clicking Chaser.exe starts Chaser with settings and work of its own, apart from any other
Chaser on the computer. The folder can be moved; the work stays in the person's own Windows account.
Built from what's on this computer. It isn't signed here: whoever ships a copy signs it first.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

from chaser_agent import __version__
from chaser_agent.overlay import build as builder

PROGRAM = "Chaser.exe"
HOME = r"%LOCALAPPDATA%\ChaserPersonal"
PORT = 8775  # not the ordinary 8765, so both can run
ROOT = Path(__file__).resolve().parents[3]
# Python's own folders a running Chaser never opens.
PYTHON_SKIP = {"Doc", "Tools", "include", "libs", "tcl", "Scripts", "share"}
LIBRARY_SKIP = {"site-packages", "test", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "pydoc_data", "__pycache__"}
NEVER = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pdb", ".env", ".env.*", "*.key", "*.pem", "*.dpapi", "control-token", "settings.json", "node_modules")
COMMAND = """@echo off
rem Chaser from a terminal, with this copy's own settings: chaser chat, chaser status, chaser help
setlocal
set "CHASER_OVERLAY_EXE=%~dp0Chaser.exe"
set "PYTHONPATH=%~dp0app\\src"
set "PYTHONHOME="
"%~dp0python\\python.exe" -X utf8 -m chaser_agent.chaser_cli %*
"""
READ_ME = """Chaser {version}

Open Chaser. It appears at the top right of your screen and stays there in every app.

  Ctrl+Alt+Shift+C       open Chaser from any app, and again to put it away
  Ctrl+Windows           hold and talk to Chaser (tap twice to keep listening, Esc cancels). Settings changes the keys
  Ctrl+Alt+Pause         stop everything Chaser is doing (Ctrl+Alt+Shift+S on a laptop)
  Esc                    one size smaller, down to a head in a box. Drag that to the edge and it becomes a tab there

The first time, choose how Chaser thinks: your own key from OpenAI, Google, OpenRouter
and others, a model on this computer, a Claude Code sign-in, or ChaseOS Cloud.
Chaser has no key of its own, and nothing is sent anywhere until you choose.

Your settings, work and receipts are in {home}. Removing Chaser leaves them there.
It opens only when you open it. To have it open when you sign in to Windows, use its icon by the clock.
Chaser is left out of screenshots and screen shares. Change that from its icon by the clock.
Needs Windows 10 or 11, 64-bit, with Microsoft Edge WebView2, which Windows 11 includes.

Using more than one AI? ChaseOS brings them together on your own computer: https://chaseos.ai

Open source under the MIT licence: see LICENSE. Other people's work inside: see THIRD_PARTY_NOTICES.md,
python\\LICENSE.txt, and WEBVIEW2-LICENSE.txt.
"""


def python_home() -> Path:
    """An ordinary Python to copy. A virtual environment or the Microsoft Store's can't be moved, so its base is used or refused."""
    base = Path(sys.base_prefix)
    if not (base / "python.exe").is_file() or not (base / "Lib" / "os.py").is_file() or "WindowsApps" in base.parts:
        raise builder.CannotBuild(f"A plain Python install is needed to make a private copy, and {base} isn't one. Run this with Python from python.org.")
    return base


def _python(source: Path, target: Path) -> None:
    def skip(folder: str, names: list[str]) -> set[str]:
        left = set(NEVER(folder, names))
        if Path(folder) == source:
            left |= PYTHON_SKIP & set(names)
        elif Path(folder) == source / "Lib":
            left |= LIBRARY_SKIP & set(names)
        elif Path(folder) == source / "DLLs":
            left |= {name for name in names if name.startswith(("_test", "_tkinter", "tcl", "tk"))}
        return left

    shutil.copytree(source, target, ignore=skip)


def package(target: Path, *, webview2: Path | None = None, python: Path | None = None, home: str = HOME, port: int = PORT) -> dict[str, object]:
    """Make the folder. Refuses one that already holds something, so it never mixes with or replaces a person's files."""
    if target.exists() and any(target.iterdir()):
        raise builder.CannotBuild(f"{target} already has something in it. Name an empty or new folder.")
    source = python or python_home()
    target.mkdir(parents=True, exist_ok=True)
    built = builder.build(target, webview2=webview2)
    built.rename(target / PROGRAM)
    _python(source, target / "python")
    shutil.copytree(ROOT / "src" / "chaser_agent", target / "app" / "src" / "chaser_agent", ignore=NEVER)
    motion = Path("brand") / "chaser-agent" / "releases" / "motion-v1.1.0"
    if (ROOT / motion).is_dir():
        shutil.copytree(ROOT / motion, target / "app" / motion, ignore=shutil.ignore_patterns("audio", "all-ten-*"))
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        if (ROOT / name).is_file():
            shutil.copy2(ROOT / name, target / name)
    (target / "portable.json").write_text(json.dumps({"home": home, "port": port}, indent=1) + "\n", encoding="utf-8", newline="\n")
    (target / "chaser.cmd").write_text(COMMAND, encoding="ascii", newline="\r\n")
    (target / "READ ME.txt").write_text(READ_ME.format(version=__version__, home=home), encoding="utf-8", newline="\r\n")
    files = [path for path in target.rglob("*") if path.is_file()]
    return {"program": str(target / PROGRAM), "files": len(files), "bytes": sum(path.stat().st_size for path in files),
            "sha256": hashlib.sha256((target / PROGRAM).read_bytes()).hexdigest(), "signed": False, "python": source.name, "windows": os.name == "nt"}
