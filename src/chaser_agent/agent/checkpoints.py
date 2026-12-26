"""Durable SQLite-backed checkpoint store for resumable agent workflows.

Standard library only. Persists workflow stage, arbitrary JSON state, structured
blockers (awaiting file, approval, or external event), and a full transition
history across process restarts.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

VALID_BLOCKER_KINDS = frozenset({"awaiting_approval", "awaiting_file", "awaiting_external"})
VALID_STATUSES = frozenset({"running", "blocked", "resumable", "completed", "failed"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Blocker:
    kind: str
    target: str
    reason: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kind not in VALID_BLOCKER_KINDS:
            raise ValueError(f"Invalid blocker kind {self.kind!r}; expected one of {sorted(VALID_BLOCKER_KINDS)}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "target": self.target,
            "reason": self.reason,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Blocker":
        return cls(
            kind=str(data["kind"]),
            target=str(data["target"]),
            reason=str(data["reason"]),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class Checkpoint:
    run_id: str
    workflow_id: str
    stage: str
    status: str
    state: dict[str, Any]
    blocker: Blocker | None
    updated_at: str
    history: list[dict[str, Any]]

    def __post_init__(self) -> None:
        if self.status not in VALID_STATUSES:
            raise ValueError(f"Invalid checkpoint status {self.status!r}; expected one of {sorted(VALID_STATUSES)}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "workflow_id": self.workflow_id,
            "stage": self.stage,
            "status": self.status,
            "state": dict(self.state),
            "blocker": self.blocker.to_dict() if self.blocker is not None else None,
            "updated_at": self.updated_at,
            "history": list(self.history),
        }


class CheckpointStore:
    """SQLite-backed durable store for workflow checkpoints and blocker rechecks."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        is_memory = str(db_path) == ":memory:"
        if not is_memory:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            if not is_memory:
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS checkpoints (
                    run_id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    status TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    blocker_json TEXT,
                    updated_at TEXT NOT NULL,
                    history_json TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_checkpoints_status ON checkpoints(status)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_checkpoints_workflow ON checkpoints(workflow_id)"
            )
            self._conn.commit()

    def _row_to_checkpoint(self, row: sqlite3.Row) -> Checkpoint:
        blocker_raw = row["blocker_json"]
        blocker = Blocker.from_dict(json.loads(blocker_raw)) if blocker_raw else None
        return Checkpoint(
            run_id=row["run_id"],
            workflow_id=row["workflow_id"],
            stage=row["stage"],
            status=row["status"],
            state=json.loads(row["state_json"]),
            blocker=blocker,
            updated_at=row["updated_at"],
            history=json.loads(row["history_json"]),
        )

    def save(
        self,
        run_id: str,
        *,
        workflow_id: str,
        stage: str,
        status: str,
        state: dict[str, Any],
        blocker: Blocker | None = None,
        note: str = "",
    ) -> Checkpoint:
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid checkpoint status {status!r}; expected one of {sorted(VALID_STATUSES)}")
        if blocker is not None and blocker.kind not in VALID_BLOCKER_KINDS:
            raise ValueError(f"Invalid blocker kind {blocker.kind!r}")

        now = _utc_now()
        with self._lock:
            existing = self.get(run_id)
            history = list(existing.history) if existing is not None else []
            entry: dict[str, Any] = {
                "at": now,
                "stage": stage,
                "status": status,
            }
            if note:
                entry["note"] = note
            if blocker is not None:
                entry["blocker"] = {"kind": blocker.kind, "target": blocker.target}
            history.append(entry)

            state_copy = json.loads(json.dumps(state, ensure_ascii=False))
            blocker_json = json.dumps(blocker.to_dict(), ensure_ascii=False) if blocker is not None else None
            self._conn.execute(
                """
                INSERT INTO checkpoints (
                    run_id, workflow_id, stage, status, state_json, blocker_json, updated_at, history_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    workflow_id = excluded.workflow_id,
                    stage = excluded.stage,
                    status = excluded.status,
                    state_json = excluded.state_json,
                    blocker_json = excluded.blocker_json,
                    updated_at = excluded.updated_at,
                    history_json = excluded.history_json
                """,
                (
                    run_id,
                    workflow_id,
                    stage,
                    status,
                    json.dumps(state_copy, ensure_ascii=False),
                    blocker_json,
                    now,
                    json.dumps(history, ensure_ascii=False),
                ),
            )
            self._conn.commit()
            return Checkpoint(
                run_id=run_id,
                workflow_id=workflow_id,
                stage=stage,
                status=status,
                state=state_copy,
                blocker=blocker,
                updated_at=now,
                history=history,
            )

    def get(self, run_id: str) -> Checkpoint | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM checkpoints WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            return self._row_to_checkpoint(row) if row is not None else None

    def list_runs(
        self,
        status: str | None = None,
        workflow_id: str | None = None,
    ) -> list[Checkpoint]:
        if status is not None and status not in VALID_STATUSES:
            raise ValueError(f"Invalid checkpoint status {status!r}")
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if workflow_id is not None:
            clauses.append("workflow_id = ?")
            params.append(workflow_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM checkpoints {where} ORDER BY updated_at DESC, run_id ASC"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_checkpoint(r) for r in rows]

    def mark_resumed(
        self,
        run_id: str,
        *,
        next_stage: str | None = None,
        resolution: dict[str, Any] | None = None,
    ) -> Checkpoint:
        with self._lock:
            existing = self.get(run_id)
            if existing is None:
                raise KeyError(f"Checkpoint not found for run_id={run_id!r}")
            merged_state = dict(existing.state)
            if resolution:
                merged_state.update(resolution)
            target_stage = next_stage if next_stage is not None else existing.stage
            note = "resumed" if next_stage is None else f"resumed at stage {next_stage}"
            return self.save(
                run_id,
                workflow_id=existing.workflow_id,
                stage=target_stage,
                status="running",
                state=merged_state,
                blocker=None,
                note=note,
            )

    def recheck_blockers(
        self,
        file_checker: Callable[[str], bool] | None = None,
        approval_checker: Callable[[str], bool] | None = None,
    ) -> list[Checkpoint]:
        check_file = file_checker or (lambda p: Path(p).exists())
        resumable: list[Checkpoint] = []
        with self._lock:
            blocked_runs = self.list_runs(status="blocked")
            for cp in blocked_runs:
                if cp.blocker is None:
                    continue
                cleared = False
                note = ""
                if cp.blocker.kind == "awaiting_file":
                    if bool(check_file(cp.blocker.target)):
                        cleared = True
                        note = f"file blocker satisfied: {cp.blocker.target}"
                elif cp.blocker.kind == "awaiting_approval":
                    if approval_checker is not None and bool(approval_checker(cp.blocker.target)):
                        cleared = True
                        note = f"approval blocker satisfied: {cp.blocker.target}"
                if cleared:
                    updated = self.save(
                        cp.run_id,
                        workflow_id=cp.workflow_id,
                        stage=cp.stage,
                        status="resumable",
                        state=cp.state,
                        blocker=cp.blocker,
                        note=note,
                    )
                    resumable.append(updated)
        return resumable

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "CheckpointStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
