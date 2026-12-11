from fonterra_agents.control_tower import ControlTowerEngine
from fonterra_agents.risk import RiskSignal, score


def test_downtime_creates_surplus_and_reallocation(net):
    eng = ControlTowerEngine(net)
    wkob = next(s for s in eng.network_status() if s.id == "MP-WKO-B")
    assert wkob.effective_capacity_kl == 3500
    plan = eng.milk_reallocation()
    assert all(m["from"] == "MP-WKO-B" for m in plan["moves"])
    # Moves stay on the North Island and never exceed receiving headroom.
    assert {m["to"] for m in plan["moves"]} <= {"MP-WKO-A", "MP-TAR-1", "MP-NTH-1"}
    assert plan["total_moved_kl"] + plan["unplaced"][0]["kl"] == round(wkob.balance_kl)


def test_storage_projection(net):
    st = {s["id"]: s for s in ControlTowerEngine(net).storage(7)}
    assert st["STR-TAR-1"]["days_to_full"] == 2.4
    assert st["STR-TAR-1"]["suggested_transfer"]["to"] == "STR-WKO-1"
    assert st["STR-CAN-1"]["days_to_full"] is None


def test_register_is_ranked_and_routed(net):
    reg = ControlTowerEngine(net).risk_register()
    assert reg[0].id == "MILK-MP-WKO-B" and reg[0].band == "high"
    bands = [s.band for s in reg]
    assert bands == sorted(bands, key=["high", "medium", "low"].index)
    routes = {s.id: s.route_to for s in reg}
    assert routes["STORE-STR-TAR-1"] == "05" and routes["DATA-EVT-06"] == "07" and routes["ORDER-ORD-1007"] == "04"
    assert all(len(s.reasons) <= 3 for s in reg)


def test_risk_bands(net):
    def band(at_stake, likelihood, days):
        return score(RiskSignal("x", "x", at_stake, likelihood, days, [], "01"), net.rules, net.economics).band
    assert band(1_000_000, 0.5, 5) == "high"
    assert band(100_000, 0.5, 5) == "medium"
    assert band(60_000, 0.5, 1) == "high"  # urgent and material
    assert band(10_000, 0.5, 0.5) == "low"
