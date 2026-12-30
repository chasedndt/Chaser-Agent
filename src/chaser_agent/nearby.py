"""What's already on this computer that saves you typing: other assistants' memories, and the projects you've been working on.

Nothing here looks until you ask. Looking for memories reads the files other assistants keep about you and says what's
there; taking them puts each one in front of you as a suggestion, and none is used until you keep it. Noticing projects
reads only each project's name and the dates you worked on it, from Git's own log, and never a file inside it.
"""

from __future__ import annotations

import configparser
import ctypes
import hashlib
import json
import os
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from chaser_agent import chaser_home

# --- Memories other assistants keep ---------------------------------------------------------------------

PLACES = (
    ("claude-code", "Claude Code", (".claude/CLAUDE.md", ".claude/projects/*/memory/*.md")),
    ("codex", "Codex", (".codex/AGENTS.md", ".codex/memories/*.md")),
    ("gemini", "Gemini", (".gemini/GEMINI.md",)),
    ("opencode", "OpenCode", (".config/opencode/AGENTS.md",)),
    ("hermes", "Hermes", (".hermes/memories/*.md",)),
)
INDEXES = {"memory.md", "readme.md"}  # a list of the others, not a memory
MAX_FILES, MAX_BYTES = 400, 200_000


def _files(patterns: tuple[str, ...], home: Path) -> list[Path]:
    found = []
    for pattern in patterns:
        try:
            found += [(path.stat().st_mtime, path) for path in home.glob(pattern) if path.name.lower() not in INDEXES and path.is_file() and path.stat().st_size <= MAX_BYTES]
        except OSError:
            continue
    return [path for _, path in sorted(found, reverse=True)[:MAX_FILES]]


def memories_in(text: str) -> list[str]:
    """One line a memory. A file that describes itself at its top is one memory; anything else gives its headings and list items."""
    head = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.S)
    if head:
        said = re.search(r"^description:\s*(.+)$", head.group(1), re.M)
        return [f"- {said.group(1).strip().strip(chr(34) + chr(39))}"] if said else []
    kept, fenced = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and (re.match(r"^#{1,6}\s+\S", line) or re.match(r"^\s*(?:[-*•]|\d{1,3}[.)])\s+\S", line)):
            kept.append(line.strip().replace("**", ""))
    return kept


def _count(lines: list[str]) -> int:
    return sum(not line.startswith("#") for line in lines)


