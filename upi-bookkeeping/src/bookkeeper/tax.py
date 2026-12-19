"""Tax guidance from the books: GST registration status, a composition-scheme draft, an income-tax
estimate under the presumptive scheme, and due-date reminders.

Everything returned is guidance or a DRAFT for the vendor to check with an accountant. The
assistant never files, never says "no tax is due" as a promise, and shows the rules' date and
sources with every answer. Rules live in config/rules.yaml.
"""
from __future__ import annotations

import calendar
from datetime import date
from typing import Any

from bookkeeper.core import Profile, fy_label, fy_of, rules

DISCLAIMER = ("Guidance only, based on rules collected in {as_of} that a chartered accountant has not yet checked. "
              "Please confirm with an accountant before filing or paying anything.")


def _projected(turnover: float, months_elapsed: int) -> float:
    return turnover / months_elapsed * 12 if months_elapsed > 0 else 0.0


def _months_elapsed(fy: int, through: date) -> int:
    start = date(fy, rules()["financial_year_start_month"], 1)
    return max(0, (through.year - start.year) * 12 + through.month - start.month + 1)


def gst_status(profile: Profile, fy_turnover: float, through: date) -> dict[str, Any]:
    g = rules()["gst"]
    fy = fy_of(through)
    threshold = g["goods_threshold_special"] if profile.special_category_state else g["goods_threshold"]
    elapsed = min(12, _months_elapsed(fy, through))
    projected = _projected(fy_turnover, elapsed)
    out: dict[str, Any] = {"financial_year": fy_label(fy), "turnover_so_far": round(fy_turnover),
                           "projected_full_year": round(projected), "threshold": threshold,
                           "months_counted": elapsed, "registered_as": profile.gst_status}
    if profile.gst_status != "unregistered":
        out.update(level="registered", headline="You are registered for GST.",
                   detail="Keep filing on time. See your due dates below.")
        return out
    if profile.sells_only_exempt():
        out.update(level="ok", headline="GST registration is not needed for what you sell.",
                   detail=("You sell only goods that are generally GST-exempt (such as fresh vegetables). A person who sells "
                           "only exempt goods does not have to register, whatever the turnover. If you start selling "
                           "anything taxable, such as packaged food, this changes."))
        return out
    share = max(fy_turnover, projected) / threshold
    if fy_turnover >= threshold:
        out.update(level="act", headline="Your sales have crossed the GST registration limit.",
                   detail=(f"Sales this year are Rs {fy_turnover:,.0f}, above the Rs {threshold:,.0f} limit. "
                           "Registration is usually required within 30 days of crossing it. Please see an accountant now."))
    elif share >= g["warn_at_share"]:
        if projected >= threshold and elapsed:
            per_month = fy_turnover / elapsed
            months_to_cross = int(-(-(threshold - fy_turnover) // per_month))
            m0 = rules()["financial_year_start_month"] - 1 + elapsed + months_to_cross - 1
            cross = date(fy + m0 // 12, m0 % 12 + 1, 1)
            out["likely_to_cross"] = cross.strftime("%B %Y")
        headline = (f"At this pace you may cross the GST registration limit around {out['likely_to_cross']}."
                    if "likely_to_cross" in out else "You are getting close to the GST registration limit.")
        out.update(level="watch", headline=headline,
                   detail=(f"At this pace, sales for the year will be about Rs {projected:,.0f}, against a limit of "
                           f"Rs {threshold:,.0f}. Exempt sales such as fresh vegetables also count towards it when you "
                           "sell any taxable goods. Talk to an accountant about registering, and about the composition "
                           "scheme for small traders."))
    else:
        out.update(level="ok", headline="You are below the GST registration limit.",
                   detail=(f"At this pace, sales for the year will be about Rs {projected:,.0f}, well below the "
                           f"Rs {threshold:,.0f} limit."))
    return out


def composition_draft(taxable_turnover_quarter: float, fy: int, quarter: int) -> dict[str, Any]:
    """Draft CMP-08 figures for a composition trader (1% of taxable turnover, verify the rate)."""
    c = rules()["gst"]["composition"]
    tax = round(taxable_turnover_quarter * c["trader_rate"])
    return {"form": "CMP-08 (draft)", "quarter": f"Q{quarter} {fy_label(fy)}",
            "taxable_turnover": round(taxable_turnover_quarter), "rate": c["trader_rate"], "tax": tax,
            "note": "Draft for your accountant. Exempt sales are not taxed but may need to be reported."}


def income_tax_estimate(fy_sales_digital: float, fy_sales_cash: float, months_elapsed: int) -> dict[str, Any]:
    it = rules()["income_tax"]
    scale = 12 / months_elapsed if months_elapsed else 0
    dig, cash = fy_sales_digital * scale, fy_sales_cash * scale
    turnover = dig + cash
    deemed = dig * it["presumptive_rate_digital"] + cash * it["presumptive_rate_other"]
    cash_share = cash / turnover if turnover else 0
    limit = it["turnover_limit_low_cash"] if cash_share <= it["low_cash_share"] else it["turnover_limit"]
    out = {"scheme": it["act"], "projected_turnover": round(turnover), "projected_digital": round(dig),
           "projected_cash": round(cash), "deemed_profit_minimum": round(deemed),
           "rates": {"digital": it["presumptive_rate_digital"], "cash": it["presumptive_rate_other"]},
           "eligible_by_turnover": turnover <= limit}
    if not out["eligible_by_turnover"]:
        out.update(level="act", headline="Your turnover is above the simple-scheme limit.",
                   detail="You may need full accounts and an audit. Please see an accountant.")
    elif deemed <= it["basic_exemption_new_regime"]:
        out.update(level="ok", headline="Your estimated business income looks below the taxable level.",
                   detail=(f"Under the simple scheme, business income is taken as at least 6% of digital sales and 8% of "
                           f"cash sales: about Rs {deemed:,.0f} for the year. That is below the Rs "
                           f"{it['basic_exemption_new_regime']:,.0f} nil-tax slab. Income from other sources is not "
                           "included, and filing a return can still be useful as proof of income."))
    elif deemed <= it["rebate_income_limit"]:
        out.update(level="watch", headline="Tax may be nil after the rebate, but you may need to file a return.",
                   detail=(f"Estimated business income under the simple scheme is about Rs {deemed:,.0f}. Under the new "
                           f"regime, income up to Rs {it['rebate_income_limit']:,.0f} usually has no tax after the rebate, "
                           "but a return may still be required. Ask an accountant."))
    else:
        out.update(level="act", headline="Income tax is likely to be due.",
                   detail=(f"Estimated business income under the simple scheme is about Rs {deemed:,.0f}, above the "
                           "rebate limit. Please see an accountant about advance tax and your return."))
    out["note"] = ("The simple scheme takes a minimum profit; if your real profit is higher, the higher figure applies. "
                   "Only digital receipts get the 6% rate.")
    return out


def due_dates(profile: Profile, today: date, horizon_days: int = 250) -> list[dict[str, str]]:
    g, it = rules()["gst"], rules()["income_tax"]
    out: list[dict[str, str]] = []
    if profile.gst_status == "composition":
        for y in (today.year, today.year + 1):
            for qend in (3, 6, 9, 12):
                m = qend % 12 + 1
                yy = y + (1 if qend == 12 else 0)
                d = date(yy, m, g["composition"]["cmp08_due_day"])
                out.append({"date": d.isoformat(), "what": "CMP-08: quarterly GST payment (composition)"})
        for y in (today.year, today.year + 1):
            mm, dd = map(int, g["composition"]["gstr4_due"].split("-"))
            out.append({"date": date(y, mm, dd).isoformat(), "what": "GSTR-4: yearly GST return (composition)"})
    for y in (today.year, today.year + 1):
        mm, dd = map(int, it["return_due"].split("-"))
        out.append({"date": date(y, mm, dd).isoformat(), "what": "Income-tax return (usual date for small businesses)"})
    out = [x for x in out if 0 <= (date.fromisoformat(x["date"]) - today).days <= horizon_days]
    return sorted(out, key=lambda x: x["date"])


def tax_report(profile: Profile, year: dict[str, Any], taxable_share: float, through: date) -> dict[str, Any]:
    r = rules()
    fy = fy_of(through)
    elapsed = min(12, _months_elapsed(fy, through))
    gst = gst_status(profile, year["total_sales"], through)
    report = {
        "rules_as_of": r["rules_as_of"], "verified_by_professional": r["verified_by_professional"],
        "disclaimer": DISCLAIMER.format(as_of=r["rules_as_of"]),
        "gst": gst,
        "income_tax": income_tax_estimate(year["sales_upi"], year["sales_cash"] - 0, elapsed),
        "due_dates": due_dates(profile, through),
        "sources": r["gst"]["sources"] + r["income_tax"]["sources"],
        "files_anything": False,
    }
    if profile.gst_status == "composition":
        q = ((through.month - r["financial_year_start_month"]) % 12) // 3 + 1
        report["composition_draft_note"] = "Use /tax/composition-draft for a quarter's draft figures."
        report["current_quarter"] = q
    report["taxable_share_assumed"] = taxable_share
    return report


def quarter_bounds(fy: int, q: int) -> tuple[date, date]:
    start_month = rules()["financial_year_start_month"] + 3 * (q - 1)
    y = fy + (start_month - 1) // 12
    m = (start_month - 1) % 12 + 1
    end_m = (m + 2 - 1) % 12 + 1
    end_y = y + (m + 2 - 1) // 12
    return date(y, m, 1), date(end_y, end_m, calendar.monthrange(end_y, end_m)[1])
