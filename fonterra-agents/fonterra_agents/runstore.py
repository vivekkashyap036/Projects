"""Append-only decision log and alert bus for one planning day.

* decisions.jsonl - every proposal an agent makes, with its reason and status
  (pending -> approved/rejected by a named person). Nothing reaches SAP until a
  person approves it.
* alerts.jsonl - signals one agent raises for another. The Control Tower (01)
  hosts the alerts of every other agent, so Pack-Plant Nomination (04) posts
  its exceptions here.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class RunStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.decisions_path = self.root / "decisions.jsonl"
        self.alerts_path = self.root / "alerts.jsonl"

    # -- generic jsonl helpers ------------------------------------------
    @staticmethod
    def _read(path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    @staticmethod
    def _append(path: Path, record: dict[str, Any]) -> None:
        with path.open("a") as f:
            f.write(json.dumps(record, sort_keys=True) + "\n")

    # -- decisions ------------------------------------------------------
    def propose(self, agent: str, kind: str, subject: str, payload: dict[str, Any], reason: str,
                status: str = "pending") -> dict[str, Any]:
        """Record a proposal. status="logged" records it for audit without asking anyone to approve it."""
        record = {
            "id": f"DEC-{uuid.uuid4().hex[:8]}",
            "event": "proposed",
            "agent": agent,
            "kind": kind,
            "subject": subject,
            "payload": payload,
            "reason": reason,
            "status": status,
            "at": _now(),
        }
        self._append(self.decisions_path, record)
        return record

    def decide(self, decision_id: str, approve: bool, by: str, note: str = "") -> dict[str, Any]:
        current = self.decisions().get(decision_id)
        if current is None:
            raise KeyError(f"Unknown decision {decision_id}")
        if current["status"] != "pending":
            raise ValueError(f"{decision_id} is {current['status']}, not pending")
        record = {
            "id": decision_id,
            "event": "approved" if approve else "rejected",
            "status": "approved" if approve else "rejected",
            "by": by,
            "note": note,
            "at": _now(),
        }
        self._append(self.decisions_path, record)
        return record

    def decisions(self) -> dict[str, dict[str, Any]]:
        """Current state of every decision (log replayed in order)."""
        state: dict[str, dict[str, Any]] = {}
        for rec in self._read(self.decisions_path):
            if rec["event"] == "proposed":
                state[rec["id"]] = dict(rec)
            else:
                state[rec["id"]].update(
                    status=rec["status"], decided_by=rec["by"], decision_note=rec["note"], decided_at=rec["at"]
                )
        return state

    def pending(self) -> list[dict[str, Any]]:
        return [d for d in self.decisions().values() if d["status"] == "pending"]

    # -- alerts ---------------------------------------------------------
    def post_alert(self, source: str, alert: dict[str, Any]) -> dict[str, Any]:
        record = {"id": f"ALR-{uuid.uuid4().hex[:8]}", "source": source, "at": _now(), **alert}
        self._append(self.alerts_path, record)
        return record

    def alerts(self, source: str | None = None) -> list[dict[str, Any]]:
        items = self._read(self.alerts_path)
        return [a for a in items if source is None or a["source"] == source]