def _lines(paths: list[Path]) -> list[str]:
    lines = []
    for path in paths:
        try:
            lines += memories_in(path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n"))
        except OSError:
            continue
    return lines


def memories(home: Path | None = None) -> list[dict[str, Any]]:
    """Which assistants keep memories here, and how many. What they say stays where it is until you take them."""
    rows = []
    for name, label, patterns in PLACES:
        paths = _files(patterns, home or Path.home())
        many = _count(_lines(paths))
        if many:
            rows.append({"id": name, "label": label, "memories": many, "files": len(paths)})
    return rows


def take(memory: Any, names: list[str], home: Path | None = None) -> dict[str, int]:
    """Put the chosen ones in front of the person, the newest first. Each waits for a yes."""
    known = {name: patterns for name, _, patterns in PLACES}
    if not names or not set(names) <= set(known):
        raise ValueError("Choose which assistants to bring them from.")
    total = {"suggested": 0, "left_out": 0, "known": 0}
    for name in dict.fromkeys(names):
        for key, count in memory.bring("\n".join(_lines(_files(known[name], home or Path.home())))).items():
            total[key] += count
    return total


# --- Your name, to offer in setup -------------------------------------------------------------------------

def your_name(home: Path | None = None) -> str:
    """The full name on this Windows account, or the one Git signs your work with. Offered, never filled in."""
    if os.name == "nt" and home is None:
        size = ctypes.c_ulong(256)
        words = ctypes.create_unicode_buffer(size.value)
        try:
            if ctypes.WinDLL("secur32").GetUserNameExW(3, words, ctypes.byref(size)) and " " in words.value.strip():
                return words.value.strip()[:60]
        except OSError:
            pass
    try:
        config = configparser.ConfigParser(strict=False, interpolation=None, allow_no_value=True)
        config.read_string("\n".join(line.strip() for line in ((home or Path.home()) / ".gitconfig").read_text(encoding="utf-8").splitlines()))
        return " ".join(config.get("user", "name", fallback="").strip('"').split("|")[0].split())[:60]
    except (OSError, UnicodeDecodeError, configparser.Error):
        return ""


# --- What you've been working on ----------------------------------------------------------------------------

USUAL = ("Documents", "Desktop", "source/repos", "Projects", "dev", "code", "GitHub", "repos")
SKIP = {"node_modules", "appdata", "site-packages", "venv", ".venv", "dist", "build", "__pycache__", "$recycle.bin", "target", "vendor"}
DEEPEST, MOST_FOLDERS, FOR_SECONDS = 7, 30_000, 45.0
DAY = 86_400
LOOK_BACK = 60 * DAY
FRESH_FOR = 60 * 60
WHEN = re.compile(r"> (\d{9,11}) [+-]\d{4}\t")
_looking = threading.Lock()


def _store() -> Path:
    return chaser_home.home() / "projects.json"


def on() -> bool:
    return bool((chaser_home.load().get("projects") or {}).get("on"))


def folders(home: Path | None = None) -> list[Path]:
    chosen = (chaser_home.load().get("projects") or {}).get("folders")
    if isinstance(chosen, list) and chosen:
        return [Path(one) for one in chosen if isinstance(one, str)]
    return [path for path in ((home or Path.home()) / name for name in USUAL) if path.is_dir()]


def _git(folder: Path) -> tuple[Path, Path] | None:
    """Where this checkout's log is, and the repository it belongs to. Two checkouts of one repository are one project."""
    mark = folder / ".git"
    try:
        if mark.is_dir():
            return mark, mark
        if mark.is_file():
            said = mark.read_text(encoding="utf-8", errors="replace").strip()
            own = Path(said.removeprefix("gitdir:").strip())
            own = own if own.is_absolute() else (folder / own).resolve()
            return own, own.parent.parent if own.parent.name == "worktrees" else own
    except OSError:
        pass
    return None


def _named(repository: Path) -> str:
    """What the project is called: its name where it's kept online, else its folder."""
    try:
        found = re.search(r"^\s*url\s*=\s*\S*[/:]([\w.-]+?)(?:\.git)?/?\s*$", (repository / "config").read_text(encoding="utf-8", errors="replace"), re.M)
        if found:
            return found.group(1)[:80]
    except OSError:
        pass
    return repository.parent.name[:80]


def _worked(log: Path, now: float) -> set[float]:
    try:
        with log.open("rb") as stream:
            stream.seek(max(0, log.stat().st_size - 120_000))
            times = {float(at) for at in WHEN.findall(stream.read().decode("utf-8", errors="replace"))}
    except OSError:
        return set()
    return {at for at in times if now - LOOK_BACK <= at <= now + 120}


def scan(roots: list[Path], now: float | None = None, seconds: float = FOR_SECONDS) -> list[dict[str, Any]]:
    """The projects under these folders, and the days you worked on each. It stops when its time is up and keeps what it found."""
    now, until = time.time() if now is None else now, time.monotonic() + seconds
    found: dict[str, dict[str, Any]] = {}
    queue, seen = deque((root, 0) for root in roots), 0
    while queue and seen < MOST_FOLDERS and time.monotonic() < until:
        folder, depth = queue.popleft()
        seen += 1
        git = _git(folder)
        if git:
            own, repository = git
            times = _worked(own / "logs" / "HEAD", now)
            if times:
                key = os.path.normcase(str(repository))
                row = found.setdefault(key, {"id": hashlib.sha256(key.encode("utf-8")).hexdigest()[:20], "title": _named(repository), "times": set()})
                row["times"] |= times
            continue
        if depth >= DEEPEST:
            continue
        try:
            with os.scandir(folder) as inside:
                queue.extend((Path(entry.path), depth + 1) for entry in inside if entry.name.lower() not in SKIP and not entry.name.startswith((".", "$")) and entry.is_dir(follow_symlinks=False))
        except OSError:
            continue
    rows = []
    for row in found.values():
        days = sorted({time.strftime("%Y-%m-%d", time.localtime(at)) for at in row["times"]})
        rows.append({"id": row["id"], "title": row["title"], "last": max(row["times"]), "days": days})
    return sorted(rows, key=lambda row: -row["last"])[:200]


def _read() -> dict[str, Any]:
    try:
        value = json.loads(_store().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) and isinstance(value.get("projects"), list) else {}


def refresh() -> None:
    """Look again. One at a time, and only while it's switched on."""
    if not on() or not _looking.acquire(blocking=False):
        return
    try:
        rows = scan(folders())
        if on():  # it may have been switched off while it looked
            _store().parent.mkdir(parents=True, exist_ok=True)
            temporary = _store().with_suffix(".tmp")
            temporary.write_text(json.dumps({"at": time.time(), "projects": rows}, ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, _store())
    except OSError:
        pass
    finally:
        _looking.release()


def projects() -> list[dict[str, Any]]:
    """What it last saw. If that's old it looks again in the background, so nothing ever waits for it."""
    if not on():
        return []
    kept = _read()
    if time.time() - float(kept.get("at") or 0) > FRESH_FOR and not _looking.locked():
        threading.Thread(target=refresh, daemon=True, name="projects").start()
    return kept.get("projects") or []


def switch(turn_on: bool, chosen: list[str] | None = None) -> dict[str, Any]:
    kept = chaser_home.load().get("projects") or {}
    if chosen is not None:
        if not all(isinstance(one, str) and Path(one).is_absolute() and Path(one).is_dir() for one in chosen):
            raise ValueError("Choose folders that are on this computer.")
        kept = {**kept, "folders": chosen}
    chaser_home.save({"projects": {**kept, "on": turn_on}})
    if not turn_on:
        _store().unlink(missing_ok=True)  # off means it's forgotten too
    else:
        threading.Thread(target=refresh, daemon=True, name="projects").start()
    return status()


def status() -> dict[str, Any]:
    kept = _read() if on() else {}
    return {"on": on(), "looking": _looking.locked(), "folders": [str(path) for path in folders()], "projects": len(kept.get("projects") or []), "at": kept.get("at")}
