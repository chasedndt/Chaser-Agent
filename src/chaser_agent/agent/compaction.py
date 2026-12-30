"""Deterministic, zero-LLM context compaction for long agent transcripts.

Preserves system and goal directives, cited source references, SHA-256 hashes,
file paths, and tool/approval receipts while condensing older verbose turns into
compact bullet digests and keeping the most recent events verbatim.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Iterator

_DIRECTIVE_ROLES = frozenset({"system", "goal", "directive"})
_RECEIPT_KINDS = frozenset({"tool_result", "approval", "decision", "observation", "human_answer"})

_SHA256_RE = re.compile(r"\bsha256:[0-9a-fA-F]{8,64}\b")
_WIN_PATH_RE = re.compile(r"\b[A-Za-z]:\\(?:[^\s\"'<>|,;]+\\)*[^\s\"'<>|,;]+")
_POSIX_PATH_RE = re.compile(r"(?:(?<=\s)|^)(?:/[A-Za-z0-9._-]+){2,}(?=\s|$|[),.;:])")
_REL_PATH_RE = re.compile(
    r"(?:(?<=\s)|^)(?:[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]+\.[A-Za-z0-9]{1,8}(?=\s|$|[),.;:])"
)


@dataclass(frozen=True)
class CompactedContext:
    summary: str
    recent_events: list[dict[str, Any]]
    preserved_refs: list[str]
    original_chars: int
    compacted_chars: int
    ratio: float


def _event_kind(event: dict[str, Any]) -> str:
    return str(event.get("kind") or event.get("type") or "").strip().lower()


def _event_role(event: dict[str, Any]) -> str:
    return str(event.get("role") or "").strip().lower()


def _is_directive(event: dict[str, Any]) -> bool:
    if _event_role(event) in _DIRECTIVE_ROLES or _event_kind(event) in _DIRECTIVE_ROLES:
        return True
    return bool(event.get("directive") or event.get("goal"))


def _is_receipt(event: dict[str, Any]) -> bool:
    return _event_kind(event) in _RECEIPT_KINDS or _event_role(event) in _RECEIPT_KINDS


def _extract_text(event: dict[str, Any]) -> str:
    for key in ("content", "text", "message", "summary", "output", "result"):
        val = event.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, (dict, list)) and val:
            return json.dumps(val, ensure_ascii=False, sort_keys=True)
    return json.dumps(event, ensure_ascii=False, sort_keys=True)


def _extract_refs_from_text(text: str, out: list[str], seen: set[str]) -> None:
    for pattern in (_SHA256_RE, _WIN_PATH_RE, _POSIX_PATH_RE, _REL_PATH_RE):
        for match in pattern.findall(text):
            cleaned = match.strip().rstrip(".,;:)")
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)


def _strings(value: Any) -> Iterator[str]:
    """Every string in a value, in order, however deep. A string that holds JSON, as saved tool output does, is read as JSON:
    the quotes and escapes around a path would otherwise hide it or cut it short."""
    waiting = [value]
    while waiting:
        item = waiting.pop()
        if isinstance(item, dict):
            waiting.extend(part for pair in reversed(item.items()) for part in reversed(pair))
        elif isinstance(item, (list, tuple)):
            waiting.extend(reversed(item))
        elif isinstance(item, str):
            if item.lstrip()[:1] in ("{", "["):
                try:
                    waiting.append(json.loads(item))
                    continue
                except (ValueError, RecursionError):
                    pass
            yield item


def _extract_refs(events: list[dict[str, Any]]) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()

    def add(ref: str) -> None:
        cleaned = ref.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            refs.append(cleaned)

    for event in events:
        explicit = event.get("source_refs")
        if isinstance(explicit, list):
            for item in explicit:
                if isinstance(item, str):
                    add(item)
                elif isinstance(item, dict):
                    add(json.dumps(item, ensure_ascii=False, sort_keys=True))
        elif isinstance(explicit, str):
            add(explicit)

        for key in ("path", "file_path", "sha256", "hash", "receipt_hash", "ref", "call_id"):
            val = event.get(key)
            if isinstance(val, str) and val.strip():
                if key == "sha256" and not val.startswith("sha256:"):
                    add(f"sha256:{val.strip()}")
                elif key == "call_id":
                    add(f"call:{val.strip()}")
                else:
                    add(val)

        for text in _strings(event):
            _extract_refs_from_text(text, refs, seen)

    return refs


def _single_line(text: str, limit: int) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(0, limit - 3)].rstrip() + "..."


def _format_directive(event: dict[str, Any]) -> str:
    """Every word of it, since a limit is often the last line. Later lines are indented, so none can start a section."""
    return "- " + "\n  ".join(_extract_text(event).splitlines())


def _format_receipt(event: dict[str, Any]) -> str:
    kind = _event_kind(event) or _event_role(event) or "receipt"
    tool = event.get("tool") or event.get("tool_name") or event.get("action") or ""
    decision = event.get("decision") or event.get("status") or ""
    header_parts = [p for p in (kind, str(tool), str(decision)) if p]
    header = " / ".join(header_parts)
    detail = _single_line(_extract_text(event), 280)
    return f"- [{header}] {detail}"


def _format_digest(event: dict[str, Any], line_limit: int = 180) -> str:
    label = "another agent, not the user" if event.get("from_agent") else _event_role(event) or _event_kind(event) or "event"
    detail = _single_line(_extract_text(event), line_limit)
    return f"- {label}: {detail}"


class ContextCompactor:
    """Deterministic transcript compactor suitable for instant /compress snapshots."""

    def __init__(self, max_chars: int = 24000, keep_recent: int = 6) -> None:
        if max_chars <= 0:
            raise ValueError("max_chars must be positive")
        if keep_recent < 0:
            raise ValueError("keep_recent must be non-negative")
        self.max_chars = max_chars
        self.keep_recent = keep_recent

    def prepare_snapshot(self, events: list[dict[str, Any]]) -> CompactedContext:
        original_chars = len(json.dumps(events, ensure_ascii=False))
        preserved_refs = _extract_refs(events)

        if self.keep_recent == 0:
            older_events = list(events)
            recent_events: list[dict[str, Any]] = []
        elif len(events) <= self.keep_recent:
            older_events = []
            recent_events = [dict(e) for e in events]
        else:
            older_events = list(events[:-self.keep_recent])
            recent_events = [dict(e) for e in events[-self.keep_recent:]]

        directives: list[str] = []
        receipts: list[str] = []
        digests: list[str] = []

        for event in older_events:
            if _is_directive(event):
                directives.append(_format_directive(event))
            elif _is_receipt(event):
                receipts.append(_format_receipt(event))
            else:
                digests.append(_format_digest(event))

        summary = self._assemble_summary(directives, receipts, digests)
        draft = CompactedContext(
            summary=summary,
            recent_events=recent_events,
            preserved_refs=preserved_refs,
            original_chars=original_chars,
            compacted_chars=0,
            ratio=1.0,
        )

        # If over budget, trim only non-essential digest bullets first; never drop
        # directives, preserved refs, or tool/approval receipts.
        rendered = self.render(draft)
        if len(rendered) > self.max_chars and digests:
            trimmed_digests = list(digests)
            omitted = 0
            while trimmed_digests and len(rendered) > self.max_chars:
                trimmed_digests.pop(0)
                omitted += 1
                note = [f"- ({omitted} older verbose turns condensed)"] + trimmed_digests
                summary = self._assemble_summary(directives, receipts, note)
                draft = CompactedContext(
                    summary=summary,
                    recent_events=recent_events,
                    preserved_refs=preserved_refs,
                    original_chars=original_chars,
                    compacted_chars=0,
                    ratio=1.0,
                )
                rendered = self.render(draft)

        compacted_chars = len(rendered)
        ratio = round(compacted_chars / original_chars, 4) if original_chars > 0 else 1.0
        return CompactedContext(
            summary=summary,
            recent_events=recent_events,
            preserved_refs=preserved_refs,
            original_chars=original_chars,
            compacted_chars=compacted_chars,
            ratio=ratio,
        )

    @staticmethod
    def _assemble_summary(
        directives: list[str],
        receipts: list[str],
        digests: list[str],
    ) -> str:
        sections: list[str] = []
        if directives:
            sections.append("Directives:\n" + "\n".join(directives))
        if receipts:
            sections.append("Receipts:\n" + "\n".join(receipts))
        if digests:
            sections.append("Earlier Turns:\n" + "\n".join(digests))
        return "\n\n".join(sections)

    def render(self, compacted: CompactedContext) -> str:
        parts: list[str] = []
        if compacted.summary:
            parts.append(compacted.summary)
        if compacted.preserved_refs:
            refs_block = "\n".join(f"- {ref}" for ref in compacted.preserved_refs)
            parts.append("Preserved References:\n" + refs_block)
        if compacted.recent_events:
            recent_lines = [
                json.dumps(event, ensure_ascii=False, sort_keys=True)
                for event in compacted.recent_events
            ]
            parts.append("Recent Events:\n" + "\n".join(recent_lines))
        return "\n\n".join(parts)
