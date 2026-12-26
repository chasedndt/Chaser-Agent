"""Generic MCP policy and tamper-evident SHA-256 receipt proxy (stdlib only).

Wraps stdio JSON-RPC MCP tool calls (such as McpStdioClient) with declarative
allow / deny / require_approval rules and an append-only hash-chained JSONL
receipt log.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from chaser_agent.integrations.mcp_stdio import McpStdioClient

VALID_ACTIONS = frozenset({"allow", "deny", "require_approval"})
GENESIS_HASH = "0" * 64


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PolicyRule:
    tool_name: str
    action: str
    reason: str = ""

    def __post_init__(self) -> None:
        if self.action not in VALID_ACTIONS:
            raise ValueError(f"Invalid policy action {self.action!r}; expected one of {sorted(VALID_ACTIONS)}")

    def matches(self, tool_name: str) -> bool:
        if self.tool_name.endswith("*"):
            return tool_name.startswith(self.tool_name[:-1])
        return self.tool_name == tool_name


@dataclass(frozen=True)
class PolicyReceipt:
    seq: int
    timestamp: str
    caller_harness: str
    server_name: str
    tool_name: str
    args_sha256: str
    decision: str
    reason: str
    prev_hash: str
    receipt_hash: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _compute_receipt_hash(payload: dict[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "receipt_hash"}
    return _sha256_text(_canonical_json(body))


class ReceiptChain:
    """Append-only, SHA-256 hash-chained JSONL receipt ledger."""

    def __init__(self, log_path: Path) -> None:
        self.log_path = Path(log_path)
        self._lock = threading.Lock()
        self._cached_size: int | None = None
        self._cached_seq: int = 0
        self._cached_hash: str = GENESIS_HASH

    def _last_seq_and_hash(self) -> tuple[int, str]:
        if not self.log_path.exists():
            self._cached_size = None
            self._cached_seq = 0
            self._cached_hash = GENESIS_HASH
            return 0, GENESIS_HASH
        size = self.log_path.stat().st_size
        if size == 0:
            self._cached_size = 0
            self._cached_seq = 0
            self._cached_hash = GENESIS_HASH
            return 0, GENESIS_HASH
        if self._cached_size == size and self._cached_seq > 0:
            return self._cached_seq, self._cached_hash
        # Read tail chunk first for O(1) cold startup on large ledgers; fall back to full scan if line > 16 KiB.
        last_line = ""
        with self.log_path.open("rb") as handle:
            seek_pos = max(0, size - 16384)
            handle.seek(seek_pos)
            chunk = handle.read().decode("utf-8", errors="replace")
            lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
            if lines and (seek_pos == 0 or len(lines) > 1):
                last_line = lines[-1]
        if not last_line:
            with self.log_path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    stripped = line.strip()
                    if stripped:
                        last_line = stripped
        if not last_line:
            return 0, GENESIS_HASH
        record = json.loads(last_line)
        self._cached_size = size
        self._cached_seq = int(record["seq"])
        self._cached_hash = str(record["receipt_hash"])
        return self._cached_seq, self._cached_hash

    def append(
        self,
        caller_harness: str,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
        decision: str,
        reason: str = "",
    ) -> PolicyReceipt:
        args_sha256 = _sha256_text(_canonical_json(arguments))
        with self._lock:
            last_seq, prev_hash = self._last_seq_and_hash()
            seq = last_seq + 1
            timestamp = _utc_now()
            payload = {
                "seq": seq,
                "timestamp": timestamp,
                "caller_harness": caller_harness,
                "server_name": server_name,
                "tool_name": tool_name,
                "args_sha256": args_sha256,
                "decision": decision,
                "reason": reason,
                "prev_hash": prev_hash,
            }
            receipt_hash = _compute_receipt_hash(payload)
            receipt = PolicyReceipt(
                seq=seq,
                timestamp=timestamp,
                caller_harness=caller_harness,
                server_name=server_name,
                tool_name=tool_name,
                args_sha256=args_sha256,
                decision=decision,
                reason=reason,
                prev_hash=prev_hash,
                receipt_hash=receipt_hash,
            )
            if self._cached_size is None:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
            encoded = (_canonical_json(receipt.to_dict()) + "\n").encode("utf-8")
            with self.log_path.open("ab") as handle:
                handle.write(encoded)
                handle.flush()
            self._cached_size = (self._cached_size or 0) + len(encoded)
            self._cached_seq = seq
            self._cached_hash = receipt_hash
            return receipt

    def verify(self) -> tuple[bool, list[str]]:
        if not self.log_path.exists():
            return True, []
        errors: list[str] = []
        expected_seq = 1
        expected_prev_hash = GENESIS_HASH
        with self._lock:
            with self.log_path.open("r", encoding="utf-8") as handle:
                for line_no, raw in enumerate(handle, start=1):
                    stripped = raw.strip()
                    if not stripped:
                        continue
                    try:
                        record = json.loads(stripped)
                    except ValueError as exc:
                        errors.append(f"line {line_no}: invalid JSON ({exc})")
                        continue
                    if not isinstance(record, dict):
                        errors.append(f"line {line_no}: record is not a JSON object")
                        continue
                    seq = record.get("seq")
                    if seq != expected_seq:
                        errors.append(f"line {line_no}: expected seq {expected_seq}, got {seq!r}")
                    prev_hash = record.get("prev_hash")
                    if prev_hash != expected_prev_hash:
                        errors.append(
                            f"line {line_no}: prev_hash mismatch (expected {expected_prev_hash}, got {prev_hash!r})"
                        )
                    actual_hash = record.get("receipt_hash")
                    recomputed = _compute_receipt_hash(record)
                    if actual_hash != recomputed:
                        errors.append(
                            f"line {line_no}: receipt_hash mismatch (expected {recomputed}, got {actual_hash!r})"
                        )
                    expected_seq += 1
                    expected_prev_hash = str(actual_hash or "")
        return len(errors) == 0, errors

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        if limit <= 0 or not self.log_path.exists():
            return []
        records: list[dict[str, Any]] = []
        with self._lock:
            with self.log_path.open("r", encoding="utf-8") as handle:
                for raw in handle:
                    stripped = raw.strip()
                    if stripped:
                        records.append(json.loads(stripped))
        return records[-limit:]


class McpPolicyProxy:
    """Policy enforcement and receipt recording wrapper for MCP tool calls."""

    def __init__(
        self,
        server_name: str,
        rules: list[PolicyRule],
        receipt_chain: ReceiptChain,
        *,
        default_action: str = "deny",
        approval_callback: Callable[[str, str, dict[str, Any], str], tuple[bool, str]] | None = None,
    ) -> None:
        if default_action not in VALID_ACTIONS:
            raise ValueError(f"Invalid default_action {default_action!r}; expected one of {sorted(VALID_ACTIONS)}")
        self.server_name = server_name
        self.rules = list(rules)
        self.receipt_chain = receipt_chain
        self.default_action = default_action
        self.approval_callback = approval_callback

    def _match_rule(self, tool_name: str) -> PolicyRule:
        for rule in self.rules:
            if rule.matches(tool_name):
                return rule
        return PolicyRule(tool_name=tool_name, action=self.default_action, reason="default policy")

    def evaluate(
        self,
        caller_harness: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> tuple[bool, PolicyReceipt]:
        rule = self._match_rule(tool_name)
        permitted = False
        decision = "denied"
        reason = rule.reason

        if rule.action == "allow":
            permitted = True
            decision = "allowed"
            reason = rule.reason or "allowed by policy"
        elif rule.action == "deny":
            permitted = False
            decision = "denied"
            reason = rule.reason or "denied by policy"
        elif rule.action == "require_approval":
            if self.approval_callback is None:
                permitted = False
                decision = "denied"
                reason = "approval required but no approval callback configured"
            else:
                approved, callback_reason = self.approval_callback(
                    caller_harness,
                    tool_name,
                    arguments,
                    rule.reason,
                )
                if approved:
                    permitted = True
                    decision = "approved"
                    reason = callback_reason or rule.reason or "approved"
                else:
                    permitted = False
                    decision = "denied"
                    reason = callback_reason or rule.reason or "approval rejected"

        receipt = self.receipt_chain.append(
            caller_harness=caller_harness,
            server_name=self.server_name,
            tool_name=tool_name,
            arguments=arguments,
            decision=decision,
            reason=reason,
        )
        return permitted, receipt

    def call_through(
        self,
        client: McpStdioClient | Any,
        caller_harness: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> tuple[Any, PolicyReceipt]:
        permitted, receipt = self.evaluate(caller_harness, tool_name, arguments)
        if not permitted:
            raise PermissionError(
                f"MCP tool {tool_name!r} on server {self.server_name!r} denied: {receipt.reason}"
            )
        result = client.call(tool_name, arguments)
        return result, receipt
