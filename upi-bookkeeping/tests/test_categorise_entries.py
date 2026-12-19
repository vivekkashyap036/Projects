"""Categoriser and quick-entry parser."""
from __future__ import annotations

from datetime import date

from conftest import T

from bookkeeper.categorise import categorise
from bookkeeper.core import Profile, salted_hash
from bookkeeper.entries import parse_entry

D = date(2026, 10, 1)


def _cat(txns, profile):
    return {t.txn_id: t.category for t in categorise(txns, profile)}


def test_round_trip_is_not_a_sale(veg_profile):
    txns = [T(1, D, "credit", 3000, "friend@upi"), T(2, date(2026, 10, 2), "debit", 3000, "friend@upi")]
    c = _cat(txns, veg_profile)
    assert c == {"t1": "round_trip", "t2": "round_trip"}


def test_self_transfer_and_customer_sale():
    p = Profile("tea_stall", ["prepared_beverages"], own_accounts=[salted_hash("me@bank", "cp")])
    c = _cat([T(1, D, "credit", 2000, "me@bank"), T(2, D, "credit", 45, "cust@upi")], p)
    assert c == {"t1": "self_transfer", "t2": "sale"}


def test_round_personal_credit_needs_check(veg_profile):
    txns = categorise([T(1, D, "credit", 5000, "brother@upi")], veg_profile)
    assert txns[0].category == "personal_credit" and txns[0].confidence == "check"


def test_debits_supplier_loan_expense_refund(veg_profile):
    txns = [T(1, D, "debit", 9000, "mandi@upi", True, "azadpur mandi traders payment"),
            T(2, D, "debit", 3800, "fin@upi", True, "abc finance emi"),
            T(3, D, "debit", 400, "power@upi", True, "electricity bill"),
            T(4, D, "credit", 120, "cust@upi"), T(5, D, "debit", 120, "cust@upi")]
    c = _cat(txns, veg_profile)
    assert c["t1"] == "stock_purchase" and c["t2"] == "loan_repayment" and c["t3"] == "business_expense"
    assert c["t5"] == "refund"


def test_vendor_correction_wins(veg_profile):
    txns = categorise([T(1, D, "credit", 5000, "brother@upi")], veg_profile, {"t1": "sale"})
    assert txns[0].category == "sale" and txns[0].corrected_by_vendor


def test_parse_entries_english_hinglish_hindi():
    cases = {"cash sale 1200": ("cash_sale", 1200), "aaj 1500 cash bikri": ("cash_sale", 1500),
             "नकद बिक्री ८००": ("cash_sale", 800), "stock 3000": ("cash_purchase", 3000),
             "माल लिया 2500": ("cash_purchase", 2500), "rent 2000": ("cash_expense", 2000),
             "maal 2k": ("cash_purchase", 2000), "Rs 1,250 sale": ("cash_sale", 1250)}
    for text, (kind, amt) in cases.items():
        r = parse_entry(text, D)
        assert r.ok, text
        assert r.entry.kind == kind and r.entry.amount == amt, text


def test_parse_entry_asks_when_unsure():
    assert not parse_entry("cash sale", D).ok           # no amount
    assert not parse_entry("1200", D).ok                # sale or purchase?
    assert not parse_entry("sale 1200 stock", D).ok     # two kinds
    assert not parse_entry("sale 5000000", D).ok        # implausible
