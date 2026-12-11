"""Deterministic core of the Pack-Plant Nomination Agent (project 04).

For every open sales order it evaluates each pack plant that could fill it,
across both ERPs, and picks the cheapest feasible one:

    cost = land freight + cross-ERP handling - credit for shipping aged stock

Feasible means: the plant can pack the product/packaging, holds enough stock
that will still meet the customer's minimum remaining shelf life, has packing
capacity left this week, and can reach the port before the vessel cut-off.
Stock is drawn first-expired-first-out so ageing stock ships first.

Orders are processed in cut-off order and each pick reserves stock and
capacity, so later orders see what is left. Anything that is not clear-cut
becomes an exception for the agent (and a planner) to resolve.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any

from .network import Network


def nzd(value: float) -> str:
    return f"-NZ${-value:,.0f}" if value < 0 else f"NZ${value:,.0f}"


@dataclass
class Candidate:
    pack_plant: str
    feasible: bool
    cost_nzd: float | None = None
    freight_nzd: float | None = None
    cross_erp: bool = False
    aged_t: float = 0.0
    lots: list[dict[str, Any]] = field(default_factory=list)
    eligible_stock_t: float = 0.0
    capacity_left_t: float = 0.0
    arrival: str | None = None
    blockers: list[str] = field(default_factory=list)


@dataclass
class Nomination:
    order_id: str
    status: str  # "clear" | "exception"
    pack_plant: str | None
    reason: str
    issues: list[str]
    candidates: list[Candidate]
    allocations: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class NominationEngine:
    def __init__(self, net: Network):
        self.net = net
        self.as_of = net.as_of
        self.rules = net.rules
        self.econ = net.economics
        # Mutable working state: stock left per lot and capacity left per plant.
        self.stock_left = {lot["id"]: float(lot["qty_t"]) for lot in net.raw["stock_lots"]}
        self.capacity_left = {p["id"]: float(p["weekly_capacity_t"]) for p in net.raw["pack_plants"]}
        self.results: dict[str, Nomination] = {}

    # -- helpers --------------------------------------------------------
    def _lot_age(self, lot: dict[str, Any]) -> int:
        return (self.as_of - date.fromisoformat(lot["produced"])).days

    def _remaining_life_at(self, lot: dict[str, Any], when: date) -> int:
        life = self.rules["shelf_life_days"][lot["product"]]
        return life - (when - date.fromisoformat(lot["produced"])).days

    def evaluate(self, order: dict[str, Any], plant: dict[str, Any]) -> Candidate:
        cand = Candidate(pack_plant=plant["id"], feasible=False)
        key = f"{order['product']}:{order['packaging']}"
        if key not in plant["capabilities"]:
            cand.blockers.append(f"cannot pack {key}")
            return cand
        lane = self.net.lane(plant["id"], order["port"])
        if lane is None:
            cand.blockers.append(f"no lane to port {order['port']}")
            return cand
        cutoff = date.fromisoformat(order["vessel_cutoff"])
        arrival = self.as_of + timedelta(days=self.rules["pack_lead_days"] + lane["days"])
        cand.arrival = arrival.isoformat()
        if arrival > cutoff:
            cand.blockers.append(f"arrives {arrival} after cut-off {cutoff}")

        cand.capacity_left_t = self.capacity_left[plant["id"]]
        if cand.capacity_left_t < order["qty_t"]:
            cand.blockers.append(f"packing capacity left {cand.capacity_left_t:.0f} t < {order['qty_t']} t")

        lots = [
            l for l in self.net.raw["stock_lots"]
            if l["pack_plant"] == plant["id"]
            and l["product"] == order["product"]
            and l["packaging"] == order["packaging"]
            and self.stock_left[l["id"]] > 0
        ]
        eligible = [l for l in lots if self._remaining_life_at(l, cutoff) >= order["min_remaining_shelf_life_days"]]
        too_old = sum(self.stock_left[l["id"]] for l in lots if l not in eligible)
        eligible.sort(key=lambda l: l["produced"])  # FEFO: oldest first
        cand.eligible_stock_t = sum(self.stock_left[l["id"]] for l in eligible)
        if cand.eligible_stock_t < order["qty_t"]:
            msg = f"eligible stock {cand.eligible_stock_t:.0f} t < {order['qty_t']} t"
            if too_old:
                msg += f" ({too_old:.0f} t fails the {order['min_remaining_shelf_life_days']}-day shelf-life rule)"
            cand.blockers.append(msg)

        need = float(order["qty_t"])
        for lot in eligible:
            if need <= 0:
                break
            take = min(need, self.stock_left[lot["id"]])
            age = self._lot_age(lot)
            cand.lots.append({"lot": lot["id"], "qty_t": take, "age_days": age})
            if age > self.rules["aged_threshold_days"]:
                cand.aged_t += take
            need -= take

        cand.cross_erp = plant["erp"] != order["erp"]
        cand.freight_nzd = lane["nzd_per_t"] * order["qty_t"]
        cand.cost_nzd = (
            cand.freight_nzd
            + (self.econ["cross_erp_penalty_nzd_per_order"] if cand.cross_erp else 0)
            - cand.aged_t * self.econ["aged_stock_credit_nzd_per_t"]
        )
        cand.feasible = not cand.blockers
        return cand

    def _reserve(self, plant_id: str, lots: list[dict[str, Any]], qty: float) -> None:
        self.capacity_left[plant_id] -= qty
        for l in lots:
            self.stock_left[l["lot"]] -= l["qty_t"]

    def _reason(self, order: dict[str, Any], best: Candidate, runner_up: Candidate | None) -> str:
        parts = [
            f"{best.pack_plant} has the lowest net cost ({nzd(best.cost_nzd)}; land freight {nzd(best.freight_nzd)}) "
            f"and reaches {order['port']} on {best.arrival}, before the {order['vessel_cutoff']} cut-off."
        ]
        if best.aged_t:
            credit = best.aged_t * self.econ["aged_stock_credit_nzd_per_t"]
            parts.append(f"It ships {best.aged_t:.0f} t of aged stock first (credit {nzd(credit)}).")
        if best.cross_erp:
            parts.append(
                f"Order is in {order['erp']} but the plant runs on "
                f"{self.net.pack_plant(best.pack_plant)['erp']}: needs the cross-ERP stock transfer."
            )
        if runner_up:
            parts.append(f"Next best: {runner_up.pack_plant} at {nzd(runner_up.cost_nzd)}.")
        return " ".join(parts)

    # -- main -----------------------------------------------------------
    def nominate(self, order_id: str) -> Nomination:
        order = self.net.order(order_id)
        cands = [self.evaluate(order, p) for p in self.net.raw["pack_plants"]]
        feasible = sorted((c for c in cands if c.feasible), key=lambda c: c.cost_nzd)
        issues: list[str] = []

        changed = self.net.changed_orders().get(order_id)
        if changed:
            issues.append(
                f"Order changed overnight ({changed['field']} {changed['old']} -> {changed['new']}); "
                "confirm with the customer team"
            )
        for mm in self.net.data_mismatches():
            if mm.get("product") == order["product"] and mm.get("packaging") == order["packaging"]:
                issues.append(f"Master data mismatch on {mm['object']}: ECC {mm['ecc_value']} vs S/4 {mm['s4_value']}")

        if not feasible:
            issues.insert(0, "No single pack plant can fill this order")
            nom = Nomination(order_id, "exception", None, "No feasible single plant.", issues, cands)
        else:
            best = feasible[0]
            runner = feasible[1] if len(feasible) > 1 else None
            if runner and (runner.cost_nzd - best.cost_nzd) < self.rules["close_call_margin"] * abs(best.cost_nzd):
                issues.append(f"Close call: {runner.pack_plant} is within {self.rules['close_call_margin']:.0%} on cost")
            status = "exception" if issues else "clear"
            nom = Nomination(order_id, status, best.pack_plant, self._reason(order, best, runner), issues, cands,
                             allocations=[{"pack_plant": best.pack_plant, "qty_t": order["qty_t"], "lots": best.lots}])
            self._reserve(best.pack_plant, best.lots, order["qty_t"])
        self.results[order_id] = nom
        return nom

    def run(self) -> list[Nomination]:
        orders = sorted(self.net.raw["orders"], key=lambda o: (o["vessel_cutoff"], o["id"]))
        return [self.nominate(o["id"]) for o in orders]

    # -- used by the agent to test alternatives -------------------------
    def release(self, order_id: str) -> None:
        """Give back what the engine reserved for an order (before re-planning it)."""
        nom = self.results.get(order_id)
        if not nom:
            return
        for alloc in nom.allocations:
            self.capacity_left[alloc["pack_plant"]] += alloc["qty_t"]
            for l in alloc["lots"]:
                self.stock_left[l["lot"]] += l["qty_t"]
        nom.allocations = []

    def check_split(self, order_id: str, parts: list[dict[str, Any]]) -> tuple[bool, list[str], list[dict[str, Any]], float]:
        """Validate a split nomination: [{pack_plant, qty_t}, ...]. Returns ok, problems, allocations, cost."""
        order = self.net.order(order_id)
        problems: list[str] = []
        total = sum(p["qty_t"] for p in parts)
        if abs(total - order["qty_t"]) > 1e-6:
            problems.append(f"split totals {total} t but order is {order['qty_t']} t")
        allocations, cost = [], 0.0
        for p in parts:
            sub = dict(order, qty_t=p["qty_t"])
            try:
                plant = self.net.pack_plant(p["pack_plant"])
            except StopIteration:
                problems.append(f"unknown pack plant {p['pack_plant']}")
                continue
            c = self.evaluate(sub, plant)
            if not c.feasible:
                problems.append(f"{p['pack_plant']} for {p['qty_t']} t: " + "; ".join(c.blockers))
            else:
                cost += c.cost_nzd
                allocations.append({"pack_plant": c.pack_plant, "qty_t": p["qty_t"], "lots": c.lots, "cost_nzd": c.cost_nzd})
        return (not problems, problems, allocations, cost)

    def commit(self, order_id: str, allocations: list[dict[str, Any]]) -> None:
        self.release(order_id)
        for a in allocations:
            self._reserve(a["pack_plant"], a["lots"], a["qty_t"])
        self.results[order_id].allocations = allocations
