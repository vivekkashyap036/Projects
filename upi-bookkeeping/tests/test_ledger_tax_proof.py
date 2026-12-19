"""Books, tax guidance and income proof."""
from __future__ import annotations

from datetime import date

import pytest
from conftest import T

from bookkeeper import ledger, tax
from bookkeeper.book import VendorBook
from bookkeeper.core import Entry, Profile, fy_of, rules
from bookkeeper.proof import income_statement

D = date(2026, 10, 1)


def test_books_add_up(veg_profile):
    b = VendorBook(veg_profile)
    b.entries = [Entry(D, "cash_sale", 1000), Entry(D, "cash_expense", 100)]
    b.add_txns([T(1, D, "credit", 500, "c1@upi"), T(2, D, "credit", 3000, "f@upi"),
                T(3, date(2026, 10, 2), "debit", 3000, "f@upi"),
                T(4, D, "debit", 900, "m@upi", True, "mandi payment")])
    m = b.monthly()["2026-10"]
    assert m["sales_upi"] == 500 and m["sales_cash"] == 1000 and m["not_income"] == 3000
    assert m["total_sales"] == 1500 and m["business_costs"] == 1000 and m["kept_after_costs"] == 500


def test_financial_year():
    assert fy_of(date(2026, 3, 31)) == 2025 and fy_of(date(2026, 4, 1)) == 2026


def test_exempt_only_seller_never_needs_gst(veg_profile):
    g = tax.gst_status(veg_profile, 9_000_000, date(2026, 11, 30))
    assert g["level"] == "ok" and "not needed" in g["headline"]


def test_mixed_seller_thresholds():
    p = Profile("kirana_shop", ["packaged_food", "fresh_vegetables"])
    assert tax.gst_status(p, 1_000_000, date(2026, 11, 30))["level"] == "ok"
    w = tax.gst_status(p, 3_000_000, date(2026, 11, 30))
    assert w["level"] == "watch" and w["likely_to_cross"] == "February 2027"  # 3.75 lakh a month: crosses 40 lakh in February
    assert tax.gst_status(p, 4_100_000, date(2026, 11, 30))["level"] == "act"
    special = Profile("kirana_shop", ["packaged_food"], special_category_state=True)
    assert tax.gst_status(special, 1_900_000, date(2026, 11, 30))["threshold"] == rules()["gst"]["goods_threshold_special"]


def test_income_tax_uses_6_and_8_percent():
    e = tax.income_tax_estimate(1_000_000, 500_000, 12)
    assert e["deemed_profit_minimum"] == round(1_000_000 * 0.06 + 500_000 * 0.08)
    assert e["level"] == "ok"
    assert tax.income_tax_estimate(15_000_000, 5_000_000, 12)["level"] == "act"


def test_composition_draft_is_a_draft():
    d = tax.composition_draft(500_000, 2026, 2)
    assert d["tax"] == 5000 and "draft" in d["form"].lower()


def test_tax_report_never_files_and_cites_sources(demo):
    v = demo["kirana"]
    b = VendorBook(v.profile)
    b.entries = v.entries
    b.add_txns(v.txns)
    r = b.tax_report()
    assert r["files_anything"] is False and r["verified_by_professional"] is False
    assert "accountant" in r["disclaimer"] and r["sources"]
    assert r["gst"]["level"] == "watch"


def test_due_dates_composition():
    p = Profile("kirana_shop", ["packaged_food"], gst_status="composition")
    dd = tax.due_dates(p, date(2026, 12, 19))
    assert {"date": "2027-01-18", "what": "CMP-08: quarterly GST payment (composition)"} in dd


def test_quarter_bounds():
    assert tax.quarter_bounds(2026, 4) == (date(2027, 1, 1), date(2027, 3, 31))


def test_income_statement_haircut_and_privacy(demo):
    v = demo["veg_seller"]
    b = VendorBook(v.profile)
    b.entries = v.entries
    b.add_txns(v.txns)
    s = income_statement(b.monthly(), "vegetable_seller")
    a = s["average_monthly"]
    assert abs(a["counted_sales"] - (a["upi_sales"] + a["declared_cash_sales"] * 0.5)) <= 1
    blob = str(s)
    assert "VEG01" not in blob and "txn_id" not in blob and "@upi" not in blob
    assert s["vendorscore_verified_sales"]["monthly_total_sales"] == a["counted_sales"]


def test_income_statement_flags_implausible_cash():
    months = {"2026-10": ledger._finish(ledger._blank() | {"sales_upi": 1000, "sales_cash": 9000, "days_with_sales": 20})}
    s = income_statement(months, "x")
    assert any("unusually high" in f for f in s["checks"])
    assert any("at least" in f for f in s["checks"])


def test_demo_is_deterministic():
    from bookkeeper.synth import demo_vendors
    a, b = demo_vendors()["tea_stall"], demo_vendors()["tea_stall"]
    assert [(t.amount, t.day) for t in a.txns] == [(t.amount, t.day) for t in b.txns]


@pytest.mark.parametrize("key", ["veg_seller", "kirana", "tea_stall"])
def test_demo_round_trips_never_counted(demo, key):
    v = demo[key]
    b = VendorBook(v.profile)
    b.add_txns(v.txns)
    for t in b.txns:
        if t.category == "round_trip":
            assert t.direction in ("credit", "debit")
    sales = sum(t.amount for t in b.txns if t.category == "sale")
    assert sales == sum(d["sales_upi"] for d in b.daily().values())
