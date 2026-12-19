"""Sorts UPI transactions into bookkeeping categories, with a plain reason for each.

Rules, not a model: a vendor (or their accountant) must be able to see why a payment was put
where it was, and correct it. Anything uncertain is marked "check" and shown to the vendor.

Order matters: transfers that are NOT sales (own accounts, round trips, refunds) are found first,
so they are never counted as income. This also blocks the simplest way to inflate a record:
friends sending money that is later sent back.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from bookkeeper.core import Profile, Txn, app_config


def _kw(text: str, words: list[str]) -> bool:
    return any(w in text for w in words)


def categorise(txns: list[Txn], profile: Profile, corrections: dict[str, str] | None = None) -> list[Txn]:
    cfg = app_config()["categoriser"]
    corrections = corrections or {}
    own = set(profile.own_accounts)
    by_cp: dict[str, list[Txn]] = defaultdict(list)
    for t in txns:
        by_cp[t.counterparty].append(t)
    for lst in by_cp.values():
        lst.sort(key=lambda t: (t.day, t.txn_id))

    window = timedelta(days=cfg["round_trip_window_days"])
    tol = cfg["round_trip_tolerance"]
    paired: set[str] = set()

    # --- 1. round trips: a credit from a person matched by a debit back to them (or the reverse) ---
    for cp, lst in by_cp.items():
        if cp in own:
            continue
        credits = [t for t in lst if t.direction == "credit"]
        debits = [t for t in lst if t.direction == "debit"]
        for c in credits:
            if c.txn_id in paired:
                continue
            for d in debits:
                if d.txn_id in paired:
                    continue
                if abs((d.day - c.day).days) <= window.days and abs(d.amount - c.amount) <= tol * c.amount:
                    if c.amount >= cfg["personal_min_amount"] / 4:  # tiny change-giving is a refund, below
                        paired.update({c.txn_id, d.txn_id})
                        for t in (c, d):
                            t.category, t.confidence = "round_trip", "high"
                            t.reason = (f"Rs {c.amount:,.0f} came in and about the same went back to the same person "
                                        f"within {window.days} days, so it is not counted as sales.")
                        break

    for t in txns:
        if t.txn_id in corrections:
            t.category, t.confidence, t.corrected_by_vendor = corrections[t.txn_id], "high", True
            t.reason = "You set this category."
            continue
        if t.category:
            continue
        text = t.narration.lower()
        if t.counterparty in own:
            t.category, t.confidence = "self_transfer", "high"
            t.reason = "Between your own accounts, so it is not income or spending."
        elif t.direction == "credit":
            round_amt = t.amount % cfg["personal_round_to"] == 0
            if not t.counterparty_is_business and t.amount >= cfg["personal_min_amount"] and round_amt:
                t.category, t.confidence = "personal_credit", "check"
                t.reason = (f"A round Rs {t.amount:,.0f} from one person looks like a personal transfer, not a sale. "
                            "Mark it as a sale if it was one.")
            else:
                t.category, t.confidence = "sale", "high"
                t.reason = "Payment from a customer."
        else:  # debit
            if _kw(text, cfg["loan_keywords"]):
                t.category, t.confidence, t.reason = "loan_repayment", "high", "Looks like a loan instalment."
            elif t.counterparty_is_business and _kw(text, cfg["supplier_keywords"]):
                t.category, t.confidence, t.reason = "stock_purchase", "high", "Paid to a supplier."
            elif _kw(text, cfg["expense_keywords"]):
                t.category, t.confidence, t.reason = "business_expense", "high", "A running cost of the business."
            elif t.counterparty_is_business:
                t.category, t.confidence = "stock_purchase", "check"
                t.reason = "Paid to a business. Probably stock; change it if not."
            else:
                t.category, t.confidence = "personal_spend", "check"
                t.reason = "Paid to a person. Counted as personal spending unless you change it."

    # --- 2. refunds: a small debit to someone who paid about that much in the last day ---
    rw = timedelta(days=cfg["refund_window_days"])
    for cp, lst in by_cp.items():
        if cp in own:
            continue
        for d in lst:
            if d.direction != "debit" or d.category not in ("personal_spend",) or d.corrected_by_vendor:
                continue
            for c in lst:
                if c.direction == "credit" and c.category == "sale" and timedelta(0) <= d.day - c.day <= rw \
                        and d.amount <= c.amount * (1 + tol):
                    d.category, d.confidence = "refund", "high"
                    d.reason = "Money returned to a customer who paid shortly before."
                    break
    return txns
