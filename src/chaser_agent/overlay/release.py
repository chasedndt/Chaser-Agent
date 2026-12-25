"""The files people download: one installer, the same thing as a folder, and the sums to check them by.

    chaser overlay release FOLDER --python PYTHON_FOLDER [--sign COMMAND]

Made on one computer from what's on it, with nothing fetched. The Python inside has to be the Python Software
Foundation's own, checked by its signature, because other builds aren't ours to pass on. --sign names a command that
is run with each of our own programs in turn; whoever ships a copy brings their own certificate. Other people's
programs keep their own signatures. Nothing is published from here.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from chaser_agent import __version__
from chaser_agent.overlay import build as builder
from chaser_agent.overlay import package as packager

SETUP_SOURCE = builder.NATIVE / "ChaserSetup.cs"
REMOVER = "Uninstall Chaser.exe"
SETUP_REFERENCES = (*builder.REFERENCES[:-1], "System.IO.Compression.dll", "System.IO.Compression.FileSystem.dll", "Microsoft.VisualBasic.dll")
STORED = {".mp4", ".png", ".woff2", ".ttf"}  # already as small as they go
OURS = "Chaser"
COMPILE_WAIT = 3600
WORKERS = 4
SIGN_WAIT = 300
SIGNER = "Get-AuthenticodeSignature -LiteralPath $env:CHASER_CHECK | ForEach-Object { \"$($_.Status)|$($_.SignerCertificate.Subject)\" }"


def signer(program: Path) -> tuple[str, str]:
    """(status, subject) of a program's signature, as Windows reads it."""
    done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SIGNER], capture_output=True, text=True, timeout=SIGN_WAIT,
                          env={**os.environ, "CHASER_CHECK": str(program)}, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    status, _, subject = done.stdout.strip().partition("|")
    return status, subject


def official(python: Path) -> None:
    program = python / "python.exe"
    if not program.is_file():
        raise builder.CannotBuild(f"There's no python.exe in {python}.")
    status, subject = signer(program)
    if status != "Valid" or "Python Software Foundation" not in subject:
        raise builder.CannotBuild(f"The Python in {python} isn't the Python Software Foundation's own build, so it can't go in a download. Name one from python.org with --python.")


