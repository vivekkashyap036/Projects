"""Consent records and a keyed, append-only audit log (the same approach as vendorscore).

* Consent is a record with a purpose: `bookkeeping` (read the vendor's UPI transactions to keep
  books) or `share_with_lender` (send a monthly sales statement to a named lender). One purpose
  cannot be used for the other, and withdrawal works at once.
* The audit log is JSON lines, each entry HMAC-chained with AUDIT_KEY, so edits and removals are
  detected. It records actions and outcomes, never amounts, transactions or IDs in clear.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from bookkeeper.core import app_config, salted_hash

_DEV_KEY = "dev-only-audit-key-change-me"
GENESIS = "0" * 64


class ConsentProblem(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


@dataclass
class Consent:
    consent_id: str
    vendor_hash: str
    purpose: str
    recipient: str | None
    given_at: str
    expires_at: str
    evidence: str
    status: str = "active"
    withdrawn_at: str | None = None


class ConsentStore:
    def __init__(self) -> None:
        self._items: dict[str, Consent] = {}
        self._lock = threading.Lock()

    def record(self, vendor_id: str, purpose: str, evidence: str, recipient: str | None = None,
               days: int | None = None, now: datetime | None = None) -> Consent:
        cfg = app_config()["consent"]
        if purpose not in cfg["purposes"]:
            raise ConsentProblem("CONSENT_BAD_PURPOSE", f"purpose must be one of {cfg['purposes']}")
        if purpose == "share_with_lender" and not recipient:
            raise ConsentProblem("CONSENT_RECIPIENT_REQUIRED", "say which lender the statement will go to")
        now = now or datetime.now(timezone.utc)
        days = days or cfg["default_days"][purpose]
        c = Consent(consent_id="cns_" + uuid.uuid4().hex[:16], vendor_hash=salted_hash(vendor_id, "vendor"),
                    purpose=purpose, recipient=recipient, given_at=now.isoformat(timespec="seconds"),
                    expires_at=(now + timedelta(days=days)).isoformat(timespec="seconds"), evidence=evidence[:64])
        with self._lock:
            self._items[c.consent_id] = c
        return c

    def withdraw(self, consent_id: str, now: datetime | None = None) -> Consent:
        c = self._items.get(consent_id)
        if c is None:
            raise ConsentProblem("CONSENT_NOT_FOUND", "no such consent")
        c.status, c.withdrawn_at = "withdrawn", (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
        return c

    def check(self, consent_id: str | None, vendor_id: str, purpose: str, now: datetime | None = None) -> Consent:
        if not consent_id:
            raise ConsentProblem("CONSENT_REQUIRED", f"a '{purpose}' consent is needed")
        c = self._items.get(consent_id)
        if c is None:
            raise ConsentProblem("CONSENT_NOT_FOUND", "no such consent")
        if c.vendor_hash != salted_hash(vendor_id, "vendor"):
            raise ConsentProblem("CONSENT_VENDOR_MISMATCH", "this consent belongs to another vendor")
        if c.purpose != purpose:
            raise ConsentProblem("CONSENT_WRONG_PURPOSE", f"this consent is for '{c.purpose}', not '{purpose}'")
        if c.status != "active":
            raise ConsentProblem("CONSENT_WITHDRAWN", "the vendor withdrew this consent")
        if datetime.fromisoformat(c.expires_at) <= (now or datetime.now(timezone.utc)):
            raise ConsentProblem("CONSENT_EXPIRED", "this consent has expired")
        return c

    def public(self, c: Consent) -> dict[str, Any]:
        return asdict(c)


class AuditLog:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    @staticmethod
    def _key() -> bytes:
        return os.environ.get("AUDIT_KEY", _DEV_KEY).encode()

    def _last(self) -> tuple[int, str]:
        if not self.path.exists() or self.path.stat().st_size == 0:
            return 0, GENESIS
        last = self.path.read_text(encoding="utf-8").strip().splitlines()[-1]
        e = json.loads(last)
        return e["seq"], e["entry_hash"]

    def append(self, event: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            seq, prev = self._last()
            e = {"seq": seq + 1, "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                 "event": event, **fields, "prev_hash": prev}
            body = json.dumps(e, sort_keys=True, ensure_ascii=False)
            e["entry_hash"] = hmac.new(self._key(), body.encode(), hashlib.sha256).hexdigest()
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(e, sort_keys=True, ensure_ascii=False) + "\n")
            return e

    def verify(self) -> tuple[bool, int]:
        if not self.path.exists():
            return True, 0
        prev, n = GENESIS, 0
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            e = json.loads(line)
            h = e.pop("entry_hash")
            body = json.dumps(e, sort_keys=True, ensure_ascii=False)
            if e["prev_hash"] != prev or e["seq"] != n + 1 or \
                    not hmac.compare_digest(h, hmac.new(self._key(), body.encode(), hashlib.sha256).hexdigest()):
                return False, n
            prev, n = h, n + 1
        return True, n

    def tail(self, n: int = 30) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(x) for x in self.path.read_text(encoding="utf-8").strip().splitlines()[-n:]]
