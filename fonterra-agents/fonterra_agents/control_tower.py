"""Deterministic core of the Control Tower & Daily Re-plan Agent (project 01).

Turns the overnight changes into:

* a network status: each milk plant's effective capacity after downtime and
  its expected intake after overnight volume changes;
* a draft milk re-allocation: surplus milk moved to plants with headroom,
  cheapest tanker distance first, same island only;
* storage projections: days until each store is full and what to move;
* a risk register: every signal scored by NZ$ at stake, likelihood and days
  left, and routed to the project agent that can fix it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from .network import Network
from .risk import RiskSignal, rank, score


@dataclass
class PlantStatus:
    id: str
    region: str
    capacity_kl: float
    downtime_h: float
    effective_capacity_kl: float
    expected_intake_kl: float

    @property
    def balance_kl(self) -> float:
        """Positive = surplus milk the plant cannot process; negative = headroom."""
        return self.expected_intake_kl - self.effective_capacity_kl


class ControlTowerEngine:
    def __init__(self, net: Network):
        self.net = net
        self.econ = net.economics
        self.rules = net.rules

    # -- milk -----------------------------------------------------------
    def network_status(self) -> list[PlantStatus]:
        out = []
        for p in self.net.raw["milk_plants"]:
            down = self.net.downtime_hours(p["id"])
            eff = p["capacity_kl_per_day"] * max(0.0, 1 - down / 24)
            intake = p["planned_intake_kl"] * (1 + self.net.region_volume_pct(p["region"]) / 100)
            out.append(PlantStatus(p["id"], p["region"], p["capacity_kl_per_day"], down, round(eff, 1), round(intake, 1)))
        return out

    def milk_reallocation(self) -> dict[str, Any]:
        status = self.network_status()
        headroom = {s.id: -s.balance_kl for s in status if s.balance_kl < 0}
        moves, unplaced = [], []
        for s in sorted(status, key=lambda s: -s.balance_kl):
            surplus = s.balance_kl
            if surplus <= 0:
                continue
            options = []
            for t in status:
                if t.id == s.id or headroom.get(t.id, 0) <= 0:
                    continue
                if self.net.island(t.region) != self.net.island(s.region):
                    continue
                km = self.net.tanker_km(s.region, t.region)
                if km is not None:
                    options.append((km, t.id))
            for km, tid in sorted(options):
                if surplus <= 0:
                    break
                qty = min(surplus, headroom[tid])
                headroom[tid] -= qty
                surplus -= qty
                moves.append({
                    "from": s.id, "to": tid, "kl": round(qty), "km": km,
                    "cost_nzd": round(qty * km * self.econ["tanker_cost_nzd_per_kl_km"]),
                })
            if surplus > 0:
                unplaced.append({
                    "plant": s.id, "kl": round(surplus),
                    "value_at_risk_nzd": round(surplus * self.econ["milk_value_nzd_per_kl"]),
                })
        return {
            "moves": moves,
            "unplaced": unplaced,
            "total_moved_kl": sum(m["kl"] for m in moves),
            "total_tanker_cost_nzd": sum(m["cost_nzd"] for m in moves),
        }

    # -- storage --------------------------------------------------------
    def storage(self, horizon_days: int | None = None) -> list[dict[str, Any]]:
        horizon = horizon_days or self.rules["storage_horizon_days"]
        stores = self.net.raw["stores"]
        out = []
        for s in stores:
            net_flow = s["inflow_t_per_day"] - s["outflow_t_per_day"]
            free = s["capacity_t"] - s["level_t"]
            days_to_full = round(free / net_flow, 1) if net_flow > 0 else None
            overflow = max(0.0, net_flow * horizon - free)
            out.append({
                "id": s["id"], "region": s["region"], "fill_pct": round(100 * s["level_t"] / s["capacity_t"], 1),
                "free_t": free, "net_flow_t_per_day": net_flow, "days_to_full": days_to_full,
                "overflow_in_horizon_t": round(overflow),
            })
        # Suggest transfers to same-island stores that stay below full over the horizon.
        for rec in out:
            if not rec["overflow_in_horizon_t"]:
                continue
            spare = [
                (o["free_t"] - max(0, o["net_flow_t_per_day"]) * horizon, o["id"])
                for o in out
                if o["id"] != rec["id"]
                and self.net.island(o["region"]) == self.net.island(rec["region"])
                and o["overflow_in_horizon_t"] == 0
            ]
            spare = [(room, sid) for room, sid in spare if room > 0]
            if spare:
                room, sid = max(spare)
                qty = min(rec["overflow_in_horizon_t"], room)
                rec["suggested_transfer"] = {
                    "to": sid, "t": round(qty),
                    "cost_nzd": round(qty * self.econ["store_transfer_cost_nzd_per_t"]),
                }
        return out

    # -- risk register --------------------------------------------------
    def risk_register(self, extra: list[RiskSignal] | None = None) -> list[RiskSignal]:
        signals: list[RiskSignal] = []
        realloc = self.milk_reallocation()
        status = {s.id: s for s in self.network_status()}

        for s in status.values():
            if s.balance_kl <= 0:
                continue
            moves = [m for m in realloc["moves"] if m["from"] == s.id]
            moved = sum(m["kl"] for m in moves)
            left = next((u["kl"] for u in realloc["unplaced"] if u["plant"] == s.id), 0)
            reasons = [
                f"{s.id} capacity {s.effective_capacity_kl:,.0f} kl (down {s.downtime_h:.0f} h) vs expected intake {s.expected_intake_kl:,.0f} kl",
                f"Draft re-allocation moves {moved:,} kl to {', '.join(m['to'] for m in moves) or 'no plant'} "
                f"for NZ${sum(m['cost_nzd'] for m in moves):,} in tanker cost",
            ]
            if left:
                reasons.append(f"{left:,} kl still has no same-island plant with headroom")
            signals.append(RiskSignal(
                id=f"MILK-{s.id}",
                title=f"{s.id} cannot process {s.balance_kl:,.0f} kl of milk today",
                # At stake if nothing is done: all surplus milk. The draft fix covers part of it.
                nzd_at_stake=s.balance_kl * self.econ["milk_value_nzd_per_kl"],
                likelihood=0.9, days_left=0.5, reasons=reasons, route_to="01",
                detail={"surplus_kl": round(s.balance_kl), "moves": moves, "unplaced_kl": left,
                        "unplaced_value_nzd": round(left * self.econ["milk_value_nzd_per_kl"])},
            ))

        for st in self.storage():
            if st["days_to_full"] is None or not st["overflow_in_horizon_t"]:
                continue
            likelihood = 0.9 if st["days_to_full"] <= 3 else 0.7
            reasons = [
                f"{st['fill_pct']}% full, filling {st['net_flow_t_per_day']} t/day: full in {st['days_to_full']} days",
                f"{st['overflow_in_horizon_t']:,} t over capacity within {self.rules['storage_horizon_days']} days",
            ]
            if "suggested_transfer" in st:
                tr = st["suggested_transfer"]
                reasons.append(f"Move {tr['t']:,} t to {tr['to']} (NZ${tr['cost_nzd']:,}) or pull shipments forward")
            signals.append(RiskSignal(
                id=f"STORE-{st['id']}", title=f"{st['id']} heading for full in {st['days_to_full']} days",
                nzd_at_stake=st["overflow_in_horizon_t"] * self.econ["storage_overflow_cost_nzd_per_t"],
                likelihood=likelihood, days_left=st["days_to_full"], reasons=reasons, route_to="05", detail=st,
            ))

        for ev in self.net.data_mismatches():
            affected = [o["id"] for o in self.net.raw["orders"]
                        if o["product"] == ev.get("product") and o["packaging"] == ev.get("packaging")]
            tonnes = sum(self.net.order(o)["qty_t"] for o in affected)
            signals.append(RiskSignal(
                id=f"DATA-{ev['id']}", title=f"Master data mismatch on {ev['object']}",
                # ~10% of order value exposed to document/invoice errors
                nzd_at_stake=tonnes * self.econ["indicative_product_value_nzd_per_t"] * 0.1, likelihood=0.5, days_left=3,
                reasons=[f"ECC: {ev['ecc_value']}; S/4: {ev['s4_value']}",
                         f"Affects open orders {', '.join(affected) or 'none'} ({tonnes} t)",
                         "Wrong weights flow into documents and invoices"],
                route_to="07", detail=ev,
            ))

        for oid, ev in self.net.changed_orders().items():
            o = self.net.order(oid)
            signals.append(RiskSignal(
                id=f"ORDER-{oid}", title=f"{oid} changed overnight ({ev['field']} {ev['old']} -> {ev['new']})",
                nzd_at_stake=(abs(ev["new"] - ev["old"]) * self.econ["indicative_product_value_nzd_per_t"]
                              if ev["field"] == "qty_t" else o["qty_t"] * self.econ["indicative_product_value_nzd_per_t"] * 0.1),
                likelihood=0.3, days_left=(self._days_to(o["vessel_cutoff"])),
                reasons=[ev.get("note", ""), f"Vessel cut-off {o['vessel_cutoff']} at {o['port']}",
                         "Pack-plant nomination must be re-checked"],
                route_to="04", detail=ev,
            ))

        for ev in self.net.events:
            if ev["type"] == "milk_volume_change" and ev["pct"] < 0:
                plants = [p for p in self.net.raw["milk_plants"] if p["region"] == ev["region"]]
                lost = sum(p["planned_intake_kl"] for p in plants) * -ev["pct"] / 100
                signals.append(RiskSignal(
                    id=f"SUPPLY-{ev['id']}", title=f"{self.net.raw['regions'][ev['region']]['name']} milk {ev['pct']:+.1f}%",
                    nzd_at_stake=lost * 30, likelihood=0.5, days_left=2,
                    reasons=[ev["note"], f"About {lost:,.0f} kl less milk to schedule", "Re-check run lengths on affected plants"],
                    route_to="03", detail=ev,
                ))

        signals.extend(extra or [])
        return rank([score(s, self.rules, self.econ) for s in signals])

    def _days_to(self, iso: str) -> float:
        return float((date.fromisoformat(iso) - self.net.as_of).days)
