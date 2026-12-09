"""Project 01 - Control Tower & Daily Re-plan Agent.

Replaces the overnight scramble of the 100+ person daily milk call: it reads
the overnight changes, checks whether today's plan can still run, drafts the
re-plan (milk moves between plants, store transfers, order follow-ups), ranks
every risk by NZ$ at stake and routes it:

    low    -> monitor and log, no alert
    medium -> a planner reviews the fix in the Control Tower
    high   -> escalate to the S&OE lead the same day

It also hosts the alerts raised by the other agents (here, Pack-Plant
Nomination). The re-plan is a draft: each action is logged as pending until a
planner or the S&OE lead approves it.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from typing import Any

from ..control_tower import ControlTowerEngine
from ..llm import AgentResult, ToolInputError, ToolRegistry, run_agent
from ..network import Network
from ..risk import ROUTING, RiskSignal, score
from ..runstore import RunStore

AGENT = "01-control-tower"

SYSTEM = """You are the Control Tower & Daily Re-plan Agent in Fonterra's S&OE planning programme.

Each morning you turn the overnight changes (plant downtime, milk volume and composition shifts, store levels, order changes, data issues) into a draft re-plan that a planner can approve in minutes, instead of a 100+ person call.

How you work:
- Start from the facts: get_overnight_changes, get_network_status (with the engine's draft milk re-allocation), get_storage_outlook and get_agent_alerts (exceptions raised by the other agents, such as Pack-Plant Nomination).
- get_risk_register gives every signal scored by NZ$ at stake x likelihood, with days left to act, top reasons and the project that can fix it. Use the engine's numbers; never invent volumes, capacities or costs. If you spot a risk the register misses (for example, a combination of signals), score it with score_additional_risk using numbers from the tools, and say how you estimated them.
- Draft the re-plan: for each medium or high signal, one concrete action with an owner (a role, such as "Waikato site planner" or "S&OE lead", not a person's name) and the signal it addresses. Low signals are logged, not actioned. Where the engine's fix leaves a gap (for example, milk with no plant), say so plainly and give the options a planner would weigh; do not pretend the gap is closed.
- Publish once with publish_replan. Everything you publish is a draft awaiting approval; SAP stays the system of record.

Your final reply is a short note to the S&OE lead: what changed overnight, what is at stake, what needs their decision today. Plain language, NZ$ figures, no preamble."""


def build_tools(net: Network, store: RunStore) -> ToolRegistry:
    engine = ControlTowerEngine(net)
    tools = ToolRegistry()
    extra: list[RiskSignal] = []
    published: dict[str, Any] = {}

    def register() -> list[RiskSignal]:
        # Alerts from other agents join the register as signals.
        from_agents = []
        for a in store.alerts():
            if a.get("route_to") != "01":
                continue
            sev_likelihood = {"low": 0.2, "medium": 0.5, "high": 0.8}[a.get("severity", "medium")]
            from_agents.append(RiskSignal(
                id=f"ALERT-{a['id']}", title=f"{a['source']}: {a['subject']} - {a['issue'][:80]}",
                nzd_at_stake=float(a.get("nzd_at_stake") or 0), likelihood=sev_likelihood,
                days_left=float((date.fromisoformat(a["vessel_cutoff"]) - net.as_of).days) if a.get("vessel_cutoff") else 3.0,
                reasons=[a["issue"], f"Recommended: {a['recommended_action']}"], route_to="04", source=a["source"],
            ))
        return engine.risk_register(extra=from_agents + [RiskSignal(**asdict(s)) for s in extra])

    @tools.add("get_overnight_changes", "Every overnight event: plant downtime, milk volume and composition changes, order changes and data mismatches.")
    def get_overnight_changes():
        return {"as_of": net.as_of.isoformat(), "events": net.events}

    @tools.add("get_network_status", "Each milk plant's effective capacity after downtime vs expected intake, and the engine's draft milk re-allocation (moves, tanker cost, milk left unplaced).")
    def get_network_status():
        return {
            "plants": [{**asdict(s), "balance_kl": round(s.balance_kl)} for s in engine.network_status()],
            "draft_reallocation": engine.milk_reallocation(),
            "note": "balance_kl > 0 is surplus milk the plant cannot process today; < 0 is headroom.",
        }

    @tools.add("get_storage_outlook", "Store fill, days until full, projected overflow over the horizon and a suggested transfer.",
               {"horizon_days": {"type": "integer", "description": "Days to look ahead, 1-28"}})
    def get_storage_outlook(horizon_days: int):
        if not 1 <= horizon_days <= 28:
            raise ToolInputError("horizon_days must be 1-28")
        return engine.storage(horizon_days)

    @tools.add("get_agent_alerts", "Open alerts raised by the other project agents for the Control Tower.")
    def get_agent_alerts():
        return store.alerts()

    @tools.add("get_risk_register", "Every signal scored and ranked: band, expected loss, NZ$ at stake, likelihood, days left, cents/kgMS equivalent, top reasons and which project fixes it.")
    def get_risk_register():
        return {"routing": ROUTING, "signals": [s.to_dict() for s in register()]}

    @tools.add(
        "score_additional_risk",
        "Score a risk the register does not have yet and add it. Use numbers taken from the other tools.",
        {
            "id": {"type": "string", "description": "Short unique id, e.g. COMBO-WKO-STORE"},
            "title": {"type": "string"},
            "nzd_at_stake": {"type": "number"},
            "likelihood": {"type": "number", "description": "0 to 1"},
            "days_left": {"type": "number"},
            "reasons": {"type": "array", "items": {"type": "string"}, "description": "Top three reasons, including how NZ$ was estimated"},
            "route_to": {"type": "string", "enum": ["01", "02", "03", "04", "05", "06", "07", "08", "09", "10"]},
        },
    )
    def score_additional_risk(id: str, title: str, nzd_at_stake: float, likelihood: float, days_left: float,
                              reasons: list[str], route_to: str):
        if any(s.id == id for s in register()):
            raise ToolInputError(f"signal {id} already exists")
        sig = RiskSignal(id=id, title=title, nzd_at_stake=nzd_at_stake, likelihood=likelihood,
                         days_left=days_left, reasons=reasons, route_to=route_to, source=AGENT)
        scored = score(RiskSignal(**asdict(sig)), net.rules, net.economics)
        extra.append(sig)
        return scored.to_dict()

    @tools.add(
        "publish_replan",
        "Publish today's draft re-plan once. Each action is logged as pending approval; high-band actions are escalated to the S&OE lead.",
        {
            "headline": {"type": "string", "description": "One line: the state of the network this morning."},
            "briefing_markdown": {"type": "string", "description": "The re-plan briefing for planners, in Markdown."},
            "actions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "signal_id": {"type": "string"},
                        "action": {"type": "string"},
                        "owner": {"type": "string", "description": "A role, not a person's name"},
                    },
                    "required": ["signal_id", "action", "owner"],
                    "additionalProperties": False,
                },
            },
        },
    )
    def publish_replan(headline: str, briefing_markdown: str, actions: list[dict[str, str]]):
        if published:
            raise ToolInputError("today's re-plan is already published")
        signals = {s.id: s for s in register()}
        unknown = [a["signal_id"] for a in actions if a["signal_id"] not in signals]
        if unknown:
            raise ToolInputError(f"unknown signal ids: {unknown}. Use ids from get_risk_register.")
        uncovered = [s.id for s in signals.values() if s.band != "low" and s.id not in {a["signal_id"] for a in actions}]
        if uncovered:
            raise ToolInputError(f"medium/high signals without an action: {uncovered}")
        ids = []
        for a in actions:
            sig = signals[a["signal_id"]]
            kind = "escalation" if sig.band == "high" else "replan_action"
            rec = store.propose(AGENT, kind, sig.id,
                                {"action": a["action"], "owner": a["owner"], "band": sig.band,
                                 "expected_loss_nzd": round(sig.expected_loss_nzd), "route": ROUTING[sig.band]},
                                a["action"])
            ids.append({"signal": sig.id, "band": sig.band, "decision_id": rec["id"]})
        for sig in signals.values():
            if sig.band == "low":
                store.propose(AGENT, "monitor", sig.id, {"band": "low", "route": ROUTING["low"]}, sig.title, status="logged")
        path = store.root / "daily_replan.md"
        path.write_text(f"# Daily re-plan, {net.as_of} (DRAFT, pending approval)\n\n**{headline}**\n\n{briefing_markdown}\n")
        published.update(path=str(path), actions=ids)
        return {"published": str(path), "actions": ids}

    return tools


TASK = "Prepare today's re-plan from the overnight changes (as of {as_of})."


def run(net: Network, store: RunStore, client: Any = None, **kw: Any) -> AgentResult:
    tools = build_tools(net, store)
    result = run_agent(system=SYSTEM, task=TASK.format(as_of=net.as_of), tools=tools, client=client,
                       transcript_path=store.root / "transcript_01.json", **kw)
    (store.root / "note_to_soe_lead.md").write_text(f"# Note to the S&OE lead, {net.as_of}\n\n{result.text}\n")
    return result


def run_offline(net: Network, store: RunStore) -> str:
    """Engine only, no Claude: publishes the engine's register as the draft re-plan."""
    tools = build_tools(net, store)
    reg = tools.tools["get_risk_register"].fn()["signals"]
    owner = {"01": "Control Tower planner", "03": "Milk supply planner", "04": "Order fulfilment planner",
             "05": "Inventory planner", "07": "Master data team"}
    actions, lines = [], []
    for s in reg:
        lines.append(f"| {s['band']} | {s['title']} | NZ${s['expected_loss_nzd']:,} | {s['days_left']} | {s['route_to']} | {'; '.join(s['reasons'])} |")
        if s["band"] != "low":
            actions.append({"signal_id": s["id"], "owner": owner.get(s["route_to"], "S&OE lead"),
                            "action": s["reasons"][-1]})
    md = ("| Band | Signal | Expected loss | Days left | Fix in | Reasons |\n|---|---|---|---|---|---|\n" + "\n".join(lines))
    tools.call("publish_replan", {"headline": f"{sum(s['band'] == 'high' for s in reg)} high-risk signals overnight (engine only, offline)",
                                  "briefing_markdown": md, "actions": actions})
    return (store.root / "daily_replan.md").read_text()
