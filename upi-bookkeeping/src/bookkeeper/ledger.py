"""Daily and monthly books from categorised UPI transactions plus the vendor's own entries.

Every total is a plain sum of listed items, so the vendor or an accountant can trace any figure
back to its transactions.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

from bookkeeper.core import Entry, Txn, fy_label, fy_of

LINES = ("sales_upi", "sales_cash", "refunds", "purchases", "expenses", "loan_repayments", "personal_spend",
         "not_income")


def _blank() -> dict[str, float]:
    return {k: 0.0 for k in LINES} | {"upi_sale_count": 0, "days_with_sales": 0}


def daily_book(txns: list[Txn], entries: list[Entry]) -> dict[date, dict[str, float]]:
    days: dict[date, dict[str, float]] = defaultdict(_blank)
    for t in txns:
        d = days[t.day]
        c = t.category
        if c == "sale":
            d["sales_upi"] += t.amount
            d["upi_sale_count"] += 1
        elif c == "refund":
            d["refunds"] += t.amount
        elif c == "stock_purchase":
            d["purchases"] += t.amount
        elif c == "business_expense":
            d["expenses"] += t.amount
        elif c == "loan_repayment":
            d["loan_repayments"] += t.amount
        elif c == "personal_spend":
            d["personal_spend"] += t.amount
        elif c in ("round_trip", "self_transfer", "personal_credit") and t.direction == "credit":
            d["not_income"] += t.amount
    for e in entries:
        d = days[e.day]
        if e.kind == "cash_sale":
            d["sales_cash"] += e.amount
        elif e.kind == "cash_purchase":
            d["purchases"] += e.amount
        else:
            d["expenses"] += e.amount
    for d in days.values():
        d["days_with_sales"] = 1 if (d["sales_upi"] + d["sales_cash"]) > 0 else 0
    return dict(sorted(days.items()))


def _finish(m: dict[str, float]) -> dict[str, Any]:
    sales = m["sales_upi"] + m["sales_cash"] - m["refunds"]
    out = {k: round(v, 2) for k, v in m.items()}
    out["total_sales"] = round(sales, 2)
    out["business_costs"] = round(m["purchases"] + m["expenses"], 2)
    out["kept_after_costs"] = round(sales - m["purchases"] - m["expenses"], 2)
    out["kept_after_emi"] = round(out["kept_after_costs"] - m["loan_repayments"], 2)
    out["upi_share_of_sales"] = round(m["sales_upi"] / sales, 3) if sales > 0 else None
    out["days_with_sales"] = int(m["days_with_sales"])
    out["upi_sale_count"] = int(m["upi_sale_count"])
    return out


def monthly_book(daily: dict[date, dict[str, float]]) -> dict[str, dict[str, Any]]:
    months: dict[str, dict[str, float]] = defaultdict(_blank)
    for d, v in daily.items():
        m = months[f"{d.year}-{d.month:02d}"]
        for k in v:
            m[k] += v[k]
    return {k: _finish(v) for k, v in sorted(months.items())}


def year_totals(daily: dict[date, dict[str, float]]) -> dict[str, dict[str, Any]]:
    years: dict[int, dict[str, float]] = defaultdict(_blank)
    for d, v in daily.items():
        y = years[fy_of(d)]
        for k in v:
            y[k] += v[k]
    return {fy_label(k): _finish(v) | {"fy_start_year": k} for k, v in sorted(years.items())}
