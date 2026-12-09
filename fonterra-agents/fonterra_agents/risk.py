"""Supply-risk scoring, as described for the Supply Chain Risk Orchestrator.

Every signal is ranked by NZ$ at stake if nothing is done, how likely it is,
and the days left to act, and carries its top three reasons. The band decides
the route: low = monitor and log, medium = a planner reviews the fix in the
Control Tower, high = escalate to the S&OE lead the same day.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class RiskSignal:
    id: str
    title: str
    nzd_at_stake: float
    likelihood: float  # 0..1
    days_left: float
    reasons: list[str]
    route_to: str  # project that can fix it, e.g. "01", "04", "05", "07"
    source: str = "control_tower"
    detail: dict[str, Any] = field(default_factory=dict)
    band: str = ""
    expected_loss_nzd: float = 0.0
    cents_per_kgms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["nzd_at_stake"] = round(self.nzd_at_stake)
        d["expected_loss_nzd"] = round(self.expected_loss_nzd)
        return d


def score(signal: RiskSignal, rules: dict[str, Any], economics: dict[str, Any]) -> RiskSignal:
    if not 0 <= signal.likelihood <= 1:
        raise ValueError("likelihood must be between 0 and 1")
    bands = rules["risk_bands_nzd"]
    expected = signal.nzd_at_stake * signal.likelihood
    if expected >= bands["high"] or (
        signal.days_left <= rules["high_if_days_left_at_most"] and expected >= bands["medium"]
    ):
        band = "high"
    elif expected >= bands["medium"]:
        band = "medium"
    else:
        band = "low"
    signal.band = band
    signal.expected_loss_nzd = expected
    # Proposal yardstick: 1 c/kgMS ~ kgMS per season / 100 dollars.
    signal.cents_per_kgms = round(expected / (economics["kgms_per_season"] / 100), 4)
    signal.reasons = signal.reasons[:3]
    return signal


ROUTING = {
    "low": "Monitor and log, no alert",
    "medium": "Planner reviews the fix in the Control Tower",
    "high": "Escalate to the S&OE lead today",
}


def rank(signals: list[RiskSignal]) -> list[RiskSignal]:
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(signals, key=lambda s: (order[s.band], -s.expected_loss_nzd, s.days_left))
