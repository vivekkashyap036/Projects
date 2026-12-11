"""Project 04 - Pack-Plant Nomination Agent.

Assigns every open sales order to the right pack plant across ECC and S/4,
with the reason why. The deterministic engine handles the clear-cut orders;
Claude works the exceptions (no feasible plant, close calls, orders changed
overnight, master-data mismatches), proposes splits or alternatives where the
rules allow, and hands anything it cannot settle to the Control Tower.

Every nomination is written to the decision log as *pending*: a planner
approves it before anything is keyed into SAP.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from ..llm import AgentResult, ToolInputError, ToolRegistry, run_agent
from ..network import Network
from ..nomination import NominationEngine
from ..runstore import RunStore

AGENT = "04-pack-plant-nomination"

SYSTEM = """You are the Pack-Plant Nomination Agent in Fonterra's S&OE planning programme.

Your job each day is to nominate a pack plant for every open sales order, across both ERPs (SAP ECC and S/4HANA run side by side during the Pūnaha transition), and to give the reason for each choice in a sentence a planner can check.

How you work:
- A deterministic engine scores every candidate plant on land freight, cross-ERP handling and shelf life (aged stock ships first), and checks capability, stock, packing capacity and the vessel cut-off. Trust its numbers; do not invent costs, stock or capacities.
- Clear-cut orders: confirm them in bulk with propose_clear_cut_nominations.
- Exceptions: look at each one with get_order_options. Where the rules allow a fix (for example a split across plants, or the engine's best plant once you have checked the flagged issue does not change the answer), propose it with propose_nomination and say why. Where they do not, or where the issue needs a person (a customer change, a data mismatch, a cut-off that cannot be met), raise_exception with a concrete recommended action for the planner, and do not nominate.
- You only propose. SAP stays the system of record and a planner approves every nomination before it is keyed in.

When you have handled every order, reply with a short summary for the planner: how many orders were nominated automatically, which you proposed after review and why, and which you escalated and what you need from them. Use plain language and NZ$ figures; no preamble."""


def build_tools(net: Network, store: RunStore) -> tuple[ToolRegistry, NominationEngine]:
    engine = NominationEngine(net)
    engine.run()
    tools = ToolRegistry()
    proposed: dict[str, str] = {}

    def _summary(nom) -> dict[str, Any]:
        return {"order": nom.order_id, "status": nom.status, "engine_pick": nom.pack_plant,
                "issues": nom.issues, "reason": nom.reason, "already_proposed": nom.order_id in proposed}

    @tools.add("list_nominations", "Engine results for every open order: clear-cut or exception, the engine's pick, issues and reason.")
    def list_nominations():
        noms = list(engine.results.values())
        return {
            "as_of": net.as_of.isoformat(),
            "clear": sum(n.status == "clear" for n in noms),
            "exceptions": sum(n.status == "exception" for n in noms),
            "orders": [_summary(n) for n in noms],
        }

    @tools.add(
        "get_order_options",
        "Full detail for one order: the order, every candidate pack plant with feasibility, blockers, net cost, "
        "lots it would draw (FEFO) and cross-ERP flag, plus stock and packing capacity still unreserved.",
        {"order_id": {"type": "string", "description": "Order id, e.g. ORD-1004"}},
    )
    def get_order_options(order_id: str):
        nom = engine.results.get(order_id)
        if nom is None:
            raise ToolInputError(f"unknown order {order_id}")
        return {
            "order": net.order(order_id),
            "engine": _summary(nom),
            "candidates": [asdict(c) for c in nom.candidates if not any(b.startswith(("cannot pack", "no lane")) for b in c.blockers)],
            "not_capable_or_no_lane": [c.pack_plant for c in nom.candidates if any(b.startswith(("cannot pack", "no lane")) for b in c.blockers)],
            "capacity_left_t": engine.capacity_left,
        }

    @tools.add("propose_clear_cut_nominations", "Record the engine's pick for every clear-cut order as a pending nomination for planner approval.")
    def propose_clear_cut_nominations():
        out = []
        for nom in engine.results.values():
            if nom.status != "clear" or nom.order_id in proposed:
                continue
            rec = store.propose(AGENT, "pack_plant_nomination", nom.order_id,
                                {"allocations": nom.allocations, "mode": "engine_clear_cut"}, nom.reason)
            proposed[nom.order_id] = rec["id"]
            out.append({"order": nom.order_id, "pack_plant": nom.pack_plant, "decision_id": rec["id"]})
        return {"proposed": out}

    @tools.add(
        "propose_nomination",
        "Propose a nomination for an exception order after review. Give one allocation for a single plant or several "
        "for a split; quantities must add up to the order. The engine re-checks feasibility and rejects it if any part fails.",
        {
            "order_id": {"type": "string"},
            "allocations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"pack_plant": {"type": "string"}, "qty_t": {"type": "number"}},
                    "required": ["pack_plant", "qty_t"],
                    "additionalProperties": False,
                },
            },
            "reason": {"type": "string", "description": "One or two sentences a planner can check."},
        },
    )
    def propose_nomination(order_id: str, allocations: list[dict[str, Any]], reason: str):
        if order_id in proposed:
            raise ToolInputError(f"{order_id} already has a pending nomination {proposed[order_id]}")
        if order_id not in engine.results:
            raise ToolInputError(f"unknown order {order_id}")
        before = engine.results[order_id].allocations
        engine.release(order_id)
        ok, problems, allocs, cost = engine.check_split(order_id, allocations)
        if not ok:
            engine.commit(order_id, before)  # put the engine's reservation back
            raise ToolInputError("not feasible: " + "; ".join(problems))
        engine.commit(order_id, allocs)
        rec = store.propose(AGENT, "pack_plant_nomination", order_id,
                            {"allocations": allocs, "net_cost_nzd": round(cost), "mode": "agent_reviewed",
                             "engine_issues": engine.results[order_id].issues}, reason)
        proposed[order_id] = rec["id"]
        return {"decision_id": rec["id"], "net_cost_nzd": round(cost), "status": "pending planner approval"}

    @tools.add(
        "raise_exception",
        "Send an order the agent cannot settle to the Control Tower and the planner, with a concrete recommended action.",
        {
            "order_id": {"type": "string"},
            "severity": {"type": "string", "enum": ["low", "medium", "high"]},
            "issue": {"type": "string"},
            "recommended_action": {"type": "string"},
            "nzd_at_stake": {"type": "number", "description": "Best estimate of NZ$ at stake if nothing is done."},
        },
    )
    def raise_exception(order_id: str, severity: str, issue: str, recommended_action: str, nzd_at_stake: float):
        order = net.order(order_id)
        alert = store.post_alert(AGENT, {
            "subject": order_id, "severity": severity, "issue": issue,
            "recommended_action": recommended_action, "nzd_at_stake": nzd_at_stake,
            "vessel_cutoff": order["vessel_cutoff"], "route_to": "01",
        })
        return {"alert_id": alert["id"], "routed_to": "Control Tower (01)"}

    return tools, engine


TASK = "Run today's pack-plant nominations for all open orders (as of {as_of}). Start with list_nominations."


def run(net: Network, store: RunStore, client: Any = None, **kw: Any) -> AgentResult:
    tools, _ = build_tools(net, store)
    result = run_agent(system=SYSTEM, task=TASK.format(as_of=net.as_of), tools=tools, client=client,
                       transcript_path=store.root / "transcript_04.json", **kw)
    (store.root / "nominations_summary.md").write_text(f"# Pack-plant nominations, {net.as_of}\n\n{result.text}\n")
    return result


def run_offline(net: Network, store: RunStore) -> str:
    """Engine only, no Claude: clear-cut orders are proposed, every exception goes to the planner."""
    tools, engine = build_tools(net, store)
    tools.call("propose_clear_cut_nominations", {})
    lines = [f"# Pack-plant nominations, {net.as_of} (offline: engine only)", ""]
    econ = net.economics
    for nom in engine.results.values():
        order = net.order(nom.order_id)
        if nom.status == "clear":
            lines.append(f"- **{nom.order_id} -> {nom.pack_plant}** (pending approval). {nom.reason}")
        else:
            tools.call("raise_exception", {
                "order_id": nom.order_id, "severity": "medium", "issue": "; ".join(nom.issues),
                "recommended_action": "Planner to review the candidate plants and decide.",
                # Placeholder until baselined: share of order value lost if it ships late or short.
                "nzd_at_stake": order["qty_t"] * econ["indicative_product_value_nzd_per_t"] * econ["late_order_cost_share"],
            })
            lines.append(f"- **{nom.order_id}: exception** - {'; '.join(nom.issues)}")
    text = "\n".join(lines) + "\n"
    (store.root / "nominations_summary.md").write_text(text)
    return text
