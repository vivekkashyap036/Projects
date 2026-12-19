from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from bookkeeper.core import Profile, Txn, salted_hash  # noqa: E402


def T(i: int, d: date, direction: str, amount: float, cp: str, business: bool = False, narration: str = "") -> Txn:
    return Txn(f"t{i}", d, direction, amount, salted_hash(cp, "cp"), business, narration)


@pytest.fixture()
def veg_profile() -> Profile:
    return Profile("vegetable_seller", ["fresh_vegetables"])


@pytest.fixture(scope="session")
def demo():
    from bookkeeper.synth import demo_vendors
    return demo_vendors()
