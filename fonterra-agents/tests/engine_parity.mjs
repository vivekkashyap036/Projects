// Checks the web app's JS engine against the Python engine on the sample data.
// Run: python3 -m fonterra_agents.export_reference > /tmp/ref.json && node tests/engine_parity.mjs /tmp/ref.json
import fs from 'node:fs';
import vm from 'node:vm';
const here = new URL('..', import.meta.url).pathname;
vm.runInThisContext(fs.readFileSync(here + 'web/engine.js', 'utf8'));
const ref = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const net = Engine.prepare(JSON.parse(fs.readFileSync(here + 'data/sample_network.json', 'utf8')));
const ne = new Engine.NominationEngine(net); const noms = ne.run();
const ct = new Engine.ControlTowerEngine(net);
let bad = 0;
const eq = (what, a, b) => { if (JSON.stringify(a) !== JSON.stringify(b)) { bad++; console.log('MISMATCH', what, '\n js:', JSON.stringify(a), '\n py:', JSON.stringify(b)); } };
eq('nominations', noms.map(n => [n.order_id, n.status, n.pack_plant, n.issues, n.reason]), ref.nominations);
eq('reallocation', ct.reallocation(), ref.realloc);
eq('storage', ct.storage(), ref.storage);
eq('register', ct.register().map(s => [s.id, s.band, Math.round(s.expected_loss_nzd), s.reasons]), ref.register);
eq('split', ne.checkSplit('ORD-1004', [{ pack_plant: 'PP-TAR-1', qty_t: 35 }, { pack_plant: 'PP-STH-1', qty_t: 25 }]).problems, ref.split);
console.log(bad ? `${bad} mismatches` : 'JS engine matches Python engine');
process.exit(bad ? 1 : 0);
