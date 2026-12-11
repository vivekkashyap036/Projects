import json

import pytest

from fonterra_agents.agents import control_tower_replan, pack_plant_nomination
from fonterra_agents.llm import AgentError

from .conftest import FakeClient, text, tool_use


def test_nomination_agent_loop(net, store):
    client = FakeClient([
        ([text("Checking."), tool_use(1, "list_nominations", {})], "tool_use"),
        ([tool_use(2, "propose_clear_cut_nominations", {}),
          tool_use(3, "get_order_options", {"order_id": "ORD-1007"})], "tool_use"),
        # An infeasible split is rejected by the engine and reported back as an error.
        ([tool_use(4, "propose_nomination", {"order_id": "ORD-1004", "reason": "split",
                                              "allocations": [{"pack_plant": "PP-TAR-1", "qty_t": 35},
                                                              {"pack_plant": "PP-STH-1", "qty_t": 25}]})], "tool_use"),
        ([tool_use(5, "raise_exception", {"order_id": "ORD-1004", "severity": "high", "issue": "25 t short",
                                           "recommended_action": "Ship 35 t, ask customer to move 25 t to next vessel",
                                           "nzd_at_stake": 100000}),
          tool_use(6, "propose_nomination", {"order_id": "ORD-1007", "reason": "Quantity confirmed by email",
                                              "allocations": [{"pack_plant": "PP-WKO-B", "qty_t": 80}]})], "tool_use"),
        ([text("6 nominated automatically, 1 after review, 1 escalated.")], "end_turn"),
    ])
    result = pack_plant_nomination.run(net, store, client=client)
    assert result.text.startswith("6 nominated")
    errors = [c for c in result.transcript if c["is_error"]]
    assert len(errors) == 1 and "after cut-off" in errors[0]["output"]
    pending = {d["subject"] for d in store.pending()}
    assert {"ORD-1002", "ORD-1007"} <= pending and "ORD-1004" not in pending
    assert store.alerts()[0]["subject"] == "ORD-1004"
    # Requests carry the documented settings; parallel tool results go back in one message.
    req = client.requests[-1]
    assert req["model"] == "claude-opus-5-5" and req["fallbacks"] == "default"
    assert all(t["strict"] and t["input_schema"]["additionalProperties"] is False for t in req["tools"])
    # (the loop appends the final assistant turn to the same list after this request was sent)
    assert [b["tool_use_id"] for b in req["messages"][-2]["content"]] == ["tu_5", "tu_6"]
    assert json.loads((store.root / "transcript_04.json").read_text())["turns"] == 5


def test_control_tower_reads_alerts_and_requires_actions(net, store):
    store.post_alert("04-pack-plant-nomination", {"subject": "ORD-1004", "severity": "high", "issue": "25 t short",
                                                  "recommended_action": "Move to next vessel", "nzd_at_stake": 600000,
                                                  "vessel_cutoff": "2026-12-14", "route_to": "01"})
    tools = control_tower_replan.build_tools(net, store)
    reg = json.loads(tools.call("get_risk_register", {})[0])["signals"]
    alert = next(s for s in reg if s["id"].startswith("ALERT-"))
    assert alert["band"] == "high"

    # Publishing without covering every medium/high signal is refused.
    out, err = tools.call("publish_replan", {"headline": "h", "briefing_markdown": "b",
                                             "actions": [{"signal_id": "MILK-MP-WKO-B", "action": "a", "owner": "o"}]})
    assert err and "without an action" in out

    actions = [{"signal_id": s["id"], "action": "do it", "owner": "Control Tower planner"} for s in reg if s["band"] != "low"]
    out, err = tools.call("publish_replan", {"headline": "h", "briefing_markdown": "b", "actions": actions})
    assert not err
    kinds = {d["subject"]: d["kind"] for d in store.decisions().values()}
    assert kinds["MILK-MP-WKO-B"] == "escalation" and kinds["SUPPLY-EVT-04"] == "monitor"
    assert all(d["status"] == "logged" for d in store.decisions().values() if d["kind"] == "monitor")
    # Only once per day.
    assert tools.call("publish_replan", {"headline": "h", "briefing_markdown": "b", "actions": actions})[1]


def test_score_additional_risk(net, store):
    tools = control_tower_replan.build_tools(net, store)
    out, err = tools.call("score_additional_risk", {
        "id": "COMBO", "title": "Waikato milk surplus plus TAR store full", "nzd_at_stake": 300000,
        "likelihood": 0.6, "days_left": 1, "reasons": ["a", "b", "c", "d"], "route_to": "01"})
    assert not err
    scored = json.loads(out)
    assert scored["band"] == "high" and scored["expected_loss_nzd"] == 180000 and len(scored["reasons"]) == 3
    ids = [s["id"] for s in json.loads(tools.call("get_risk_register", {})[0])["signals"]]
    assert "COMBO" in ids


def test_refusal_raises(net, store):
    client = FakeClient([([], "refusal")])
    with pytest.raises(AgentError):
        pack_plant_nomination.run(net, store, client=client)


def test_approval_flow(store):
    rec = store.propose("x", "k", "S", {}, "r")
    store.decide(rec["id"], True, "S&OE lead")
    assert store.decisions()[rec["id"]]["status"] == "approved"
    with pytest.raises(ValueError):
        store.decide(rec["id"], False, "S&OE lead")


def test_offline_day(net, store):
    pack_plant_nomination.run_offline(net, store)
    md = control_tower_replan.run_offline(net, store)
    assert "DRAFT" in md and (store.root / "nominations_summary.md").exists()
