"""Bookkeeping assistant API.

Run (demo, synthetic data):  DEMO_MODE=1 uvicorn bookkeeper.api.app:app --port 8100
Every endpoint except the app page, /health and /rules needs `Authorization: Bearer <key>`.
Outside demo mode the service refuses to start without AUDIT_SALT and AUDIT_KEY.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from contextlib import asynccontextmanager
from datetime import date
from typing import Any, AsyncIterator, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from bookkeeper import __version__
from bookkeeper.book import VendorBook
from bookkeeper.core import ARTIFACT_DIR, PROJECT_ROOT, Profile, Txn, app_config, get_logger, rules, salted_hash
from bookkeeper.entries import parse_entry
from bookkeeper.records import AuditLog, ConsentProblem, ConsentStore

log = get_logger("bookkeeper.api")
NOTE = ("Guidance and drafts only. The assistant never files or pays anything. Tax rules have not yet been "
        "checked by a chartered accountant. All demo data is synthetic.")


class State:
    books: dict[str, VendorBook] = {}
    consents = ConsentStore()
    audit: AuditLog | None = None
    keys: dict[str, set[str]] = {}          # sha256(key) -> roles


state = State()
PUBLIC = {"/", "/health", "/rules", "/docs", "/openapi.json"}
ROLE_FOR = {"/audit": "audit", "/demo": "books", "/vendors": "books", "/consents": "books"}


def demo_mode() -> bool:
    return os.environ.get("DEMO_MODE", "0") == "1"


def _load_keys() -> None:
    state.keys = {}
    p = ARTIFACT_DIR / "api_keys.json"
    if p.exists():
        for k in json.loads(p.read_text()):
            state.keys[k["sha256"]] = set(k["roles"])


def add_key(token: str, roles: set[str]) -> None:
    state.keys[hashlib.sha256(token.encode()).hexdigest()] = roles


def init(audit_path: Any = None) -> str | None:
    """Prepare state. Returns a temporary admin key in demo mode."""
    if not demo_mode():
        for var in ("AUDIT_SALT", "AUDIT_KEY"):
            if len(os.environ.get(var, "")) < 16:
                raise RuntimeError(f"{var} must be set (16+ characters) outside demo mode")
    state.books, state.consents = {}, ConsentStore()
    state.audit = AuditLog(audit_path or ARTIFACT_DIR / "audit_log.jsonl")
    _load_keys()
    if demo_mode():
        token = "ubk_" + secrets.token_urlsafe(24)
        add_key(token, {"books", "audit", "admin"})
        return token
    return None


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    if state.audit is None:
        token = init()
        if token:
            log.info("DEMO MODE. Open http://127.0.0.1:8100/#token=%s", token)
    yield


app = FastAPI(title="UPI bookkeeping assistant", version=__version__, description=NOTE, lifespan=lifespan)


@app.middleware("http")
async def auth(request: Request, call_next: Any) -> Any:
    path = request.url.path
    if path in PUBLIC:
        return await call_next(request)
    header = request.headers.get("authorization", "")
    token = header[7:] if header.lower().startswith("bearer ") else ""
    h = hashlib.sha256(token.encode()).hexdigest() if token else ""
    roles = next((r for k, r in state.keys.items() if hmac.compare_digest(k, h)), None) if h else None
    if roles is None:
        return JSONResponse(status_code=401, content={"detail": "API key required", "code": "AUTH_REQUIRED"})
    need = next((r for p, r in ROLE_FOR.items() if path.startswith(p)), "admin")
    if need not in roles and "admin" not in roles:
        return JSONResponse(status_code=403, content={"detail": f"key lacks role '{need}'", "code": "AUTH_FORBIDDEN"})
    request.state.actor = h[:12]
    return await call_next(request)


def _audit(event: str, request: Request | None = None, **kw: Any) -> None:
    assert state.audit is not None
    state.audit.append(event, actor=getattr(getattr(request, "state", None), "actor", None),
                       version=app_config()["version"], **kw)


def _check(vendor_id: str, consent_id: str | None, purpose: str, request: Request) -> None:
    try:
        state.consents.check(consent_id, vendor_id, purpose)
    except ConsentProblem as exc:
        _audit("refused", request, vendor_hash=salted_hash(vendor_id, "vendor"), code=exc.code)
        raise HTTPException(403, {"code": exc.code, "detail": exc.detail}) from exc


def _book(vendor_id: str) -> VendorBook:
    b = state.books.get(salted_hash(vendor_id, "vendor"))
    if b is None:
        raise HTTPException(404, {"code": "NO_BOOKS", "detail": "set up the profile first"})
    return b


# ---------------------------------------------------------------- models
class ConsentIn(BaseModel):
    vendor_id: str = Field(..., min_length=1, max_length=64)
    purpose: Literal["bookkeeping", "share_with_lender"]
    evidence: str = Field(..., min_length=1, max_length=64, description="e.g. OTP or signed-form reference")
    recipient: str | None = Field(None, max_length=64)


class ProfileIn(BaseModel):
    consent_id: str
    business_type: str = Field(..., max_length=40)
    goods: list[str] = Field(..., min_length=1, max_length=10)
    gst_status: Literal["unregistered", "composition", "regular"] = "unregistered"
    special_category_state: bool = False
    own_upi_ids: list[str] = Field(default_factory=list, max_length=10)


class TxnIn(BaseModel):
    txn_id: str = Field(..., max_length=64)
    date: date
    direction: Literal["credit", "debit"]
    amount: float = Field(..., gt=0, le=10_000_000)
    counterparty_upi: str = Field(..., max_length=100)
    counterparty_is_business: bool = False
    narration: str = Field("", max_length=120)


class TxnsIn(BaseModel):
    consent_id: str
    transactions: list[TxnIn] = Field(..., max_length=50_000)


class EntryIn(BaseModel):
    consent_id: str
    text: str = Field(..., max_length=200)
    date: date


class CorrectionIn(BaseModel):
    consent_id: str
    txn_id: str
    category: str


class ShareIn(BaseModel):
    consent_id: str
    months: int = Field(6, ge=1, le=12)


# ---------------------------------------------------------------- endpoints
@app.get("/", include_in_schema=False)
def ui() -> FileResponse:
    return FileResponse(PROJECT_ROOT / "ui" / "index.html")


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "version": app_config()["version"], "demo_mode": demo_mode()}


@app.get("/rules")
def rules_info() -> dict[str, Any]:
    r = rules()
    return {"rules_as_of": r["rules_as_of"], "verified_by_professional": r["verified_by_professional"],
            "gst": {k: v for k, v in r["gst"].items() if k != "sources"},
            "income_tax": {k: v for k, v in r["income_tax"].items() if k != "sources"},
            "sources": r["gst"]["sources"] + r["income_tax"]["sources"], "note": NOTE}


@app.post("/consents")
def record_consent(body: ConsentIn, request: Request) -> dict[str, Any]:
    try:
        c = state.consents.record(body.vendor_id, body.purpose, body.evidence, body.recipient)
    except ConsentProblem as exc:
        raise HTTPException(422, {"code": exc.code, "detail": exc.detail}) from exc
    _audit("consent_recorded", request, vendor_hash=c.vendor_hash, purpose=c.purpose, consent_id=c.consent_id)
    return state.consents.public(c)


@app.post("/consents/{consent_id}/withdraw")
def withdraw(consent_id: str, request: Request) -> dict[str, Any]:
    try:
        c = state.consents.withdraw(consent_id)
    except ConsentProblem as exc:
        raise HTTPException(404, {"code": exc.code, "detail": exc.detail}) from exc
    if c.purpose == "bookkeeping":
        state.books.pop(c.vendor_hash, None)  # their transactions and books are deleted at once
    _audit("consent_withdrawn", request, vendor_hash=c.vendor_hash, purpose=c.purpose, consent_id=consent_id)
    return {**state.consents.public(c), "books_deleted": c.purpose == "bookkeeping"}


@app.put("/vendors/{vendor_id}/profile")
def set_profile(vendor_id: str, body: ProfileIn, request: Request) -> dict[str, Any]:
    _check(vendor_id, body.consent_id, "bookkeeping", request)
    p = Profile(body.business_type, body.goods, body.gst_status, body.special_category_state,
                [salted_hash(u, "cp") for u in body.own_upi_ids])
    vh = salted_hash(vendor_id, "vendor")
    existing = state.books.get(vh)
    if existing:
        existing.profile = p
        existing.refresh()
    else:
        state.books[vh] = VendorBook(p)
    _audit("profile_set", request, vendor_hash=vh)
    return {"ok": True, "sells_only_exempt_goods": p.sells_only_exempt()}


@app.post("/vendors/{vendor_id}/transactions")
def add_transactions(vendor_id: str, body: TxnsIn, request: Request) -> dict[str, Any]:
    _check(vendor_id, body.consent_id, "bookkeeping", request)
    b = _book(vendor_id)
    txns = [Txn(t.txn_id, t.date, t.direction, t.amount, salted_hash(t.counterparty_upi, "cp"),
                t.counterparty_is_business, t.narration.lower()[:120]) for t in body.transactions]
    added = b.add_txns(txns)
    _audit("transactions_added", request, vendor_hash=salted_hash(vendor_id, "vendor"), count=added)
    return {"added": added, "duplicates_ignored": len(txns) - added, "to_check": len(b.to_check(10_000))}


@app.post("/vendors/{vendor_id}/entries")
def add_entry(vendor_id: str, body: EntryIn, request: Request) -> dict[str, Any]:
    _check(vendor_id, body.consent_id, "bookkeeping", request)
    b = _book(vendor_id)
    r = parse_entry(body.text, body.date)
    if not r.ok:
        return {"added": False, "message": r.message}
    b.entries.append(r.entry)  # type: ignore[arg-type]
    _audit("entry_added", request, vendor_hash=salted_hash(vendor_id, "vendor"), kind=r.entry.kind)  # type: ignore[union-attr]
    return {"added": True, "message": r.message, "entry": r.entry.to_public()}  # type: ignore[union-attr]


@app.post("/vendors/{vendor_id}/corrections")
def correct(vendor_id: str, body: CorrectionIn, request: Request) -> dict[str, Any]:
    _check(vendor_id, body.consent_id, "bookkeeping", request)
    b = _book(vendor_id)
    try:
        t = b.correct(body.txn_id, body.category)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, "unknown transaction") from exc
    _audit("correction", request, vendor_hash=salted_hash(vendor_id, "vendor"), category=body.category)
    return t.to_public()


@app.get("/vendors/{vendor_id}/books")
def books(vendor_id: str, request: Request, consent_id: str = Query(...)) -> dict[str, Any]:
    _check(vendor_id, consent_id, "bookkeeping", request)
    b = _book(vendor_id)
    daily = b.daily()
    last30 = list(daily.items())[-30:]
    return {"monthly": b.monthly(),
            "daily_last_30": [{"day": d.isoformat(), **{k: round(v, 2) for k, v in x.items()}} for d, x in last30],
            "to_check": b.to_check(), "recent": [t.to_public() for t in b.txns[-40:]][::-1],
            "entries_recent": [e.to_public() for e in b.entries[-15:]][::-1], "note": NOTE}


@app.get("/vendors/{vendor_id}/tax")
def tax_view(vendor_id: str, request: Request, consent_id: str = Query(...)) -> dict[str, Any]:
    _check(vendor_id, consent_id, "bookkeeping", request)
    rep = _book(vendor_id).tax_report()
    _audit("tax_report", request, vendor_hash=salted_hash(vendor_id, "vendor"), gst_level=rep["gst"]["level"])
    return rep


@app.get("/vendors/{vendor_id}/tax/composition-draft")
def comp_draft(vendor_id: str, request: Request, consent_id: str = Query(...), fy: int = Query(...),
               quarter: int = Query(..., ge=1, le=4)) -> dict[str, Any]:
    _check(vendor_id, consent_id, "bookkeeping", request)
    return _book(vendor_id).composition_draft(fy, quarter) | {"files_anything": False}


@app.get("/vendors/{vendor_id}/summary")
def month_summary(vendor_id: str, request: Request, consent_id: str = Query(...), month: str | None = None) -> dict[str, Any]:
    _check(vendor_id, consent_id, "bookkeeping", request)
    try:
        s = _book(vendor_id).month_summary(month)
    except KeyError as exc:
        raise HTTPException(404, "no records for that month") from exc
    _audit("summary", request, vendor_hash=salted_hash(vendor_id, "vendor"), source=s["source"])
    return s


@app.post("/vendors/{vendor_id}/income-statement")
def income_statement(vendor_id: str, body: ShareIn, request: Request) -> dict[str, Any]:
    _check(vendor_id, body.consent_id, "share_with_lender", request)
    c = state.consents.check(body.consent_id, vendor_id, "share_with_lender")
    st = _book(vendor_id).income_statement(body.months)
    _audit("income_statement_shared", request, vendor_hash=c.vendor_hash, recipient=c.recipient, months=body.months)
    return {"recipient": c.recipient, "consent_id": c.consent_id, **st}


@app.get("/audit/tail")
def audit_tail(n: int = Query(30, le=200)) -> dict[str, Any]:
    assert state.audit is not None
    ok, count = state.audit.verify()
    return {"chain_ok": ok, "entries": count, "tail": state.audit.tail(n)[::-1]}


# ---------------------------------------------------------------- demo
def _demo_guard() -> None:
    if not demo_mode():
        raise HTTPException(404, "demo endpoints are off (DEMO_MODE=1 to enable)")


@app.get("/demo/vendors")
def demo_list() -> list[dict[str, str]]:
    _demo_guard()
    from bookkeeper.synth import demo_vendors
    return [{"key": k, "name": v.name, "vendor_id": v.vendor_id} for k, v in demo_vendors().items()]


@app.post("/demo/load/{key}")
def demo_load(key: str, request: Request) -> dict[str, Any]:
    _demo_guard()
    from bookkeeper.synth import demo_vendors
    v = demo_vendors().get(key)
    if v is None:
        raise HTTPException(404, "unknown demo vendor")
    c1 = state.consents.record(v.vendor_id, "bookkeeping", "synthetic_demo")
    c2 = state.consents.record(v.vendor_id, "share_with_lender", "synthetic_demo", recipient="Demo NBFC")
    b = VendorBook(v.profile)
    b.entries = list(v.entries)
    b.add_txns(v.txns)
    state.books[salted_hash(v.vendor_id, "vendor")] = b
    _audit("demo_loaded", request, vendor_hash=salted_hash(v.vendor_id, "vendor"))
    return {"vendor_id": v.vendor_id, "name": v.name, "bookkeeping_consent": c1.consent_id,
            "share_consent": c2.consent_id, "profile": {"business_type": v.profile.business_type,
                                                        "goods": v.profile.goods, "gst_status": v.profile.gst_status}}
