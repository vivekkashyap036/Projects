"""Turns a short message from the vendor into a bookkeeping entry.

Vendors will not fill forms. They can type (or, later, say) things like:
  "cash sale 1200", "aaj 1500 cash bikri", "नकद बिक्री 800", "stock 3000 cash", "माल लिया 2500", "rent 2000"
The parser is rule-based on purpose: it either understands the message or asks the vendor to
confirm. It never guesses an amount.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from bookkeeper.core import Entry

_DEV = str.maketrans("०१२३४५६७८९", "0123456789")
_AMOUNT = re.compile(r"(?:rs\.?|₹|inr)?\s*(\d[\d,]*(?:\.\d{1,2})?)\s*(?:k\b|हज़ार|हजार|hazaar|hazar)?", re.I)

SALE_WORDS = ["sale", "sold", "bikri", "becha", "bechi", "बिक्री", "बेचा", "बेची", "kamai", "कमाई"]
PURCHASE_WORDS = ["stock", "purchase", "bought", "maal", "mal liya", "kharida", "खरीदा", "माल", "स्टॉक"]
EXPENSE_WORDS = ["rent", "kiraya", "किराया", "bijli", "बिजली", "electricity", "transport", "auto", "petrol",
                 "diesel", "mobile", "recharge", "salary", "helper", "मज़दूरी", "मजदूरी", "kharcha", "खर्च"]
CASH_WORDS = ["cash", "nakad", "nagad", "नकद", "नगद", "कैश"]


@dataclass
class ParseResult:
    ok: bool
    entry: Entry | None
    message: str


def _amount(text: str) -> float | None:
    t = text.translate(_DEV).lower()
    m = _AMOUNT.search(t)
    if not m:
        return None
    value = float(m.group(1).replace(",", ""))
    tail = t[m.end(1):m.end(1) + 8]
    if re.match(r"\s*(k\b|हज़ार|हजार|hazaar|hazar)", tail):
        value *= 1000
    return value if value > 0 else None


def parse_entry(text: str, day: date) -> ParseResult:
    t = text.lower().strip()
    if not t:
        return ParseResult(False, None, "Please type what happened, for example 'cash sale 1200'.")
    amount = _amount(t)
    if amount is None:
        return ParseResult(False, None, "I could not find an amount. Please include it, for example 'cash sale 1200'.")
    if amount > 1_000_000:
        return ParseResult(False, None, f"Rs {amount:,.0f} is very large for one entry. Please check the amount.")
    is_sale = any(w in t for w in SALE_WORDS)
    is_buy = any(w in t for w in PURCHASE_WORDS)
    is_exp = any(w in t for w in EXPENSE_WORDS)
    if sum([is_sale, is_buy, is_exp]) != 1:
        return ParseResult(False, None, "Was this a sale, a stock purchase or an expense? Please add one of those words.")
    kind = "cash_sale" if is_sale else "cash_purchase" if is_buy else "cash_expense"
    entry = Entry(day=day, kind=kind, amount=round(amount, 2), note=text.strip()[:80])
    label = {"cash_sale": "cash sale", "cash_purchase": "cash stock purchase", "cash_expense": "cash expense"}[kind]
    return ParseResult(True, entry, f"Added: {label} of Rs {amount:,.0f} on {day.isoformat()}.")
