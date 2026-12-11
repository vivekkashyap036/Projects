"""Command line entry point.

    python -m fonterra_agents run-day            # 04 then 01, with Claude
    python -m fonterra_agents run-day --offline  # engines only, no API call
    python -m fonterra_agents nominate | replan  # one agent
    python -m fonterra_agents pending            # what is waiting for approval
    python -m fonterra_agents approve DEC-xxxx --by "Waikato site planner"
    python -m fonterra_agents reject  DEC-xxxx --by "S&OE lead" --note "..."
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .agents import control_tower_replan, pack_plant_nomination
from .network import load_network
from .runstore import RunStore


def _store(args, net) -> RunStore:
    root = Path(args.runs_dir) / net.as_of.isoformat()
    if getattr(args, "fresh", False):
        for f in root.glob("*"):
            f.unlink()
    store = RunStore(root)
    return store


def _run_agent(module, net, store, offline: bool, model: str | None) -> None:
    if offline:
        print(module.run_offline(net, store))
        return
    kw = {"model": model} if model else {}
    result = module.run(net, store, **kw)
    print(result.text)
    print(f"\n[{module.AGENT}: {result.turns} turns, {len(result.transcript)} tool calls, usage {result.usage}]")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="fonterra_agents", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data", help="Network snapshot JSON (default: bundled synthetic sample)")
    p.add_argument("--runs-dir", default="runs", help="Where decision logs, alerts and reports are written")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("run-day", "nominate", "replan"):
        sp = sub.add_parser(name)
        sp.add_argument("--offline", action="store_true", help="Engines only; no Claude API call")
        sp.add_argument("--fresh", action="store_true", help="Clear today's run folder first")
        sp.add_argument("--model", help="Override the Claude model id")
    sub.add_parser("pending")
    for name in ("approve", "reject"):
        sp = sub.add_parser(name)
        sp.add_argument("decision_id")
        sp.add_argument("--by", required=True, help="Role of the person deciding")
        sp.add_argument("--note", default="")
    args = p.parse_args(argv)

    net = load_network(args.data)
    store = _store(args, net)

    if args.cmd in ("run-day", "nominate"):
        print("== 04 Pack-Plant Nomination Agent ==")
        _run_agent(pack_plant_nomination, net, store, args.offline, args.model)
    if args.cmd in ("run-day", "replan"):
        print("\n== 01 Control Tower & Daily Re-plan Agent ==")
        _run_agent(control_tower_replan, net, store, args.offline, args.model)
    if args.cmd in ("run-day", "nominate", "replan"):
        print(f"\nOutputs in {store.root}/  ({len(store.pending())} decisions pending approval)")
    elif args.cmd == "pending":
        for d in store.pending():
            print(f"{d['id']}  {d['agent']:<26} {d['kind']:<22} {d['subject']:<18} {d['reason'][:90]}")
    else:
        rec = store.decide(args.decision_id, args.cmd == "approve", args.by, args.note)
        print(f"{rec['id']} {rec['status']} by {rec['by']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
