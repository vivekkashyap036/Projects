"""Config, data types and privacy helpers shared by every part of the assistant."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = Path(os.environ.get("BOOKKEEPER_CONFIG_DIR", PROJECT_ROOT / "config"))
ARTIFACT_DIR = Path(os.environ.get("BOOKKEEPER_ARTIFACT_DIR", PROJECT_ROOT / "artifacts"))
_DEV_SALT = "dev-only-salt-change-me"


@lru_cache(maxsize=1)
def app_config() -> dict[str, Any]:
    return yaml.safe_load((CONFIG_DIR / "app.yaml").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def rules() -> dict[str, Any]:
    return yaml.safe_load((CONFIG_DIR / "rules.yaml").read_text(encoding="utf-8"))


def get_logger(name: str) -> logging.Logger:
    if not logging.getLogger().handlers:
        logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return logging.getLogger(name)


def salted_hash(value: str, purpose: str = "id") -> str:
    """HMAC of an identifier. Customer UPI IDs and vendor IDs are never stored in clear."""
    salt = os.environ.get("AUDIT_SALT", _DEV_SALT)
    return hmac.new(salt.encode(), f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()[:24]


# --------------------------------------------------------------------------- #
# Data types
# --------------------------------------------------------------------------- #
Direction = Literal["credit", "debit"]
CATEGORIES = (
    "sale",              # payment from a customer
    "refund",            # money returned to a customer
    "round_trip",        # money that came in and went back to the same person: not sales
    "self_transfer",     # between the vendor's own accounts: not sales
    "personal_credit",   # large or round credit from a person (family, friend): not sales unless confirmed
    "stock_purchase",    # paid to a supplier for goods to sell
    "business_expense",  # rent, electricity, mobile, fuel
    "loan_repayment",    # EMI to a lender
    "personal_spend",    # anything else paid out
)
SALES_LIKE = {"sale"}


@dataclass
class Txn:
    """One UPI transaction as stored: the counterparty is a salted hash, never the UPI ID."""
    txn_id: str
    day: date
    direction: Direction
    amount: float
    counterparty: str                     # salted hash of the counterparty's UPI ID
    counterparty_is_business: bool = False
    narration: str = ""                   # short, lower-case; used only for keyword rules
    category: str = ""
    reason: str = ""
    confidence: str = ""                  # "high" | "check"
    corrected_by_vendor: bool = False

    def to_public(self) -> dict[str, Any]:
        d = asdict(self)
        d["day"] = self.day.isoformat()
        return d


@dataclass
class Entry:
    """Something the vendor tells us that UPI does not show: cash sales, cash purchases, expenses."""
    day: date
    kind: Literal["cash_sale", "cash_purchase", "cash_expense"]
    amount: float
    note: str = ""
    source: Literal["self_declared"] = "self_declared"

    def to_public(self) -> dict[str, Any]:
        d = asdict(self)
        d["day"] = self.day.isoformat()
        return d


@dataclass
class Profile:
    """What the assistant needs to know about the business. Set once by the vendor."""
    business_type: str
    goods: list[str]                      # e.g. ["fresh_vegetables"] or ["packaged_food", "fresh_vegetables"]
    gst_status: Literal["unregistered", "composition", "regular"] = "unregistered"
    special_category_state: bool = False
    own_accounts: list[str] = field(default_factory=list)   # salted hashes of the vendor's own UPI IDs

    def sells_only_exempt(self) -> bool:
        exempt = set(rules()["gst"]["exempt_categories"])
        return bool(self.goods) and set(self.goods) <= exempt


def fy_of(d: date) -> int:
    """Financial year label by its starting calendar year: 1 Apr 2026 - 31 Mar 2027 -> 2026."""
    start = rules()["financial_year_start_month"]
    return d.year if d.month >= start else d.year - 1


def fy_label(fy: int) -> str:
    return f"{fy}-{str(fy + 1)[-2:]}"
