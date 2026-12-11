from fonterra_agents.nomination import NominationEngine


def test_engine_classifies_orders(net):
    results = {n.order_id: n for n in NominationEngine(net).run()}
    assert results["ORD-1002"].status == "clear" and results["ORD-1002"].pack_plant == "PP-CAN-1"
    # No plant holds enough in-life butter and STH cannot reach New Plymouth before cut-off.
    assert results["ORD-1004"].status == "exception" and results["ORD-1004"].pack_plant is None
    # Overnight quantity change is applied and flagged.
    assert net.order("ORD-1007")["qty_t"] == 80
    assert any("changed overnight" in i for i in results["ORD-1007"].issues)
    # Master-data mismatch on WMP 1T is flagged on the bulk order only.
    assert any("mismatch" in i for i in results["ORD-1005"].issues)
    assert not results["ORD-1001"].issues


def test_fefo_ships_aged_stock_first(net):
    results = {n.order_id: n for n in NominationEngine(net).run()}
    lots = results["ORD-1001"].allocations[0]["lots"]
    assert lots[0]["lot"] == "LOT-B01"  # oldest eligible lot first
    assert "aged stock" in results["ORD-1001"].reason


def test_shelf_life_rule_excludes_old_lots(net):
    eng = NominationEngine(net)
    eng.run()
    tar = next(c for c in eng.results["ORD-1004"].candidates if c.pack_plant == "PP-TAR-1")
    assert tar.eligible_stock_t == 35
    assert "shelf-life" in tar.blockers[0]


def test_reservations_do_not_double_book(net):
    eng = NominationEngine(net)
    eng.run()
    for lot_id, left in eng.stock_left.items():
        assert left >= 0, lot_id
    for plant, left in eng.capacity_left.items():
        assert left >= 0, plant


def test_split_check_rejects_infeasible_part(net):
    eng = NominationEngine(net)
    eng.run()
    ok, problems, _, _ = eng.check_split("ORD-1004", [{"pack_plant": "PP-TAR-1", "qty_t": 35},
                                                      {"pack_plant": "PP-STH-1", "qty_t": 25}])
    assert not ok and "after cut-off" in problems[0]
    ok, problems, _, _ = eng.check_split("ORD-1004", [{"pack_plant": "PP-TAR-1", "qty_t": 30}])
    assert not ok and "totals" in problems[0]
