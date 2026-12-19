"""Synthetic demo vendors (all made up) with transaction-level UPI records, April-November 2026.

Each one shows a different situation:
* veg_seller: sells only fresh vegetables (GST-exempt), pays a mandi trader, has a loan EMI,
  gets a few round family transfers.
* kirana: mixed goods (packaged food is taxable), on course to come near the GST limit.
* tea_stall: small, with a burst of "friends' money" that is sent back (round trips) and
  transfers from the owner's own bank account; these must not count as sales.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np

from bookkeeper.core import Entry, Profile, Txn, salted_hash

START, END = date(2026, 4, 1), date(2026, 11, 30)


@dataclass
class DemoVendor:
    vendor_id: str
    name: str
    profile: Profile
    txns: list[Txn]
    entries: list[Entry]


def _days() -> list[date]:
    return [START + timedelta(days=i) for i in range((END - START).days + 1)]


def _make(vendor_id: str, name: str, profile: Profile, seed: int, sales_per_day: float, ticket: float,
          cash_per_day: float, supplier: str, supplier_every: int, purchase_share: float,
          emi: float | None, weekly_off: int | None, growth: float, rt_burst: bool = False,
          own_topups: bool = False, family_credits: bool = False) -> DemoVendor:
    rng = np.random.default_rng(seed)
    txns: list[Txn] = []
    entries: list[Entry] = []
    n = 0

    def add(day: date, direction: str, amount: float, cp: str, business: bool = False, narration: str = "") -> None:
        nonlocal n
        n += 1
        txns.append(Txn(txn_id=f"{vendor_id}-{n:06d}", day=day, direction=direction, amount=round(float(amount)),
                        counterparty=salted_hash(cp, "cp"), counterparty_is_business=business,
                        narration=narration.lower()))

    customers = [f"cust{seed}_{i}@upi" for i in range(400)]
    sup_vpa = f"{supplier.replace(' ', '').lower()}@upi"
    for i, d in enumerate(_days()):
        if weekly_off is not None and d.weekday() == weekly_off:
            continue
        level = (1 + growth) ** (i / 30)
        k = rng.poisson(sales_per_day * level)
        upi_today = 0.0
        for _ in range(k):
            amt = max(10, rng.lognormal(np.log(ticket), 0.5))
            add(d, "credit", amt, customers[rng.integers(0, len(customers))])
            upi_today += round(amt)
        if rng.random() < 0.02 and k:
            add(d, "debit", min(upi_today, round(ticket)), customers[0])  # occasional refund-ish
        cash = rng.lognormal(np.log(cash_per_day * level), 0.25)
        entries.append(Entry(day=d, kind="cash_sale", amount=round(cash), note="daily cash total"))
        if i % supplier_every == 0:
            stock = (upi_today + cash) * supplier_every * purchase_share * rng.uniform(0.85, 1.15)
            add(d, "debit", stock, sup_vpa, True, f"{supplier} payment")
        if d.day == 5 and emi:
            add(d, "debit", emi, "abc.finance@upi", True, "ABC Finance EMI")
        if d.day == 10:
            add(d, "debit", rng.uniform(300, 600), "power.board@upi", True, "electricity bill")
    if family_credits:
        for d in (date(2026, 6, 14), date(2026, 9, 2)):
            add(d, "credit", 5000, "brother.raju@upi", False, "")
    if rt_burst:
        friends = [f"friend{j}@upi" for j in range(4)]
        for j, d in enumerate([date(2026, 10, 20) + timedelta(days=x) for x in range(8)]):
            f = friends[j % 4]
            amt = 3000 + 500 * (j % 3)
            add(d, "credit", amt, f)
            add(d + timedelta(days=1), "debit", amt, f)
    if own_topups:
        own = f"{vendor_id.lower()}.savings@bank"
        profile.own_accounts.append(salted_hash(own, "cp"))
        for d in (date(2026, 5, 1), date(2026, 8, 1), date(2026, 11, 1)):
            add(d, "credit", 2000, own, False, "self transfer")
    txns.sort(key=lambda t: (t.day, t.txn_id))
    return DemoVendor(vendor_id, name, profile, txns, entries)


def demo_vendors() -> dict[str, DemoVendor]:
    return {
        "veg_seller": _make("VEG01", "Sunita (vegetable cart)",
                            Profile("vegetable_seller", ["fresh_vegetables"]), 1,
                            sales_per_day=35, ticket=60, cash_per_day=1800, supplier="Azadpur Mandi Traders",
                            supplier_every=2, purchase_share=0.72, emi=3800, weekly_off=None, growth=0.004,
                            family_credits=True),
        "kirana": _make("KIR01", "Ramesh General Store (kirana)",
                        Profile("kirana_shop", ["packaged_food", "fresh_vegetables"]), 2,
                        sales_per_day=70, ticket=140, cash_per_day=4200, supplier="Shree Distributors",
                        supplier_every=3, purchase_share=0.8, emi=9500, weekly_off=6, growth=0.012),
        "tea_stall": _make("TEA01", "Kavita (tea stall)",
                           Profile("tea_stall", ["prepared_beverages"]), 3,
                           sales_per_day=55, ticket=22, cash_per_day=700, supplier="Gupta Dairy Supply",
                           supplier_every=4, purchase_share=0.45, emi=None, weekly_off=None, growth=0.0,
                           rt_burst=True, own_topups=True),
    }
