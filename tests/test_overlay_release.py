"""The files people download: what may go in them, and that installing, updating and removing only touch Chaser's own files."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

from chaser_agent.overlay import build as builder
from chaser_agent.overlay import release as releaser

pytestmark = pytest.mark.skipif(os.name != "nt", reason="the installer is a Windows program")


def test_only_the_foundations_own_python_goes_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "python.exe").write_bytes(b"MZ")
    for status, subject, allowed in (("Valid", "CN=Python Software Foundation, C=US", True), ("Valid", "CN=Somebody Else", False), ("NotSigned", "", False), ("HashMismatch", "CN=Python Software Foundation", False)):
        monkeypatch.setattr(releaser, "signer", lambda _program, answer=(status, subject): answer)
        if allowed:
            releaser.official(tmp_path)
        else:
            with pytest.raises(builder.CannotBuild, match="Python Software Foundation"):
                releaser.official(tmp_path)


def test_this_computers_own_details_stop_a_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "Users" / "Someone"
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("COMPUTERNAME", "THEIR-LAPTOP")
    box = tmp_path / "box"
    box.mkdir()
    (box / "clean.py").write_text("print('hello')", encoding="utf-8")
    assert releaser.leaks(box) == []
    (box / "a.pyc").write_bytes(str(home / "x.py").encode())
    (box / "b.dll").write_bytes(str(home).encode("utf-16-le"))
    (box / "c.json").write_text(json.dumps({"made": str(home)}), encoding="utf-8")
    (box / "d.txt").write_text("made on their-laptop", encoding="utf-8")
    assert releaser.leaks(box) == ["a.pyc", "b.dll", "c.json", "d.txt"]


def test_pythons_prepared_files_do_not_name_the_folder_they_were_made_in(tmp_path: Path) -> None:
    """A small stand-in for the folder, run with this Python. Starting Python must not save files of its own there first."""
    source = Path(sys.base_prefix)
    folder = tmp_path / "SecretPlace" / "Chaser"
    shutil.copytree(source, folder / "python", ignore=lambda at, names: [name for name in names if name in {"__pycache__", "site-packages", "test", "tcl", "Doc", "Tools", "Scripts", "include", "libs", "share", "idlelib", "tkinter", "ensurepip", "lib2to3", "pydoc_data", "turtledemo"} or (Path(at) == source / "Lib" and name in {"unittest", "xml", "distutils", "msilib"})])
    (folder / "app" / "src").mkdir(parents=True)
    (folder / "app" / "src" / "one.py").write_text("print(1)\n", encoding="utf-8")
    releaser._ready(folder)
    made = list(folder.rglob("*.pyc"))
    assert len(made) > 200 and not [path for path in made if b"SecretPlace" in path.read_bytes()]
    assert not subprocess.run([str(folder / "python" / "python.exe"), "-I", "-c", "import json, asyncio"], timeout=240).returncode


def test_a_signing_command_that_leaves_no_signature_is_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(releaser, "signer", lambda _program: ("NotSigned", ""))
    program = tmp_path / "x.exe"
    program.write_bytes(b"MZ")
    assert releaser._sign(None, program) is False
    with pytest.raises(builder.CannotBuild, match="wasn't signed"):
        releaser._sign("cmd /c rem", program)


@pytest.fixture(scope="module")
def setup(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Two installers, each carrying a few small files in place of Chaser, and the uninstaller."""
    work = tmp_path_factory.mktemp("setup")
    icon = Path(os.environ["SystemRoot"]) / "System32" / "OneDrive.ico"
    if not icon.is_file():
        icon = work / "plain.ico"
        icon.write_bytes(b"\0\0\1\0\1\0\1\1\0\0\1\0\x20\0\x30\0\0\0\x16\0\0\0" + b"\x28\0\0\0\1\0\0\0\2\0\0\0\1\0\x20\0" + b"\0" * 32)
    remover = releaser.compile_setup(work / releaser.REMOVER, icon)
    made = {"remover": remover}
    for name, files in (("one", {"Chaser.exe": "first", "app/only-in-one.txt": "x"}), ("two", {"Chaser.exe": "second", "app/new/deep.txt": "y"}), ("bad", {"../escaped.txt": "z"})):
        box = work / f"{name}.zip"
        with zipfile.ZipFile(box, "w") as out:
            for file, words in files.items():
                out.writestr(f"Chaser/{file}", words)
            out.writestr("Chaser/portable.json", json.dumps({"home": str(work / "their-work"), "port": 8775}))
            out.write(remover, f"Chaser/{releaser.REMOVER}")
        made[name] = releaser.compile_setup(work / f"Setup-{name}.exe", icon, payload=box)
    return made


def run(program: Path, *words: str, temp: Path) -> int:
    return subprocess.run([str(program), "/quiet", "/files-only", *words], timeout=240, env={**os.environ, "TEMP": str(temp), "TMP": str(temp)}).returncode


def files(folder: Path) -> set[str]:
    return {path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()}


def test_installing_updating_and_removing_touch_only_chasers_own_files(setup: dict[str, Path], tmp_path: Path) -> None:
    folder = tmp_path / "Programs" / "Chaser"
    assert run(setup["one"], "/no-open", "/folder", str(folder), temp=tmp_path) == 0
    assert files(folder) == {"Chaser.exe", "app/only-in-one.txt", "portable.json", releaser.REMOVER, "installed.txt"}
    # Two folders beside it with the names an installer might want for itself, and a file of your own inside.
    for name in ("Chaser.new", "Chaser.old"):
        (folder.parent / name).mkdir()
        (folder.parent / name / "thesis.txt").write_text("years", encoding="utf-8")
    beside = {"Chaser.new/thesis.txt", "Chaser.old/thesis.txt"}
    (folder / "app" / "my notes.txt").write_text("mine", encoding="utf-8")
    assert run(setup["two"], "/no-open", "/folder", str(folder), temp=tmp_path) == 0
    assert files(folder) == {"Chaser.exe", "app/new/deep.txt", "app/my notes.txt", "portable.json", releaser.REMOVER, "installed.txt"}
    assert (folder / "Chaser.exe").read_text() == "second" and {path.name for path in folder.parent.iterdir()} == {"Chaser", "Chaser.new", "Chaser.old"}
    assert run(folder / releaser.REMOVER, temp=tmp_path) == 0
    until = time.monotonic() + 120
    while time.monotonic() < until and files(folder.parent) != beside | {"Chaser/app/my notes.txt"}:
        time.sleep(0.3)
    assert files(folder.parent) == beside | {"Chaser/app/my notes.txt"}  # yours is never deleted, or moved


def test_a_folder_that_is_someone_elses_is_left_alone(setup: dict[str, Path], tmp_path: Path) -> None:
    folder = tmp_path / "Theirs"
    folder.mkdir()
    (folder / "thesis.docx").write_text("years", encoding="utf-8")
    assert run(setup["one"], "/no-open", "/folder", str(folder), temp=tmp_path) == 1
    assert files(tmp_path) == {"Theirs/thesis.docx"}


def test_a_damaged_download_cannot_write_outside_its_folder(setup: dict[str, Path], tmp_path: Path) -> None:
    folder = tmp_path / "in" / "Chaser"
    assert run(setup["bad"], "/no-open", "/folder", str(folder), temp=tmp_path) == 1
    assert not folder.exists() and not list(tmp_path.rglob("escaped.txt"))
