"""Build a runtime for the local service: built-in tools, routes, and operator packs.

A pack is a Python file the operator names at startup. It can add tools, reasoners
and workflows that are not part of this open-source core, such as private business
workflows or links to a parent system. Nothing is discovered automatically.
"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path
from typing import Any

from chaser_agent.agent.builtin import register_builtin_tools
from chaser_agent.agent.reasoners import (
    ApiKeyReasoner, BridgeReasoner, ChaseOSCloudReasoner, ClaudeCliReasoner, CodexPlanReasoner, OpenAICompatibleReasoner, ReserveChain,
)
from chaser_agent.agent.runtime import AgentRuntime
from chaser_agent.agent.tooling import Toolbox
from chaser_agent.agent.workflow import WorkflowSpec

BASE_GRANTS = frozenset({"recall_output", "workspace_write", "workspace_read", "workspace_list", "update_plan", "memory_search", "memory_propose"})
GENERAL = WorkflowSpec(
    workflow_id="general",
    title="General",
    instructions="Help the operator with what they ask, using the tools you have. If you have no tool that can do it, say so plainly and say what would be needed.",
    grants=BASE_GRANTS,
    max_steps=24,
)


def general_workflow(extra_grants: list[str] | tuple[str, ...] = ()) -> WorkflowSpec:
    """The general workflow, granted the MCP tools the operator allowed. Packs' own workflows don't get them."""
    if not extra_grants:
        return GENERAL
    return WorkflowSpec(workflow_id=GENERAL.workflow_id, title=GENERAL.title, instructions=GENERAL.instructions,
                        grants=BASE_GRANTS | frozenset(extra_grants), max_steps=GENERAL.max_steps)


def add_mcp_tools(toolbox: Toolbox, settings: dict[str, Any]) -> Any:
    """Register the allowed, pinned tools of every MCP server in settings. No server is contacted until a call."""
    from chaser_agent.mcp_servers import McpToolset

    toolset = McpToolset(settings)
    toolset.register(toolbox)
    for problem in toolset.problems:
        print(f"[chaser] MCP: {problem}", file=sys.stderr)
    return toolset


def load_pack(path: Path, runtime: AgentRuntime) -> dict[str, Any]:
    """Run one operator-named pack's register(runtime). Its hash goes in the receipt."""
    if not path.is_file():
        raise ValueError(f"Pack not found: {path}")
    name = "chaser_pack_" + hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:12]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Pack cannot be loaded: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    register = getattr(module, "register", None)
    if register is None:
        raise ValueError(f"Pack has no register(runtime): {path}")
    register(runtime)
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def ordered_routes(claude_model: str = "sonnet", settings: dict | None = None) -> list:
    """Every route, with the provider chosen in `chaser model` first and its reserves behind it.

    The ladder (agent/routes.py) decides the order "auto" tries them in. A chosen provider is tried first;
    with nothing chosen it is the person's own plan, then their own API key, then ChaseOS Cloud.
    """
    from chaser_agent import chaser_home
    from chaser_agent import model_providers as providers

    settings = chaser_home.load() if settings is None else settings
    provider = providers.get(settings.get("provider"))
    cloud, claude = ChaseOSCloudReasoner.from_environment(), ClaudeCliReasoner(model=claude_model)
    codex, own_key = CodexPlanReasoner.from_environment(), ApiKeyReasoner.from_environment()
    if provider.kind == "openai":
        main = OpenAICompatibleReasoner.from_settings(settings)
    elif provider.kind == "claude-cli":
        main = claude
    else:
        if provider.id == "chaseos-cloud" and settings.get("model"):
            cloud.model = settings["model"]
        main = cloud
    routes = [main, *(r for r in (codex, claude, own_key, cloud) if r is not main), BridgeReasoner()]
    reserves = [r for r in (_reserve(entry, cloud, claude) for entry in (settings.get("reserves") or [])[:4]) if r is not None]
    if reserves:
        routes[0] = ReserveChain(routes[0], reserves)
    return routes


def _reserve(entry: dict, cloud: ChaseOSCloudReasoner, claude: ClaudeCliReasoner):
    """One reserve from settings: its provider and model; its key comes from the encrypted store, never the settings."""
    from chaser_agent import model_providers as providers

    provider = providers.BY_ID.get(str(entry.get("provider") or ""))
    if provider is None or provider.kind == "bridge":
        return None
    if provider.kind == "chaseos":
        return ChaseOSCloudReasoner(cloud._key, model=entry.get("model") or provider.model, base_url=cloud.base_url,
                                    key_source=cloud.key_source, fallback=cloud.fallback)
    if provider.kind == "claude-cli":
        return claude
    return OpenAICompatibleReasoner.from_settings({"provider": provider.id, "model": entry.get("model") or "", "base_url": entry.get("base_url") or ""})


def _start_approval_sweeper(runtime: AgentRuntime, every: float = 30.0) -> None:
    """Once a half-minute, approvals left unanswered past the timeout become a "no"."""
    import threading
    import time

    def sweep() -> None:
        while True:
            time.sleep(every)
            try:
                runtime.expire_approvals()
            except Exception:  # noqa: BLE001 - the sweeper must outlive one bad session
                pass

    threading.Thread(target=sweep, daemon=True, name="chaser-approval-timeout").start()


def _start_scheduler(runtime: AgentRuntime, every: float = 20.0) -> None:
    """Beside the sweeper: start each schedule's runs when they're due (agent/schedules.py)."""
    from chaser_agent.agent.schedules import Scheduler

    runtime.scheduler = Scheduler(runtime)
    runtime.scheduler.start(every)


def build_runtime(data_dir: Path, *, packs: tuple[Path, ...] = (), claude_model: str = "sonnet") -> AgentRuntime:
    toolbox = Toolbox()
    register_builtin_tools(toolbox, memory_database=data_dir / "agent" / "memory.db")
    # The route ladder (agent/routes.py): the person's own plan, then their own API key, then ChaseOS Cloud.
    # The guard picks per job, so a plan never takes client work and a Claude plan never takes a headless job.
    reasoners = ordered_routes(claude_model)
    runtime = AgentRuntime(data_dir, toolbox=toolbox, reasoners=reasoners)
    from chaser_agent import chaser_home
    from chaser_agent.agent.guards import Limits

    settings = chaser_home.load()
    runtime.limits = Limits.from_settings(settings.get("limits"))
    if settings.get("provider") and settings["provider"] != "bridge":
        runtime.default_reasoner = reasoners[0].reasoner_id  # the person's own choice leads the ladder; a pack may change it
    _start_approval_sweeper(runtime)
    runtime.mcp = add_mcp_tools(toolbox, settings)
    runtime.add_workflow(general_workflow(runtime.mcp.tool_ids))
    runtime.loaded_packs = [load_pack(path, runtime) for path in packs]
    _start_scheduler(runtime)  # after the packs, so a run can use their tools and workflows
    return runtime
