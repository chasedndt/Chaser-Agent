"""Choosing what Chaser thinks with, from its window: any provider's key, a model on this computer, or ChaseOS Cloud.

The window's version of `chaser model`, over the same list, the same encrypted keys and the same settings. A key is
checked with its provider before it's saved, which costs nothing, and is never sent back. The choice is used from the
next task on, without a restart.
"""

from __future__ import annotations

import shutil
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from chaser_agent import chaser_home, cloud_key, key_sender
from chaser_agent import model_providers as providers

FIELDS = {"provider", "key", "model", "base_url"}
MAX_MODELS = 400
LOOK = 0.6  # seconds to see whether a program on this computer answers


class Refused(ValueError):
    """The provider said no, or couldn't be reached. Nothing was saved."""


def _offered() -> list[providers.Provider]:
    rows = [p for p in providers.CATALOGUE if p.kind != "bridge"]  # another program answers the bridge: nothing to choose here
    return sorted(rows, key=lambda p: providers.GROUPS.index(providers.group(p)))


def _here(provider: providers.Provider) -> bool | None:
    """Is it on this computer? None where that isn't the question."""
    if provider.kind == "claude-cli":
        return shutil.which("claude") is not None
    if provider.id in providers.LOCAL:
        return providers.list_models(provider.base_url, timeout=LOOK)[0] == 200
    return None


def overview(look: bool = True) -> dict[str, Any]:
    """Everything on offer. Without looking, the answer is immediate and leaves out what this computer already has."""
    settings = chaser_home.load()
    offered = _offered()
    here: list[bool | None] = [None] * len(offered)
    if look:
        with ThreadPoolExecutor(max_workers=4) as pool:
            here = list(pool.map(_here, offered))
    rows = [{"id": p.id, "label": p.label, "blurb": p.blurb, "group": providers.group(p), "needs_key": p.needs_key, "keys_page": p.keys_page,
             "asks_address": p.id == "custom", "saved": p.needs_key and providers.load_key(p.id)[1] != "none", "here": found}
            for p, found in zip(offered, here)]
    chosen, model, base_url = providers.chosen(settings)
    return {"chosen": chosen.id if settings.get("provider") else "", "label": chosen.label, "model": model,
            "address": base_url if chosen.id == "custom" else "", "providers": rows}


def _address(provider: providers.Provider, given: str, settings: dict[str, Any]) -> str:
    if provider.id != "custom":
        return provider.base_url
    address = (given or settings.get("base_url") or "").strip().rstrip("/")
    if not address:
        raise Refused("Give the address, up to /v1.")
    wrong = key_sender.why_not(address)
    if wrong:
        raise Refused(f"{wrong}.")
    return address


def _models(provider: providers.Provider, address: str, key: str) -> list[str]:
    status, ids = providers.list_models(address, key)
    if status in {401, 403}:
        raise Refused(f"{provider.label} didn't accept that key. Nothing was saved.")
    if status == 0 and provider.id in providers.LOCAL:
        raise Refused(f"{provider.label.split(' (')[0]} isn't answering. Open it on this computer, then try again.")
    if status == 0:
        raise Refused(f"{provider.label} couldn't be reached. Check your connection and try again. Nothing was saved.")
    if status != 200 and not (status == 404 and provider.id == "custom"):  # some servers of your own don't list their models
        raise Refused(f"{provider.label} answered with an error ({status}), so the key couldn't be checked. Nothing was saved. Try again in a minute.")
    return ids[:MAX_MODELS]


def choose(runtime: Any, request: dict[str, Any]) -> dict[str, Any]:
    """Check and use one provider. Where it has no usual model, the answer lists its models and the next call names one."""
    if set(request) - FIELDS or not all(isinstance(value, str) for value in request.values()):
        raise ValueError("Unsupported fields")
    provider = providers.BY_ID.get(request.get("provider") or "")
    if provider is None or provider.kind == "bridge":
        raise ValueError("Unknown provider")
    settings = chaser_home.load()
    model = " ".join((request.get("model") or "").split())[:200]
    address, ids = "", []
    if provider.kind == "claude-cli":
        if not _here(provider):
            raise Refused("Claude Code isn't installed on this computer. Install it and sign in first.")
    elif provider.kind == "chaseos":
        if providers.load_key(provider.id)[1] == "none" and not _cloud_key_in_use(runtime):
            raise Refused("Paste your ChaseOS Cloud key first.")
        model = model or (settings.get("model") if settings.get("provider") == provider.id else "") or ""
    else:
        address = _address(provider, request.get("base_url") or "", settings)
        given = (request.get("key") or "").strip()
        key = cloud_key.validate(given) if given else providers.load_key(provider.id)[0]
        if provider.needs_key and not key and provider.id != "custom":
            raise Refused(f"Paste your {provider.label} key first.")
        ids = _models(provider, address, key)
        if given:
            providers.save_key(provider.id, given)
        model = model or (settings.get("model") if settings.get("provider") == provider.id else "") or provider.model
        if not model and len(ids) == 1:
            model = ids[0]
        if not model:
            return {"chosen": False, "models": ids, "provider": provider.id}
    entry = {"provider": provider.id, "model": model, "base_url": address if provider.id == "custom" else ""}
    chaser_home.save(entry)
    return {"chosen": True, "live": use_now(runtime, entry), "models": ids, "provider": provider.id, "model": model}


def _cloud_key_in_use(runtime: Any) -> bool:
    cloud = runtime.reasoners.get(providers.DEFAULT)
    return getattr(getattr(cloud, "main", cloud), "key_source", "none") != "none"


def use_now(runtime: Any, entry: dict[str, Any]) -> bool:
    """Think with it from the next task on. With reserves set up they're chained at the start, so that waits for a restart."""
    from chaser_agent.agent.reasoners import OpenAICompatibleReasoner

    provider = providers.get(entry["provider"])
    if any(hasattr(reasoner, "reserves") for reasoner in runtime.reasoners.values()):
        return False
    others = {name: r for name, r in runtime.reasoners.items() if not isinstance(r, OpenAICompatibleReasoner)}
    if provider.kind == "openai":
        main = OpenAICompatibleReasoner.from_settings(entry)
        runtime.reasoners = {main.reasoner_id: main, **others}
    else:
        main = others.get("claude-cli" if provider.kind == "claude-cli" else providers.DEFAULT)
        if main is None:
            return False
        if provider.kind == "chaseos":
            main.model = entry["model"] or provider.model
        runtime.reasoners = others
    runtime.default_reasoner = main.reasoner_id
    runtime.refresh_routes()
    return True


def forget(runtime: Any, provider_id: str) -> dict[str, Any]:
    """Remove one saved key. If Chaser was thinking with it, it goes back to whatever else is set up."""
    provider = providers.BY_ID.get(provider_id)
    if provider is None or not provider.needs_key or provider.kind != "openai":
        raise ValueError("Unknown provider")
    removed = providers.forget_key(provider_id)
    if chaser_home.load().get("provider") == provider_id:
        chaser_home.save({"provider": "", "model": "", "base_url": ""})
        runtime.reasoners = {name: r for name, r in runtime.reasoners.items() if name != provider_id}
        if runtime.default_reasoner == provider_id:
            runtime.default_reasoner = None
        runtime.refresh_routes()
    return {"removed": removed}
