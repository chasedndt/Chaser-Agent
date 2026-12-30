"""Where Chaser keeps its own settings on this computer, outside the private data folder.

The settings say where the data folder is, so they can't live inside it. They hold no secrets:
the ChaseOS Cloud key is kept separately and encrypted (see cloud_key.py).
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any

HOME_ENV = "CHASER_AGENT_HOME"
SETTINGS_FILE = "settings.json"
DEFAULT_PORT = 8765
DEFAULT_MEMORY_LIMIT_MB = 1500
DEFAULT_SHORTCUTS = {"stop": "Ctrl+Alt+Pause", "stop_fallback": "Ctrl+Alt+Shift+S", "take_over": "Ctrl+Alt+Shift+T", "summon": "Ctrl+Alt+Shift+C",
                     "talk": "Ctrl+Win"}
FIELDS = {"data_dir", "port", "packs", "reviewer", "memory_limit_mb", "shortcuts", "onboarded_at", "provider", "model", "base_url", "channels", "voice_model_dir", "reserves", "limits", "mcp_servers",
          "browser", "blocked_tools", "voice", "separate_approver", "watch", "projects", "sessions", "updates"}


@lru_cache(maxsize=1)
def private_copy() -> dict[str, Any]:
    """The folder and port of a private copy (see overlay/package.py), or {} for an ordinary install.

    A private copy always uses its own, whatever the environment says, so it can't touch another Chaser's work.
    """
    source = Path(__file__).resolve().parent.parent
    root = source.parent.parent
    if source != root / "app" / "src":
        return {}
    try:
        value = json.loads((root / "portable.json").read_text(encoding="utf-8-sig"))
        folder, port = Path(os.path.expandvars(value["home"])), int(value["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return {"home": folder, "port": port} if folder.is_absolute() and 1024 <= port <= 65535 else {}


def code_stamp() -> str:
    """Which copy of the code this is, from its files' names, sizes and times. The service says the one it started
    from, so opening Chaser after an update can tell that the service still running is the old one."""
    source = Path(__file__).resolve().parent
    seen = sorted((path.relative_to(source).as_posix(), path.stat().st_size, path.stat().st_mtime_ns) for path in source.rglob("*.py"))
    return hashlib.sha256(json.dumps(seen).encode("utf-8")).hexdigest()[:16]


def home() -> Path:
    """%LOCALAPPDATA%\\ChaserAgent on Windows, ~/.chaser-agent elsewhere, or CHASER_AGENT_HOME. A private copy has its own."""
    if private_copy():
        return private_copy()["home"]
    if os.environ.get(HOME_ENV):
        return Path(os.environ[HOME_ENV])
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "ChaserAgent"
    return Path.home() / ".chaser-agent"


def defaults() -> dict[str, Any]:
    return {"data_dir": str(home() / "data"), "port": private_copy().get("port", DEFAULT_PORT), "packs": [], "reviewer": "",
            "memory_limit_mb": DEFAULT_MEMORY_LIMIT_MB, "shortcuts": dict(DEFAULT_SHORTCUTS), "onboarded_at": None,
            "provider": "", "model": "", "base_url": "", "channels": {}, "voice_model_dir": "", "reserves": [], "limits": {}, "mcp_servers": {},
            "browser": {}, "blocked_tools": [], "voice": {}, "separate_approver": False, "watch": {}}


def settings_path() -> Path:
    return home() / SETTINGS_FILE


def load() -> dict[str, Any]:
    """Saved settings over the defaults. A missing or unreadable file gives the defaults."""
    value = defaults()
    try:
        saved = json.loads(settings_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return value
    if isinstance(saved, dict):
        for key in FIELDS & set(saved):
            value[key] = saved[key]
        value["shortcuts"] = {**DEFAULT_SHORTCUTS, **(saved.get("shortcuts") or {})}
    return value


def save(changes: dict[str, Any]) -> dict[str, Any]:
    """Merge changes into the saved settings and write them atomically."""
    unknown = set(changes) - FIELDS
    if unknown:
        raise ValueError(f"Unknown settings: {', '.join(sorted(unknown))}")
    value = {**load(), **changes}
    if "shortcuts" in changes:
        value["shortcuts"] = {**DEFAULT_SHORTCUTS, **load()["shortcuts"], **changes["shortcuts"]}
    target = settings_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".settings-", dir=target.parent)
    with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=1, ensure_ascii=False)
        stream.write("\n")
    os.replace(temporary, target)
    return value


def detect_chaseos() -> dict[str, Any] | None:
    """This computer's ChaseOS setup for Chaser, if it has one: ChaseOS is optional, so None is normal.

    Read from operations/chaser-agent-service.json in CHASEOS_ROOT, or in Documents\\ChaserOS.
    """
    if private_copy():
        return None
    roots = [os.environ.get("CHASEOS_ROOT"), str(Path.home() / "Documents" / "ChaserOS")]
    for root in filter(None, roots):
        binding = Path(root) / "operations" / "chaser-agent-service.json"
        try:
            value = json.loads(binding.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(value, dict) or not value.get("data_dir"):
            continue
        packs = [value["pack"]] if value.get("pack") else [str(p) for p in value.get("packs") or []]
        return {"source": str(binding), "data_dir": str(value["data_dir"]), "port": int(value.get("port") or DEFAULT_PORT),
                "packs": packs, "memory_limit_mb": int(value.get("memory_limit_mb_per_process") or DEFAULT_MEMORY_LIMIT_MB)}
    return None


def is_onboarded() -> bool:
    return bool(load().get("onboarded_at"))
