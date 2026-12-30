"""Build the overlay program with what Windows already has: the .NET Framework C# compiler.

Nothing is downloaded. The two WebView2 libraries it needs are Microsoft's, and come with the
Microsoft.Web.WebView2 package or with pywebview. If neither is installed, --webview2 names a folder
that holds them. The copies next to the built program are the ones it runs with.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

NATIVE = Path(__file__).resolve().parent / "native"
SOURCES = ("ChaserKeys.cs", "ChaserRest.cs", "ChaserPoint.cs", "ChaserOverlay.cs")
EXE = "ChaserOverlay.exe"
MANAGED = ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll")
LOADER = "WebView2Loader.dll"
LICENCE = "WEBVIEW2-LICENSE.txt"
BUILD_WAIT = 900  # seconds; it takes a few on a quiet computer and minutes on a very busy one
WEBVIEW2_ENV = "CHASER_WEBVIEW2_DIR"
REFERENCES = ("System.dll", "System.Core.dll", "System.Drawing.dll", "System.Windows.Forms.dll", "System.Web.Extensions.dll")
PICTURE = Path(__file__).resolve().parents[3] / "brand" / "chaser-agent" / "releases" / "motion-v1.1.0" / "dormant.png"


class CannotBuild(RuntimeError):
    """Something the build needs isn't on this computer. The message says what."""


def compiler() -> Path:
    root = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Microsoft.NET"
    for folder in ("Framework64", "Framework"):
        found = root / folder / "v4.0.30319" / "csc.exe"
        if found.is_file():
            return found
    raise CannotBuild("Windows' own C# compiler wasn't found. The overlay needs .NET Framework 4.8, which Windows 10 and 11 include.")


def _libraries_in(folder: Path) -> dict[str, Path] | None:
    """The three WebView2 files in a folder, whichever way it's laid out: flat, pywebview's, or the NuGet package's."""
    found: dict[str, Path] = {}
    for name in MANAGED:
        for place in (folder, folder / "lib", folder / "lib" / "net462", folder / "lib" / "net45"):
            if (place / name).is_file():
                found[name] = place / name
                break
    for place in (folder, folder / "runtimes" / "win-x64" / "native", folder / "lib" / "runtimes" / "win-x64" / "native"):
        if (place / LOADER).is_file():
            found[LOADER] = place / LOADER
            break
    return found if len(found) == 3 else None


def libraries(folder: Path | None = None) -> dict[str, Path]:
    places = [folder] if folder else [Path(value) for value in [os.environ.get(WEBVIEW2_ENV)] if value]
    if not folder:
        spec = importlib.util.find_spec("webview")
        if spec and spec.origin:
            places.append(Path(spec.origin).parent)
        packages = Path.home() / ".nuget" / "packages" / "microsoft.web.webview2"
        if packages.is_dir():
            places += sorted(packages.iterdir(), reverse=True)
    for place in places:
        found = _libraries_in(place)
        if found:
            return found
    raise CannotBuild("Microsoft's WebView2 libraries weren't found. Install pywebview, or name a folder that holds them: chaser overlay build --webview2 FOLDER")


def _run(command: list[str]) -> None:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=BUILD_WAIT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise CannotBuild(f"Windows' compiler didn't finish in {BUILD_WAIT // 60} minutes. This computer is very busy. Try again when it's quieter.") from None
    if done.returncode != 0:
        raise CannotBuild(f"The overlay didn't compile:\n{(done.stdout or done.stderr).strip()[:4000]}")


def icon(work: Path, program: Path, picture: Path = PICTURE) -> Path:
    """Chaser's head, as a Windows icon in every size. The program draws it from the approved picture."""
    made = work / "chaser.ico"
    _run([str(program), "--make-icon", str(picture), str(made)])
    return made


def build(target: Path, *, webview2: Path | None = None, picture: Path = PICTURE) -> Path:
    """Compile the overlay into `target`, with the libraries it needs beside it. Returns the program."""
    if os.name != "nt":
        raise CannotBuild("The overlay is for Windows. Use `chaser open` here.")
    csc, needed = compiler(), libraries(webview2)
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="chaser-overlay-") as made:
        work = Path(made)
        for name, source in needed.items():
            shutil.copy2(source, work / name)
        command = [str(csc), "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/warn:4", f"/out:{work / EXE}",
                   f"/win32manifest:{NATIVE / 'app.manifest'}", *(f"/reference:{name}" for name in REFERENCES),
                   *(f"/reference:{work / name}" for name in MANAGED), f"/reference:{csc.parent / 'WPF' / 'System.Speech.dll'}",
                   *(str(NATIVE / name) for name in SOURCES)]
        _run(command)
        if picture.is_file():  # the first build draws the icon the second one carries
            _run([*command, f"/win32icon:{icon(work, work / EXE, picture)}"])
        for name in (*needed, EXE):
            shutil.copy2(work / name, target / name)
    shutil.copy2(NATIVE / LICENCE, target / LICENCE)  # Microsoft's terms ask for it beside the libraries
    return target / EXE