def _sign(command: str | None, program: Path) -> bool:
    if not command:
        return False
    done = subprocess.run(f'{command} "{program}"', capture_output=True, text=True, timeout=SIGN_WAIT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    status, _ = signer(program)
    if done.returncode or status != "Valid":
        raise builder.CannotBuild(f"{program.name} wasn't signed ({status or 'no signature'}):\n{(done.stderr or done.stdout).strip()[-1500:]}")
    return True


def compile_setup(target: Path, icon: Path, *, payload: Path | None = None) -> Path:
    """The installer, with Chaser inside it. Without a payload the same source is the uninstaller."""
    with tempfile.TemporaryDirectory(prefix="chaser-setup-") as made:
        work = Path(made)
        (work / "version.txt").write_text(__version__, encoding="utf-8")
        carried = [f"/resource:{work / 'version.txt'},version.txt"]
        if builder.PICTURE.is_file():
            carried.append(f"/resource:{builder.PICTURE},chaser.png")
        if payload:
            carried.append(f"/resource:{payload},chaser.zip")
        builder._run([str(builder.compiler()), "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/warn:4", f"/out:{work / 'setup.exe'}",
                      f"/win32manifest:{builder.NATIVE / 'app.manifest'}", f"/win32icon:{icon}", *(f"/reference:{name}" for name in SETUP_REFERENCES), *carried, str(SETUP_SOURCE)])
        shutil.copy2(work / "setup.exe", target)
    return target


def _ready(folder: Path) -> None:
    """Python's compiled form, made now so the first start on someone's computer is quick. It's marked as never needing a check against the source.

    -B and -f go together: starting Python saves the files it uses itself with this computer's folders in them, and they'd then be passed over.
    """
    done = subprocess.run([str(folder / "python" / "python.exe"), "-I", "-B", "-m", "compileall", "-q", "-f", "-j", str(WORKERS), "--invalidation-mode", "unchecked-hash", "-s", str(folder), "-p", OURS, str(folder / "python" / "Lib"), str(folder / "app" / "src")],
                          capture_output=True, text=True, timeout=COMPILE_WAIT, cwd=folder, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        raise builder.CannotBuild(f"Python couldn't prepare its files:\n{(done.stdout + done.stderr).strip()[-1500:]}")


def _bill(folder: Path) -> dict[str, object]:
    """What's inside, in SPDX form: ours, Python with the libraries it reports, Microsoft's WebView2 libraries and the typefaces."""
    ask = "import json,platform,sqlite3,ssl,zlib,pyexpat;print(json.dumps({'CPython':platform.python_version(),'OpenSSL':ssl.OPENSSL_VERSION.split()[1],'SQLite':sqlite3.sqlite_version,'zlib':zlib.ZLIB_RUNTIME_VERSION,'Expat':pyexpat.EXPAT_VERSION.replace('expat_','')}))"
    found = json.loads(subprocess.run([str(folder / "python" / "python.exe"), "-I", "-B", "-c", ask], capture_output=True, text=True, timeout=SIGN_WAIT, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout)
    licences = {"CPython": "PSF-2.0", "OpenSSL": "Apache-2.0", "SQLite": "blessing", "zlib": "Zlib", "Expat": "MIT"}
    rows = [("Chaser Agent", __version__, "MIT"), *((name, version, licences[name]) for name, version in found.items()),
            ("Microsoft.Web.WebView2", "", "LicenseRef-WebView2"), ("Geist and Geist Mono", "", "OFL-1.1"), ("Mona Sans", "", "OFL-1.1")]
    packages = [{"SPDXID": f"SPDXRef-{index}", "name": name, **({"versionInfo": version} if version else {}), "downloadLocation": "NOASSERTION", "licenseConcluded": licence, "licenseDeclared": licence, "copyrightText": "NOASSERTION"}
                for index, (name, version, licence) in enumerate(rows)]
    return {"spdxVersion": "SPDX-2.3", "dataLicense": "CC0-1.0", "SPDXID": "SPDXRef-DOCUMENT", "name": f"Chaser-{__version__}-windows-x64",
            "documentNamespace": f"https://github.com/chasedndt/Chaser-Agent/sbom/{__version__}/{datetime.now(UTC):%Y%m%d%H%M%S}",
            "creationInfo": {"created": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}", "creators": ["Organization: ChaseOS Ltd."]},
            "hasExtractedLicensingInfos": [{"licenseId": "LicenseRef-WebView2", "extractedText": "See WEBVIEW2-LICENSE.txt"}],
            "documentDescribes": ["SPDXRef-0"], "packages": packages,
            "relationships": [{"spdxElementId": "SPDXRef-0", "relationshipType": "CONTAINS", "relatedSpdxElement": f"SPDXRef-{index}"} for index in range(1, len(rows))]}


def private_words() -> list[bytes]:
    """What must never be in a download: this computer's own folders, account and name, in both ways a program can hold them."""
    words = {str(Path.home()), os.environ.get("COMPUTERNAME", "")}
    words |= {word.replace("\\", "/") for word in words} | {word.replace("\\", "\\\\") for word in words}
    return [form for word in words if len(word) > 4 for form in (word.encode("utf-8"), word.encode("utf-16-le"))]


def leaks(folder: Path) -> list[str]:
    words = [word.lower() for word in private_words()]
    found = []
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.suffix not in STORED:
            held = path.read_bytes().lower()
            if any(word in held for word in words):
                found.append(path.relative_to(folder).as_posix())
    return found


def _zip(folder: Path, target: Path) -> None:
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as box:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                box.write(path, f"{OURS}/{path.relative_to(folder).as_posix()}", compress_type=zipfile.ZIP_STORED if path.suffix in STORED else None)


def release(target: Path, *, python: Path, webview2: Path | None = None, sign: str | None = None) -> dict[str, object]:
    if target.exists() and any(target.iterdir()):
        raise builder.CannotBuild(f"{target} already has something in it. Name an empty or new folder.")
    official(python)
    folder = target / OURS
    print("Putting the folder together", file=sys.stderr, flush=True)
    made = packager.package(folder, webview2=webview2, python=python)
    print("Preparing Python's files", file=sys.stderr, flush=True)
    _ready(folder)
    (folder / "SBOM.spdx.json").write_text(json.dumps(_bill(folder), indent=1) + "\n", encoding="utf-8", newline="\n")
    print("Checking that nothing of this computer's is in it", file=sys.stderr, flush=True)
    found = leaks(folder)
    if found:
        raise builder.CannotBuild(f"This computer's own details are in {len(found)} file(s), so nothing was packed: {', '.join(found[:5])}")
    signed = _sign(sign, folder / packager.PROGRAM)
    name = f"Chaser-{__version__}-windows-x64"
    portable, setup = target / f"{name}.zip", target / f"Chaser-Setup-{__version__}.exe"
    print("Packing", file=sys.stderr, flush=True)
    _zip(folder, portable)
    with tempfile.TemporaryDirectory(prefix="chaser-release-") as scratch:
        work = Path(scratch)
        icon = builder.icon(work, folder / packager.PROGRAM)
        remover = compile_setup(work / REMOVER, icon)
        _sign(sign, remover)
        carried = work / "chaser.zip"
        shutil.copy2(portable, carried)
        with zipfile.ZipFile(carried, "a", zipfile.ZIP_DEFLATED) as box:
            box.write(remover, f"{OURS}/{REMOVER}")
        compile_setup(setup, icon, payload=carried)
    _sign(sign, setup)
    sums = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (setup, portable)}
    (target / "SHA256SUMS.txt").write_text("".join(f"{value}  {file}\n" for file, value in sums.items()), encoding="ascii", newline="\n")
    return {"version": __version__, "folder": str(folder), "files": made["files"], "signed": signed,
            "downloads": {path.name: {"bytes": path.stat().st_size, "sha256": sums[path.name]} for path in (setup, portable)}}
