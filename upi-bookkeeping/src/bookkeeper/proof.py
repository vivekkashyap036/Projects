"""Income proof: a monthly sales statement the vendor can choose to share with a lender.

It separates what UPI shows (verifiable) from what the vendor declared (cash), applies a haircut
to self-declared cash, and runs plausibility checks. It also produces a block in the shape of the
vendorscore `/score` verified_sales input, so a lender running the cash-flow score can use it.

Sharing needs a separate `share_with_lender` consent. The statement contains no transaction list,
no customer IDs and no vendor ID: only monthly totals and checks.
"""
from __future__ import annotations

from typing import Any

from bookkeeper.core import app_config


def income_statement(monthly: dict[str, dict[str, Any]], business_type: str, last_n: int = 6) -> dict[str, Any]:
    cfg = app_config()["proof"]
    months = list(monthly.items())[-last_n:]
    rows, flags = [], []
    for m, v in months:
        upi, cash = v["sales_upi"] - v["refunds"], v["sales_cash"]
        ratio = cash / upi if upi > 0 else None
        if ratio is not None and ratio > cfg["max_cash_to_upi_ratio"]:
            flags.append(f"{m}: declared cash is {ratio:.1f} times UPI sales, which is unusually high.")
        if upi <= 0 and cash > 0:
            flags.append(f"{m}: cash declared but no UPI sales.")
        if v["total_sales"] > 0 and v["purchases"] > v["total_sales"] * 1.1:
            flags.append(f"{m}: stock purchases were higher than sales.")
        rows.append({"month": m, "upi_sales": round(upi), "declared_cash_sales": round(cash),
                     "total_sales": round(v["total_sales"]), "purchases": round(v["purchases"]),
                     "kept_after_costs": round(v["kept_after_costs"]), "days_with_sales": v["days_with_sales"],
                     "not_counted_as_income": round(v["not_income"])})
    n = len(rows)
    if n < cfg["min_months"]:
        flags.append(f"Only {n} month(s) of records; lenders usually want at least {cfg['min_months']}.")
    avg_upi = sum(r["upi_sales"] for r in rows) / n if n else 0
    avg_cash = sum(r["declared_cash_sales"] for r in rows) / n if n else 0
    haircut = cfg["self_declared_cash_haircut"]
    counted = avg_upi + avg_cash * haircut
    return {
        "business_type": business_type,
        "months": rows,
        "average_monthly": {"upi_sales": round(avg_upi), "declared_cash_sales": round(avg_cash),
                            "counted_sales": round(counted)},
        "how_counted": (f"UPI sales count in full because the bank records them. Declared cash counts at "
                        f"{haircut:.0%} until a lender verifies it."),
        "checks": flags or ["No problems found."],
        "excluded": "Round trips, transfers between own accounts and personal transfers are not counted as sales.",
        "vendorscore_verified_sales": {
            "monthly_total_sales": round(counted),
            "source": "bookkeeping_records",
            "note": ("Proposed new source for vendorscore /score. Today it accepts only field_visit or bank_statement, "
                     "so a lender would enter this as supporting evidence for a field visit until the source is added."),
        },
    }
