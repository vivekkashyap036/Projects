"""Print the Python engines' results as JSON, for the web app's parity check."""

import json

from .control_tower import ControlTowerEngine
from .network import load_network
from .nomination import NominationEngine

net = load_network()
ne = NominationEngine(net)
noms = ne.run()
ct = ControlTowerEngine(net)
print(json.dumps({
    "nominations": [[n.order_id, n.status, n.pack_plant, n.issues, n.reason] for n in noms],
    "realloc": ct.milk_reallocation(),
    "storage": ct.storage(),
    "register": [[s.id, s.band, round(s.expected_loss_nzd), s.reasons] for s in ct.risk_register()],
    "split": ne.check_split("ORD-1004", [{"pack_plant": "PP-TAR-1", "qty_t": 35}, {"pack_plant": "PP-STH-1", "qty_t": 25}])[1],
}))
