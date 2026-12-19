# Hisaab: a UPI bookkeeping and tax assistant for small vendors

Street vendors and small shops take dozens of UPI payments a day but keep no books. This assistant turns
those payments into simple daily and monthly books, lets the vendor add cash sales in plain words
(English, Hinglish or Hindi), shows GST and income-tax guidance, and can produce a sales statement the
vendor chooses to share with a lender as proof of income.

> **Synthetic data, unchecked tax rules.** All demo data is made up. The tax rules in
> [`config/rules.yaml`](config/rules.yaml) were collected in December 2026 from secondary sources and
> **have not been checked by a chartered accountant**. The assistant gives guidance and drafts only;
> **it never files or pays anything.**

## What it does

| Part | What it does | Safeguards |
|---|---|---|
| **Categoriser** (`categorise.py`) | Sorts each UPI payment: sale, refund, stock purchase, running cost, loan EMI, personal spend, own-account transfer, personal money, round trip | Rules with a plain reason for each; uncertain items go to a "please check" list; the vendor's corrections always win. **Money that comes in and goes back to the same person is never counted as sales**, which blocks the simplest way to inflate income |
| **Quick entries** (`entries.py`) | "cash sale 1200", "aaj 1500 cash bikri", "नकद बिक्री ८००", "maal 2k", "rent 2000" become cash entries | Never guesses: no amount, or unclear sale vs purchase, means it asks |
| **Books** (`ledger.py`) | Daily, monthly and financial-year totals: sales (UPI + cash), stock, costs, EMI, kept | Every total is a plain sum of listed items |
| **Tax guidance** (`tax.py`) | GST: not needed for sellers of only exempt goods (such as fresh vegetables); otherwise turnover vs the Rs 40 lakh limit, with a projection and the month it may be crossed. Income tax: minimum business income under the presumptive scheme (6% of digital, 8% of cash receipts). Due dates. Draft CMP-08 figures for composition traders | Rules in config with sources and date; every answer carries the disclaimer; `files_anything` is always false |
| **Monthly summary** (`summary.py`) | A short message in English and Hindi | Template by default; an optional LLM is checked: numbers must come from the books, no "no tax"/"don't need to file" promises, no advice to hide income or split payments |
| **Income proof** (`proof.py`) | Monthly sales statement for a named lender: UPI sales in full, declared cash at 50% until verified, plausibility checks | Needs a separate `share_with_lender` consent; totals only, no transactions or customer details |

## How it links to the cash-flow credit work

* **Proof of income for the score.** The statement includes a `vendorscore_verified_sales` block in the shape of
  the vendorscore `/score` `verified_sales` input (Phase 2c in Anudeep's version), proposing a new source,
  `bookkeeping_records`. This is how a cash-heavy seller, whom the score treats unfairly, can show their real sales.
* **Same safety patterns**, reimplemented here in simplified form: consent records with a purpose
  (`bookkeeping`, `share_with_lender`) and immediate withdrawal; a keyed (HMAC), hash-chained audit log that
  holds no amounts or IDs; API keys; demo mode off by default; secrets required outside demo mode.
* **Fraud signal.** Round-trip detection is the first piece of the "fake transaction history" detector from the
  use-case list.

No code was copied from the vendorscore repositories; this is a separate package (`bookkeeper`).

## Run it

```bash
cd upi-bookkeeping
python3.11 -m venv .venv && . .venv/bin/activate
make install
make test          # 33 tests
make demo          # prints http://127.0.0.1:8100/#token=ubk_...  open it
```

The demo has three synthetic vendors: a vegetable seller (exempt goods, loan EMI), a kirana shop heading
towards the GST limit, and a tea stall with friends' money sent back and transfers from her own account.

Optional LLM for the summary: `LLM_PROVIDER=openai_compatible LLM_MODEL=qwen2.5:7b` (local Ollama) or
`LLM_PROVIDER=anthropic` with `ANTHROPIC_API_KEY`. Without one, the template is used.

## API (all need `Authorization: Bearer <key>` except `/`, `/health`, `/rules`)

| Method | Path | Purpose |
|---|---|---|
| POST | `/consents` | Record consent: `vendor_id`, `purpose` (`bookkeeping` or `share_with_lender`), `evidence`, `recipient` |
| POST | `/consents/{id}/withdraw` | Withdraw at once; withdrawing `bookkeeping` deletes the vendor's books |
| PUT | `/vendors/{id}/profile` | Business type, goods sold, GST status, own UPI IDs (hashed) |
| POST | `/vendors/{id}/transactions` | UPI transactions; customer UPI IDs are hashed on arrival |
| POST | `/vendors/{id}/entries` | Quick entry: `{text, date}` |
| POST | `/vendors/{id}/corrections` | Change a transaction's category |
| GET | `/vendors/{id}/books`, `/tax`, `/tax/composition-draft`, `/summary` | Views (need the `bookkeeping` consent id) |
| POST | `/vendors/{id}/income-statement` | Statement for the lender named in a `share_with_lender` consent |
| GET | `/audit/tail` | Audit entries with a chain check |

## Limitations and open questions

* **Tax rules must be checked by a chartered accountant**, including state-specific thresholds, whether a
  particular trader's goods are exempt, the composition rate, and due dates under the Income-tax Act, 2025.
* **Exempt vs taxable sales are not split.** A mixed seller's turnover is treated as fully counting towards the
  GST limit (correct) and as fully taxable in the composition draft (likely too high). An item-level split needs
  sales by product, which UPI does not show.
* **Self-declared cash is unverified**, which is why it counts at 50% for lenders. Bank statements via Account
  Aggregator would be the next source.
* **Categories are rule-based** and tuned on synthetic patterns. Real narrations and merchant flags vary by
  payment app; expect more "please check" items at first.
* **Storage is in memory** in this prototype; a restart loses books. A real service needs an encrypted database.
* **Voice entry is not built**; the text parser is the base for it.
* Open questions: will vendors keep adding cash entries? Who pays: the vendor, a payment app, or a lender? Would a
  lender accept these statements, and with what haircut?
