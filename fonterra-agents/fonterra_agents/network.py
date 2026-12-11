"""Loads the network snapshot the agents reason over.

In production this module is the seam to SAP ECC, S/4HANA, APO and plant/lab
systems: replace `load_network` with adapters that read through SAP's interfaces.
The agents never write back to these systems; they only emit proposals.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

DEFAULT_DATA = Path(__file__).resolve().parent.parent / "data" / "sample_network.json"


@dataclass
class Network:
    raw: dict[str, Any]

    # -- basic accessors -------------------------------------------------
    @property
    def as_of(self) -> date:
        return date.fromisoformat(self.raw["as_of"])

    @property
    def economics(self) -> dict[str, float]:
        return self.raw["economics"]

    @property
    def rules(self) -> dict[str, Any]:
        return self.raw["rules"]

    @property
    def events(self) -> list[dict[str, Any]]:
        return self.raw.get("overnight_events", [])

    def region_of(self, site_id: str) -> str:
        for group in ("milk_plants", "stores", "pack_plants"):
            for site in self.raw[group]:
                if site["id"] == site_id:
                    return site["region"]
        raise KeyError(site_id)

    def island(self, region: str) -> str:
        return self.raw["regions"][region]["island"]

    def tanker_km(self, a: str, b: str) -> float | None:
        km = self.raw["tanker_km"]
        return km.get(f"{a}-{b}", km.get(f"{b}-{a}"))

    def pack_plant(self, pid: str) -> dict[str, Any]:
        return next(p for p in self.raw["pack_plants"] if p["id"] == pid)

    def order(self, oid: str) -> dict[str, Any]:
        for o in self.raw["orders"]:
            if o["id"] == oid:
                return o
        raise KeyError(f"Unknown order {oid}")

    def lane(self, pack_plant: str, port: str) -> dict[str, Any] | None:
        return next(
            (l for l in self.raw["lanes"] if l["from"] == pack_plant and l["port"] == port),
            None,
        )

    def changed_orders(self) -> dict[str, dict[str, Any]]:
        return {e["order"]: e for e in self.events if e["type"] == "order_change"}

    def data_mismatches(self) -> list[dict[str, Any]]:
        return [e for e in self.events if e["type"] == "data_mismatch"]

    def region_volume_pct(self, region: str) -> float:
        return sum(
            e["pct"] for e in self.events
            if e["type"] == "milk_volume_change" and e["region"] == region
        )

    def downtime_hours(self, plant: str) -> float:
        return sum(
            e["hours"] for e in self.events
            if e["type"] == "plant_downtime" and e["plant"] == plant
        )

    def copy(self) -> "Network":
        return Network(copy.deepcopy(self.raw))


def load_network(path: str | Path | None = None) -> Network:
    data = json.loads(Path(path or DEFAULT_DATA).read_text())
    net = Network(data)
    # Apply overnight order changes so engines see the current order book.
    for oid, ev in net.changed_orders().items():
        net.order(oid)[ev["field"]] = ev["new"]
    return net
