"""Monthly summary for the vendor in English and Hindi.

A template always works. An LLM can rewrite it more naturally, behind a provider-agnostic
interface, but only from the month's figures, and a validator rejects any number not in the input,
any tax promise ("no tax", "you don't need to file") and any advice to hide income or split
payments. Rejected output falls back to the template.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Protocol

from bookkeeper.core import app_config, get_logger

log = get_logger(__name__)

SYSTEM = """You write a short, friendly monthly money summary for a small street vendor in India.
Use ONLY the numbers in the JSON. Do not add any number, date, rule or fact.
Never say the vendor owes no tax or does not need to file; never give tax or legal advice.
Never suggest hiding income, splitting payments or changing how customers pay.
Write 3 to 5 short sentences in simple words. Same content in English ("en") and simple Hindi in Devanagari ("hi").
Return only JSON: {"en": "...", "hi": "..."}"""

BANNED = [r"no tax", r"tax[- ]free", r"don'?t need to (file|pay)", r"not need to (file|pay)", r"guarantee",
          r"hide", r"split (the )?payments?", r"avoid (gst|tax)", r"cash only", r"टैक्स नहीं", r"छुपा", r"गारंटी"]
_DEV = str.maketrans("०१२३४५६७८९", "0123456789")
_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _nums(s: str) -> set[float]:
    out = set()
    for m in _NUM.findall(s.translate(_DEV)):
        try:
            out.add(round(float(m.rstrip(",.").replace(",", "")), 2))
        except ValueError:
            pass
    return out


def facts(month: str, m: dict[str, Any], prev: dict[str, Any] | None) -> dict[str, Any]:
    f = {"month": month, "total_sales": round(m["total_sales"]), "upi_sales": round(m["sales_upi"]),
         "cash_sales": round(m["sales_cash"]), "business_costs": round(m["business_costs"]),
         "kept_after_costs": round(m["kept_after_costs"]), "loan_repayments": round(m["loan_repayments"]),
         "days_with_sales": m["days_with_sales"]}
    if prev and prev["total_sales"] > 0:
        f["change_vs_last_month_pct"] = round((m["total_sales"] / prev["total_sales"] - 1) * 100)
    return f


def template(f: dict[str, Any]) -> dict[str, str]:
    en = [f"In {f['month']} you sold Rs {f['total_sales']:,} in total: Rs {f['upi_sales']:,} by UPI and "
          f"Rs {f['cash_sales']:,} in cash.",
          f"Stock and running costs were Rs {f['business_costs']:,}, so you kept Rs {f['kept_after_costs']:,}."]
    hi = [f"{f['month']} में आपकी कुल बिक्री Rs {f['total_sales']:,} रही: UPI से Rs {f['upi_sales']:,} और "
          f"नकद Rs {f['cash_sales']:,}।",
          f"माल और खर्च Rs {f['business_costs']:,} रहे, तो आपके पास Rs {f['kept_after_costs']:,} बचे।"]
    if f["loan_repayments"]:
        en.append(f"You also paid Rs {f['loan_repayments']:,} in loan instalments.")
        hi.append(f"आपने लोन की किस्तों में Rs {f['loan_repayments']:,} भी चुकाए।")
    if "change_vs_last_month_pct" in f:
        c = f["change_vs_last_month_pct"]
        en.append(f"Sales were {abs(c)}% {'higher' if c >= 0 else 'lower'} than last month.")
        hi.append(f"बिक्री पिछले महीने से {abs(c)}% {'ज़्यादा' if c >= 0 else 'कम'} रही।")
    en.append(f"You sold on {f['days_with_sales']} days.")
    hi.append(f"आपने {f['days_with_sales']} दिन बिक्री की।")
    return {"en": " ".join(en), "hi": " ".join(hi)}


def validate(out: Any, f: dict[str, Any]) -> list[str]:
    if not isinstance(out, dict) or set(out) != {"en", "hi"} or not all(isinstance(v, str) and v.strip() for v in out.values()):
        return ["output must be JSON with non-empty 'en' and 'hi'"]
    problems = []
    allowed = _nums(json.dumps(f, ensure_ascii=False))
    for lang, text in out.items():
        extra = sorted(_nums(text) - allowed)
        if extra:
            problems.append(f"{lang}: numbers not in the input: {extra}")
        low = text.lower()
        problems += [f"{lang}: not allowed ({p})" for p in BANNED if re.search(p, low)]
    if not re.search(r"[\u0900-\u097F]", out["hi"]):
        problems.append("hi: not in Devanagari")
    return problems


class Provider(Protocol):
    name: str

    def generate(self, system: str, user: str) -> str: ...


def get_provider() -> Provider | None:
    cfg = app_config()["summary"]
    choice = os.environ.get("LLM_PROVIDER", cfg["provider"]).lower()
    if choice == "openai_compatible" and os.environ.get("LLM_MODEL"):
        import httpx

        class OpenAICompat:
            name = "openai_compatible"

            def generate(self, system: str, user: str) -> str:
                url = os.environ.get("LLM_BASE_URL", "http://localhost:11434/v1").rstrip("/") + "/chat/completions"
                key = os.environ.get("LLM_API_KEY")
                r = httpx.post(url, timeout=cfg["timeout_s"], headers={"Authorization": f"Bearer {key}"} if key else {},
                               json={"model": os.environ["LLM_MODEL"], "temperature": 0, "max_tokens": cfg["max_tokens"],
                                     "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
                r.raise_for_status()
                return r.json()["choices"][0]["message"]["content"]
        return OpenAICompat()
    if choice == "anthropic":
        import anthropic

        class Claude:
            name = "anthropic"

            def __init__(self) -> None:
                self.client = anthropic.Anthropic(timeout=cfg["timeout_s"], max_retries=1)

            def generate(self, system: str, user: str) -> str:
                resp = self.client.beta.messages.create(
                    model=os.environ.get("LLM_MODEL", cfg["model"]), max_tokens=cfg["max_tokens"], system=system,
                    messages=[{"role": "user", "content": user}], output_config={"effort": "low"},
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default")
                if resp.stop_reason in ("refusal", "max_tokens"):
                    raise RuntimeError(f"stop_reason={resp.stop_reason}")
                return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        return Claude()
    return None


def _parse(raw: str) -> Any:
    raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip()
    return json.loads(raw[raw.find("{"): raw.rfind("}") + 1])


def monthly_summary(month: str, m: dict[str, Any], prev: dict[str, Any] | None,
                    provider: Provider | None = None) -> dict[str, Any]:
    f = facts(month, m, prev)
    provider = provider if provider is not None else get_provider()
    attempt: dict[str, Any] = {"provider": getattr(provider, "name", "none")}
    if provider is not None:
        try:
            out = _parse(provider.generate(SYSTEM, json.dumps(f, ensure_ascii=False)))
            problems = validate(out, f)
            if not problems:
                return {**out, "source": "llm", "facts": f}
            attempt["problems"] = problems
        except Exception as exc:  # any provider failure falls back to the template
            attempt["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
            log.warning("summary LLM failed: %s", attempt["error"])
    out = template(f)
    return {**out, "source": "template", "facts": f, "llm_attempt": attempt}
