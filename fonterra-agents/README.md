# S&OE Wave-1 agents: 04 Pack-Plant Nomination and 01 Control Tower & Daily Re-plan

Two working agents from the proposal *From fragmented planning to an orchestrated supply chain* (Draft, 29 Nov 2026). Both are Wave 1, and the proposal names them as two of its three lead projects:

| # | Agent | What it does | Fixes |
|---|---|---|---|
| 04 | **Pack-Plant Nomination Agent** | Assigns every sales order to a pack plant across ECC and S/4, with the reason why. It works through the exceptions and hands what it can't settle to the Control Tower. | P1 · P2 |
| 01 | **Control Tower & Daily Re-plan Agent** | Turns the overnight changes into a draft re-plan. It ranks every risk by NZ$ at stake, routes each one (low: log, medium: planner, high: S&OE lead) and hosts the other agents' alerts. | P3 |

> **All data in `data/sample_network.json` is synthetic.** Site codes, volumes, costs and orders are invented for demos and tests. The economics, such as milk value per kl and overflow cost per tonne, are placeholders until each KPI is measured, as the proposal requires.

## How it is built

```
            overnight events, orders, stock, stores (SAP ECC / S/4 / plant systems: read only)
                                         │
                            fonterra_agents/network.py  ← swap for real SAP adapters
                 ┌───────────────────────┴────────────────────────┐
   nomination.py (engine)                               control_tower.py (engine) + risk.py
   FEFO, shelf life, capacity, cut-off,                 plant capacity vs intake, milk re-allocation,
   freight, cross-ERP cost                              days-to-full, risk register (NZ$ × likelihood)
                 │                                                 │
   agents/pack_plant_nomination.py  ── alerts.jsonl ──▶  agents/control_tower_replan.py
   Claude works the exceptions                          Claude drafts the re-plan and the S&OE note
                 └──────────────── decisions.jsonl (pending → approved/rejected) ────────────────┘
```

* **Deterministic engines do the arithmetic. Claude does the judgement.** The engines compute every cost, capacity and date, and Claude reads them through tools and can't make up numbers. Proposals that break a rule (for example, a split that misses the vessel cut-off) are rejected by the engine and sent back to Claude as errors.
* **People approve until the agents earn trust.** Every nomination and re-plan action goes into `decisions.jsonl` as `pending`. Nothing is written to SAP. High-band actions are marked as escalations to the S&OE lead. Low-band signals are logged with no alert.
* **Every decision is logged with its reason.** The decision log, the alert bus and a full tool-call transcript per agent (`transcript_04.json`, `transcript_01.json`) give the audit trail the proposal asks for.
* **Claude API.** A manual tool-use loop (`fonterra_agents/llm.py`) runs on `claude-opus-5-5` with adaptive thinking, `effort: high`, strict tool schemas, prompt caching and server-side refusal fallbacks (`fallbacks: "default"`). You can override the model and effort with `FONTERRA_AGENTS_MODEL` / `FONTERRA_AGENTS_EFFORT`.

### Agent 04 tools
`list_nominations`, `get_order_options`, `propose_clear_cut_nominations`, `propose_nomination` (single plant or split; the engine re-checks it), `raise_exception` (sent to the Control Tower).

### Agent 01 tools
`get_overnight_changes`, `get_network_status` (with the draft milk re-allocation), `get_storage_outlook`, `get_agent_alerts`, `get_risk_register`, `score_additional_risk`, `publish_replan` (refused unless every medium or high signal has an owner and an action).

## Run it

```bash
cd fonterra-agents
pip install -e ".[dev]"

# Engines only, no API call:
python -m fonterra_agents run-day --offline --fresh

# With Claude (needs credentials):
ant auth login        # or: export ANTHROPIC_API_KEY=...
python -m fonterra_agents run-day --fresh       # 04 first, then 01 (which reads 04's alerts)
python -m fonterra_agents nominate | replan     # one agent

# Approvals
python -m fonterra_agents pending
python -m fonterra_agents approve DEC-1a2b3c4d --by "Order fulfilment planner"
python -m fonterra_agents reject  DEC-5e6f7a8b --by "S&OE lead" --note "Hold for customer call"

python -m pytest -q
```

Outputs go to `runs/<as_of>/`: `nominations_summary.md`, `daily_replan.md`, `note_to_soe_lead.md`, `decisions.jsonl`, `alerts.jsonl` and the transcripts.

## What the sample day shows (offline engine results)

* **04:** 6 of 9 orders are nominated automatically with reasons, including FEFO shipping of aged WMP and SMP, and cross-ERP orders flagged for stock transfer. 3 are exceptions:
  * ORD-1004 butter: only 35 of 60 t is still within shelf life in Taranaki, and Southland can't reach New Plymouth before the cut-off.
  * ORD-1007: quantity doubled overnight by email.
  * ORD-1005: the WMP 1T material has a different net weight in ECC and S/4.
* **01:** MP-WKO-B is down 12 h, leaving 3,232 kl of milk with nowhere to go. The draft moves 2,062 kl to three plants for about NZ$40k in tanker cost, and 1,170 kl is left for the S&OE lead to decide. STR-TAR-1 is full in 2.4 days. The data mismatch goes to project 07, the order change to 04 and storage to 05.

## Web app (deployed)

`web/` is the same two agents as a browser app, published as a claude.ai artifact: **https://claude.ai/artifact/LJNAJRqQAwxPbvrxwnESGb** (private to the owner until shared from its Share menu).

* `web/engine.js` is a JavaScript port of the engines. `node tests/engine_parity.mjs <(python3 -m fonterra_agents.export_reference)` checks that it gives the same results as the Python.
* Claude runs on the viewer's own Claude account through the artifact's `sample` capability, with the same tools and validation as the Python agents. The first run asks the viewer for permission. Without Claude, the page runs in engine-only mode.
* Decisions, alerts and runs go to the artifact's shared database under `days/<as_of>/`, so everyone with the link sees the same approval queue, with who decided what and when.
* `web/network.json` is the snapshot the app reads. Replace it to run on other data.

## Explaining it to others

* [`docs/SOE_Planning_Agents_Explainer.pdf`](docs/SOE_Planning_Agents_Explainer.pdf): a two-page explainer in plain words.
* Slide deck: **https://claude.ai/artifact/36LFWMNPhLZaQJTeLZDrZV** (8 slides, with speaker notes; private to the owner until shared from its Share menu).
* Walkthrough of one planning morning: **https://claude.ai/artifact/XrAJp9J6VsH6EtGT6R1QK1** (same sharing rule).

## Going to real data
1. Replace `load_network` with adapters that read from SAP ECC, S/4 and APO through SAP's interfaces, plus the milk-call inputs, keeping the same shape as `sample_network.json`.
2. Move the `rules` block into the Planning Rulebook (project 08) when it exists.
3. Measure the `economics` placeholders and the risk thresholds against real KPIs, then tune `risk_bands_nzd`.
4. Only allow auto-approval for decision types whose approval history earns it. Today every decision needs a person.
