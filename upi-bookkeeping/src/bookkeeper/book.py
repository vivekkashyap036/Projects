"""One vendor's books: profile, UPI transactions, their own entries and corrections, and every
view the assistant offers (books, tax, summary, income proof). Pure Python, no web code."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from bookkeeper import ledger, proof, summary, tax
from bookkeeper.categorise import categorise
from bookkeeper.core import CATEGORIES, Entry, Profile, Txn, fy_label, fy_of


@dataclass
class VendorBook:
    profile: Profile
    txns: list[Txn] = field(default_factory=list)
    entries: list[Entry] = field(default_factory=list)
    corrections: dict[str, str] = field(default_factory=dict)

    def refresh(self) -> None:
        for t in self.txns:
            t.category = t.reason = t.confidence = ""
            t.corrected_by_vendor = False
        categorise(self.txns, self.profile, self.corrections)

    def add_txns(self, txns: list[Txn]) -> int:
        seen = {t.txn_id for t in self.txns}
        new = [t for t in txns if t.txn_id not in seen]
        self.txns.extend(new)
        self.txns.sort(key=lambda t: (t.day, t.txn_id))
        self.refresh()
        return len(new)

    def correct(self, txn_id: str, category: str) -> Txn:
        if category not in CATEGORIES:
            raise ValueError(f"category must be one of {list(CATEGORIES)}")
        t = next((x for x in self.txns if x.txn_id == txn_id), None)
        if t is None:
            raise KeyError(txn_id)
        self.corrections[txn_id] = category
        self.refresh()
        return t

    @property
    def last_day(self) -> date | None:
        days = [t.day for t in self.txns] + [e.day for e in self.entries]
        return max(days) if days else None

    def daily(self) -> dict[date, dict[str, float]]:
        return ledger.daily_book(self.txns, self.entries)

    def monthly(self) -> dict[str, dict[str, Any]]:
        return ledger.monthly_book(self.daily())

    def to_check(self, limit: int = 50) -> list[dict[str, Any]]:
        return [t.to_public() for t in self.txns if t.confidence == "check"][:limit]

    def tax_report(self, through: date | None = None) -> dict[str, Any]:
        through = through or self.last_day or date.today()
        years = ledger.year_totals({d: v for d, v in self.daily().items() if d <= through})
        year = years.get(fy_label(fy_of(through)), ledger._finish(ledger._blank()))
        taxable = 0.0 if self.profile.sells_only_exempt() else 1.0
        return tax.tax_report(self.profile, year, taxable, through)

    def composition_draft(self, fy: int, quarter: int) -> dict[str, Any]:
        lo, hi = tax.quarter_bounds(fy, quarter)
        q = sum(v["sales_upi"] + v["sales_cash"] - v["refunds"] for d, v in self.daily().items() if lo <= d <= hi)
        taxable = 0.0 if self.profile.sells_only_exempt() else q
        return tax.composition_draft(taxable, fy, quarter)

    def month_summary(self, month: str | None = None, provider: Any = None) -> dict[str, Any]:
        months = self.monthly()
        if not months:
            raise KeyError("no records yet")
        keys = list(months)
        month = month or keys[-1]
        if month not in months:
            raise KeyError(month)
        i = keys.index(month)
        return summary.monthly_summary(month, months[month], months[keys[i - 1]] if i else None,
                                       provider=provider if provider is not None else summary.get_provider())

    def income_statement(self, last_n: int = 6) -> dict[str, Any]:
        return proof.income_statement(self.monthly(), self.profile.business_type, last_n)
