"""Monthly summary grounding, and the API contract."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from bookkeeper import summary
from bookkeeper.api import app as app_mod

M = {"total_sales": 125702, "sales_upi": 70913, "sales_cash": 54789, "business_costs": 84911,
     "kept_after_costs": 40791, "loan_repayments": 3800, "days_with_sales": 30}
PREV = M | {"total_sales": 120000}


class Fake:
    name = "fake"

    def __init__(self, reply):
        self.reply = reply

    def generate(self, system, user):
        return self.reply


def test_template_passes_validator():
    f = summary.facts("2026-11", M, PREV)
    assert summary.validate(summary.template(f), f) == []


@pytest.mark.parametrize("bad", ["You sold Rs 99,999.", "Good news, you pay no tax this year.",
                                 "Split payments across accounts to stay small.", "Your GST is guaranteed nil."])
def test_validator_rejects(bad):
    f = summary.facts("2026-11", M, PREV)
    assert summary.validate({"en": bad, "hi": "आपकी बिक्री।"}, f)


def test_bad_llm_falls_back_good_llm_used():
    f = summary.facts("2026-11", M, PREV)
    bad = summary.monthly_summary("2026-11", M, PREV, provider=Fake(json.dumps({"en": "No tax for you!", "hi": "टैक्स नहीं"})))
    assert bad["source"] == "template"
    good_text = json.dumps({"en": f"You sold Rs {f['total_sales']:,} in {f['month']}.",
                            "hi": f"आपने {f['month']} में Rs {f['total_sales']:,} की बिक्री की।"}, ensure_ascii=False)
    assert summary.monthly_summary("2026-11", M, PREV, provider=Fake(good_text))["source"] == "llm"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "1")
    monkeypatch.setenv("LLM_PROVIDER", "none")
    token = app_mod.init(audit_path=tmp_path / "audit.jsonl")
    with TestClient(app_mod.app) as c:
        c.headers["Authorization"] = f"Bearer {token}"
        yield c


def test_auth_required(client):
    assert client.get("/health").status_code == 200
    r = client.get("/demo/vendors", headers={"Authorization": ""})
    assert r.status_code == 401


def test_full_flow_and_consent_checks(client):
    d = client.post("/demo/load/tea_stall").json()
    vid, ck, cs = d["vendor_id"], d["bookkeeping_consent"], d["share_consent"]
    books = client.get(f"/vendors/{vid}/books", params={"consent_id": ck}).json()
    assert books["monthly"]["2026-11"]["total_sales"] > 0
    assert client.get(f"/vendors/{vid}/books", params={"consent_id": cs}).status_code == 403  # wrong purpose
    assert client.get(f"/vendors/{vid}/tax", params={"consent_id": ck}).json()["files_anything"] is False
    e = client.post(f"/vendors/{vid}/entries", json={"consent_id": ck, "text": "cash sale 900", "date": "2026-11-30"}).json()
    assert e["added"]
    assert client.post(f"/vendors/{vid}/income-statement", json={"consent_id": ck}).status_code == 403
    st = client.post(f"/vendors/{vid}/income-statement", json={"consent_id": cs}).json()
    assert st["recipient"] == "Demo NBFC"
    s = client.get(f"/vendors/{vid}/summary", params={"consent_id": ck}).json()
    assert s["source"] == "template" and str(s["facts"]["total_sales"]) in s["en"].replace(",", "")
    # withdrawal deletes the books
    assert client.post(f"/consents/{ck}/withdraw").json()["books_deleted"] is True
    assert client.get(f"/vendors/{vid}/books", params={"consent_id": ck}).status_code == 403


def test_customer_ids_hashed_and_audit_clean(client, tmp_path):
    c = client.post("/consents", json={"vendor_id": "VND-SECRET", "purpose": "bookkeeping", "evidence": "OTP-1"}).json()
    client.put("/vendors/VND-SECRET/profile", json={"consent_id": c["consent_id"], "business_type": "tea_stall",
                                                    "goods": ["prepared_beverages"]})
    r = client.post("/vendors/VND-SECRET/transactions", json={"consent_id": c["consent_id"], "transactions": [
        {"txn_id": "a1", "date": "2026-11-01", "direction": "credit", "amount": 30, "counterparty_upi": "ravi.k@okbank"}]})
    assert r.json()["added"] == 1
    book = next(iter(b for b in app_mod.state.books.values() if b.txns and b.txns[0].txn_id == "a1"))
    assert book.txns[0].counterparty != "ravi.k@okbank"
    raw = (tmp_path / "audit.jsonl").read_text()
    assert "ravi.k@okbank" not in raw and "VND-SECRET" not in raw
    tail = client.get("/audit/tail").json()
    assert tail["chain_ok"] and tail["entries"] >= 3


def test_audit_tamper_detected(tmp_path):
    from bookkeeper.records import AuditLog
    log = AuditLog(tmp_path / "a.jsonl")
    for i in range(3):
        log.append("x", i=i)
    lines = (tmp_path / "a.jsonl").read_text().splitlines()
    (tmp_path / "a.jsonl").write_text("\n".join([lines[0], lines[2]]) + "\n")
    assert log.verify()[0] is False


def test_secrets_required_outside_demo(monkeypatch, tmp_path):
    monkeypatch.setenv("DEMO_MODE", "0")
    monkeypatch.delenv("AUDIT_KEY", raising=False)
    with pytest.raises(RuntimeError):
        app_mod.init(audit_path=tmp_path / "a.jsonl")
