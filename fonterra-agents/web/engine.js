// JavaScript port of fonterra_agents/{nomination,control_tower,risk}.py for the web app.
// Kept line-for-line close to the Python so results match (tests/engine_parity.mjs checks this).
(function (root) {
  const DAY = 864e5;
  const days = (a, b) => Math.round((Date.parse(b) - Date.parse(a)) / DAY);
  const addDays = (iso, n) => new Date(Date.parse(iso) + n * DAY).toISOString().slice(0, 10);
  const nzd = v => (v < 0 ? '-NZ$' : 'NZ$') + Math.abs(Math.round(v)).toLocaleString('en-NZ');
  const r1 = v => Math.round(v * 10) / 10;

  function prepare(raw) {
    const net = JSON.parse(JSON.stringify(raw));
    for (const e of net.overnight_events || []) if (e.type === 'order_change') {
      const o = net.orders.find(o => o.id === e.order); if (o) o[e.field] = e.new;
    }
    return net;
  }
  const changedOrders = net => Object.fromEntries((net.overnight_events || []).filter(e => e.type === 'order_change').map(e => [e.order, e]));
  const mismatches = net => (net.overnight_events || []).filter(e => e.type === 'data_mismatch');
  const order = (net, id) => { const o = net.orders.find(o => o.id === id); if (!o) throw new Error('unknown order ' + id); return o; };
  const packPlant = (net, id) => { const p = net.pack_plants.find(p => p.id === id); if (!p) throw new Error('unknown pack plant ' + id); return p; };
  const lane = (net, pp, port) => net.lanes.find(l => l.from === pp && l.port === port) || null;

  // ---------------- nomination (project 04) ----------------
  class NominationEngine {
    constructor(net) {
      this.net = net; this.asOf = net.as_of; this.rules = net.rules; this.econ = net.economics;
      this.stock = Object.fromEntries(net.stock_lots.map(l => [l.id, l.qty_t]));
      this.cap = Object.fromEntries(net.pack_plants.map(p => [p.id, p.weekly_capacity_t]));
      this.results = {};
    }
    age(l) { return days(l.produced, this.asOf); }
    lifeAt(l, when) { return this.rules.shelf_life_days[l.product] - days(l.produced, when); }
    evaluate(o, plant) {
      const c = { pack_plant: plant.id, erp: plant.erp, feasible: false, cost_nzd: null, freight_nzd: null, cross_erp: false,
        aged_t: 0, lots: [], eligible_stock_t: 0, capacity_left_t: 0, arrival: null, blockers: [] };
      const key = o.product + ':' + o.packaging;
      if (!plant.capabilities.includes(key)) { c.blockers.push('cannot pack ' + key); return c; }
      const ln = lane(this.net, plant.id, o.port);
      if (!ln) { c.blockers.push('no lane to port ' + o.port); return c; }
      const arrival = addDays(this.asOf, this.rules.pack_lead_days + ln.days);
      c.arrival = arrival;
      if (arrival > o.vessel_cutoff) c.blockers.push(`arrives ${arrival} after cut-off ${o.vessel_cutoff}`);
      c.capacity_left_t = this.cap[plant.id];
      if (c.capacity_left_t < o.qty_t) c.blockers.push(`packing capacity left ${Math.round(c.capacity_left_t)} t < ${o.qty_t} t`);
      const lots = this.net.stock_lots.filter(l => l.pack_plant === plant.id && l.product === o.product && l.packaging === o.packaging && this.stock[l.id] > 0);
      const eligible = lots.filter(l => this.lifeAt(l, o.vessel_cutoff) >= o.min_remaining_shelf_life_days)
        .sort((a, b) => a.produced < b.produced ? -1 : a.produced > b.produced ? 1 : 0);
      const tooOld = lots.filter(l => !eligible.includes(l)).reduce((s, l) => s + this.stock[l.id], 0);
      c.eligible_stock_t = eligible.reduce((s, l) => s + this.stock[l.id], 0);
      if (c.eligible_stock_t < o.qty_t) {
        let m = `eligible stock ${Math.round(c.eligible_stock_t)} t < ${o.qty_t} t`;
        if (tooOld) m += ` (${Math.round(tooOld)} t fails the ${o.min_remaining_shelf_life_days}-day shelf-life rule)`;
        c.blockers.push(m);
      }
      let need = o.qty_t;
      for (const l of eligible) {
        if (need <= 0) break;
        const take = Math.min(need, this.stock[l.id]); const a = this.age(l);
        c.lots.push({ lot: l.id, qty_t: take, age_days: a });
        if (a > this.rules.aged_threshold_days) c.aged_t += take;
        need -= take;
      }
      c.cross_erp = plant.erp !== o.erp;
      c.freight_nzd = ln.nzd_per_t * o.qty_t;
      c.cost_nzd = c.freight_nzd + (c.cross_erp ? this.econ.cross_erp_penalty_nzd_per_order : 0) - c.aged_t * this.econ.aged_stock_credit_nzd_per_t;
      c.feasible = c.blockers.length === 0;
      return c;
    }
    reserve(pid, lots, qty) { this.cap[pid] -= qty; for (const l of lots) this.stock[l.lot] -= l.qty_t; }
    reason(o, best, runner) {
      const p = [`${best.pack_plant} has the lowest net cost (${nzd(best.cost_nzd)}; land freight ${nzd(best.freight_nzd)}) and reaches ${o.port} on ${best.arrival}, before the ${o.vessel_cutoff} cut-off.`];
      if (best.aged_t) p.push(`It ships ${Math.round(best.aged_t)} t of aged stock first (credit ${nzd(best.aged_t * this.econ.aged_stock_credit_nzd_per_t)}).`);
      if (best.cross_erp) p.push(`Order is in ${o.erp} but the plant runs on ${best.erp}: needs the cross-ERP stock transfer.`);
      if (runner) p.push(`Next best: ${runner.pack_plant} at ${nzd(runner.cost_nzd)}.`);
      return p.join(' ');
    }
    nominate(id) {
      const o = order(this.net, id);
      const cands = this.net.pack_plants.map(p => this.evaluate(o, p));
      const feas = cands.filter(c => c.feasible).sort((a, b) => a.cost_nzd - b.cost_nzd);
      const issues = [];
      const ch = changedOrders(this.net)[id];
      if (ch) issues.push(`Order changed overnight (${ch.field} ${ch.old} -> ${ch.new}); confirm with the customer team`);
      for (const mm of mismatches(this.net)) if (mm.product === o.product && mm.packaging === o.packaging)
        issues.push(`Master data mismatch on ${mm.object}: ECC ${mm.ecc_value} vs S/4 ${mm.s4_value}`);
      let nom;
      if (!feas.length) {
        issues.unshift('No single pack plant can fill this order');
        nom = { order_id: id, status: 'exception', pack_plant: null, reason: 'No feasible single plant.', issues, candidates: cands, allocations: [] };
      } else {
        const best = feas[0], runner = feas[1] || null;
        if (runner && (runner.cost_nzd - best.cost_nzd) < this.rules.close_call_margin * Math.abs(best.cost_nzd))
          issues.push(`Close call: ${runner.pack_plant} is within ${Math.round(this.rules.close_call_margin * 100)}% on cost`);
        nom = { order_id: id, status: issues.length ? 'exception' : 'clear', pack_plant: best.pack_plant, reason: this.reason(o, best, runner),
          issues, candidates: cands, allocations: [{ pack_plant: best.pack_plant, qty_t: o.qty_t, lots: best.lots, cost_nzd: best.cost_nzd }] };
        this.reserve(best.pack_plant, best.lots, o.qty_t);
      }
      this.results[id] = nom; return nom;
    }
    run() {
      return [...this.net.orders].sort((a, b) => (a.vessel_cutoff + a.id < b.vessel_cutoff + b.id ? -1 : 1)).map(o => this.nominate(o.id));
    }
    release(id) {
      const n = this.results[id]; if (!n) return;
      for (const a of n.allocations) { this.cap[a.pack_plant] += a.qty_t; for (const l of a.lots) this.stock[l.lot] += l.qty_t; }
      n.allocations = [];
    }
    checkSplit(id, parts) {
      const o = order(this.net, id), problems = [], allocs = []; let cost = 0;
      const total = parts.reduce((s, p) => s + Number(p.qty_t), 0);
      if (Math.abs(total - o.qty_t) > 1e-6) problems.push(`split totals ${total} t but order is ${o.qty_t} t`);
      for (const p of parts) {
        let plant; try { plant = packPlant(this.net, String(p.pack_plant)); } catch (e) { problems.push('unknown pack plant ' + p.pack_plant); continue; }
        const c = this.evaluate({ ...o, qty_t: Number(p.qty_t) }, plant);
        if (!c.feasible) problems.push(`${plant.id} for ${p.qty_t} t: ` + c.blockers.join('; '));
        else { cost += c.cost_nzd; allocs.push({ pack_plant: plant.id, qty_t: Number(p.qty_t), lots: c.lots, cost_nzd: c.cost_nzd }); }
      }
      return { ok: !problems.length, problems, allocs, cost };
    }
    commit(id, allocs) { this.release(id); for (const a of allocs) this.reserve(a.pack_plant, a.lots, a.qty_t); this.results[id].allocations = allocs; }
  }

  // ---------------- risk ----------------
  const ROUTING = { low: 'Monitor and log, no alert', medium: 'Planner reviews the fix in the Control Tower', high: 'Escalate to the S&OE lead today' };
  function score(s, rules, econ) {
    if (!(s.likelihood >= 0 && s.likelihood <= 1)) throw new Error('likelihood must be between 0 and 1');
    const b = rules.risk_bands_nzd, exp = s.nzd_at_stake * s.likelihood;
    s.band = exp >= b.high || (s.days_left <= rules.high_if_days_left_at_most && exp >= b.medium) ? 'high' : exp >= b.medium ? 'medium' : 'low';
    s.expected_loss_nzd = exp;
    s.cents_per_kgms = Math.round(exp / (econ.kgms_per_season / 100) * 1e4) / 1e4;
    s.reasons = s.reasons.slice(0, 3);
    return s;
  }
  const rank = sigs => sigs.sort((a, b) => ({ high: 0, medium: 1, low: 2 }[a.band] - { high: 0, medium: 1, low: 2 }[b.band]) || (b.expected_loss_nzd - a.expected_loss_nzd) || (a.days_left - b.days_left));
  const signal = o => ({ source: 'control_tower', detail: {}, band: '', expected_loss_nzd: 0, cents_per_kgms: 0, ...o });

  // ---------------- control tower (project 01) ----------------
  class ControlTowerEngine {
    constructor(net) { this.net = net; this.econ = net.economics; this.rules = net.rules; }
    island(r) { return this.net.regions[r].island; }
    km(a, b) { const k = this.net.tanker_km; return k[a + '-' + b] ?? k[b + '-' + a] ?? null; }
    status() {
      return this.net.milk_plants.map(p => {
        const down = this.net.overnight_events.filter(e => e.type === 'plant_downtime' && e.plant === p.id).reduce((s, e) => s + e.hours, 0);
        const pct = this.net.overnight_events.filter(e => e.type === 'milk_volume_change' && e.region === p.region).reduce((s, e) => s + e.pct, 0);
        const eff = r1(p.capacity_kl_per_day * Math.max(0, 1 - down / 24)), intake = r1(p.planned_intake_kl * (1 + pct / 100));
        return { id: p.id, region: p.region, capacity_kl: p.capacity_kl_per_day, downtime_h: down, effective_capacity_kl: eff, expected_intake_kl: intake, balance_kl: intake - eff };
      });
    }
    reallocation() {
      const st = this.status(), head = {}, moves = [], unplaced = [];
      for (const s of st) if (s.balance_kl < 0) head[s.id] = -s.balance_kl;
      for (const s of [...st].sort((a, b) => b.balance_kl - a.balance_kl)) {
        let sur = s.balance_kl; if (sur <= 0) continue;
        const opts = [];
        for (const t of st) {
          if (t.id === s.id || !(head[t.id] > 0) || this.island(t.region) !== this.island(s.region)) continue;
          const km = this.km(s.region, t.region); if (km != null) opts.push([km, t.id]);
        }
        opts.sort((a, b) => a[0] - b[0] || (a[1] < b[1] ? -1 : 1));
        for (const [km, tid] of opts) {
          if (sur <= 0) break;
          const q = Math.min(sur, head[tid]); head[tid] -= q; sur -= q;
          moves.push({ from: s.id, to: tid, kl: Math.round(q), km, cost_nzd: Math.round(q * km * this.econ.tanker_cost_nzd_per_kl_km) });
        }
        if (sur > 0) unplaced.push({ plant: s.id, kl: Math.round(sur), value_at_risk_nzd: Math.round(sur * this.econ.milk_value_nzd_per_kl) });
      }
      return { moves, unplaced, total_moved_kl: moves.reduce((s, m) => s + m.kl, 0), total_tanker_cost_nzd: moves.reduce((s, m) => s + m.cost_nzd, 0) };
    }
    storage(h) {
      h = h || this.rules.storage_horizon_days;
      const out = this.net.stores.map(s => {
        const flow = s.inflow_t_per_day - s.outflow_t_per_day, free = s.capacity_t - s.level_t;
        return { id: s.id, region: s.region, fill_pct: r1(100 * s.level_t / s.capacity_t), free_t: free, net_flow_t_per_day: flow,
          days_to_full: flow > 0 ? r1(free / flow) : null, overflow_in_horizon_t: Math.round(Math.max(0, flow * h - free)) };
      });
      for (const rec of out) {
        if (!rec.overflow_in_horizon_t) continue;
        const spare = out.filter(o => o.id !== rec.id && this.island(o.region) === this.island(rec.region) && o.overflow_in_horizon_t === 0)
          .map(o => [o.free_t - Math.max(0, o.net_flow_t_per_day) * h, o.id]).filter(([r]) => r > 0).sort((a, b) => b[0] - a[0]);
        if (spare.length) { const [room, sid] = spare[0]; const q = Math.min(rec.overflow_in_horizon_t, room);
          rec.suggested_transfer = { to: sid, t: Math.round(q), cost_nzd: Math.round(q * this.econ.store_transfer_cost_nzd_per_t) }; }
      }
      return out;
    }
    register(extra) {
      const S = [], re = this.reallocation(), net = this.net, E = this.econ, val = E.indicative_product_value_nzd_per_t;
      for (const s of this.status()) {
        if (s.balance_kl <= 0) continue;
        const mv = re.moves.filter(m => m.from === s.id), moved = mv.reduce((a, m) => a + m.kl, 0), left = (re.unplaced.find(u => u.plant === s.id) || {}).kl || 0;
        const reasons = [`${s.id} capacity ${Math.round(s.effective_capacity_kl).toLocaleString('en-NZ')} kl (down ${s.downtime_h} h) vs expected intake ${Math.round(s.expected_intake_kl).toLocaleString('en-NZ')} kl`,
          `Draft re-allocation moves ${moved.toLocaleString('en-NZ')} kl to ${mv.map(m => m.to).join(', ') || 'no plant'} for ${nzd(mv.reduce((a, m) => a + m.cost_nzd, 0))} in tanker cost`];
        if (left) reasons.push(`${left.toLocaleString('en-NZ')} kl still has no same-island plant with headroom`);
        S.push(signal({ id: 'MILK-' + s.id, title: `${s.id} cannot process ${Math.round(s.balance_kl).toLocaleString('en-NZ')} kl of milk today`,
          nzd_at_stake: s.balance_kl * E.milk_value_nzd_per_kl, likelihood: 0.9, days_left: 0.5, reasons, route_to: '01',
          detail: { surplus_kl: Math.round(s.balance_kl), moves: mv, unplaced_kl: left, unplaced_value_nzd: Math.round(left * E.milk_value_nzd_per_kl) } }));
      }
      for (const st of this.storage()) {
        if (st.days_to_full == null || !st.overflow_in_horizon_t) continue;
        const reasons = [`${st.fill_pct.toFixed(1)}% full, filling ${st.net_flow_t_per_day} t/day: full in ${st.days_to_full} days`,
          `${st.overflow_in_horizon_t.toLocaleString('en-NZ')} t over capacity within ${this.rules.storage_horizon_days} days`];
        if (st.suggested_transfer) reasons.push(`Move ${st.suggested_transfer.t.toLocaleString('en-NZ')} t to ${st.suggested_transfer.to} (${nzd(st.suggested_transfer.cost_nzd)}) or pull shipments forward`);
        S.push(signal({ id: 'STORE-' + st.id, title: `${st.id} heading for full in ${st.days_to_full} days`, nzd_at_stake: st.overflow_in_horizon_t * E.storage_overflow_cost_nzd_per_t,
          likelihood: st.days_to_full <= 3 ? 0.9 : 0.7, days_left: st.days_to_full, reasons, route_to: '05', detail: st }));
      }
      for (const ev of mismatches(net)) {
        const aff = net.orders.filter(o => o.product === ev.product && o.packaging === ev.packaging), t = aff.reduce((s, o) => s + o.qty_t, 0);
        S.push(signal({ id: 'DATA-' + ev.id, title: 'Master data mismatch on ' + ev.object, nzd_at_stake: t * val * 0.1, likelihood: 0.5, days_left: 3,
          reasons: [`ECC: ${ev.ecc_value}; S/4: ${ev.s4_value}`, `Affects open orders ${aff.map(o => o.id).join(', ') || 'none'} (${t} t)`, 'Wrong weights flow into documents and invoices'], route_to: '07', detail: ev }));
      }
      for (const [oid, ev] of Object.entries(changedOrders(net))) {
        const o = order(net, oid);
        S.push(signal({ id: 'ORDER-' + oid, title: `${oid} changed overnight (${ev.field} ${ev.old} -> ${ev.new})`,
          nzd_at_stake: ev.field === 'qty_t' ? Math.abs(ev.new - ev.old) * val : o.qty_t * val * 0.1, likelihood: 0.3, days_left: days(net.as_of, o.vessel_cutoff),
          reasons: [ev.note || '', `Vessel cut-off ${o.vessel_cutoff} at ${o.port}`, 'Pack-plant nomination must be re-checked'], route_to: '04', detail: ev }));
      }
      for (const ev of net.overnight_events) if (ev.type === 'milk_volume_change' && ev.pct < 0) {
        const lost = net.milk_plants.filter(p => p.region === ev.region).reduce((s, p) => s + p.planned_intake_kl, 0) * -ev.pct / 100;
        S.push(signal({ id: 'SUPPLY-' + ev.id, title: `${net.regions[ev.region].name} milk ${ev.pct > 0 ? '+' : ''}${ev.pct.toFixed(1)}%`, nzd_at_stake: lost * 30, likelihood: 0.5, days_left: 2,
          reasons: [ev.note, `About ${Math.round(lost).toLocaleString('en-NZ')} kl less milk to schedule`, 'Re-check run lengths on affected plants'], route_to: '03', detail: ev }));
      }
      for (const x of extra || []) S.push(signal({ ...x, reasons: [...x.reasons] }));
      return rank(S.map(s => score(s, this.rules, this.econ)));
    }
  }

  root.Engine = { prepare, NominationEngine, ControlTowerEngine, score, rank, signal, ROUTING, nzd, days };
})(typeof window !== 'undefined' ? window : globalThis);
