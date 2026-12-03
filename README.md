# Invoice Desk

An invoice goes in (PDF, phone photo, Word, Excel, e-mail, ZIP). A decision comes out: **cleared**, **needs review**, **duplicate** or **couldn't read**, with the reason in plain words and every step visible as it runs.

Live: https://invoice-desk-hexx.onrender.com (free host: the first request after idle takes about a minute to wake, and a scanned page takes about a minute to read)

Built for the Zamp AI Solutions Analyst case study, problem PS-1 (invoice processing, from PDF to decision). All invoices, vendors and purchase orders in this repo are synthetic.

## Try it in three steps
On the home page, press **Run it** on each starter in order:
1. A clean invoice clears and reserves ₹60,000 on PO-104.
2. A photographed invoice for ₹45,000 on the same PO is held: only ₹40,000 is left.
3. An invoice with new bank details is held until someone calls the vendor on a number you already have.

## How it decides
AI reads; fixed rules decide. The same facts always get the same decision (the AI reading a blurry scan can vary; the rules never do).

1. **Read.** Embedded text where it exists, OCR where it does not (Tesseract; Apple Vision on a Mac), plus a second reader (Gemini) on the page images.
2. **Cross-check.** Every amount the AI reports must also appear in the page text, and the totals must add up. If the two readers disagree and both are internally consistent, a person decides.
3. **Ten ordered checks.** Document type, required fields, arithmetic and GST type (CGST+SGST inside a state, IGST across states), buyer, vendor, bank details, duplicates, PO match, unit price, PO balance. The PO balance is tracked pre-tax, with reservations, so a vendor splitting one PO across invoices cannot overspend it.
4. **Commit.** Clearances are written under a database write lock, so two invoices arriving together cannot both spend the same balance.
5. **Explain.** A plain-language reason, the next action, a draft message to the vendor or procurement, a printable decision memo and a JSON case file.

Edge cases it handles on purpose: over-budget scans, re-scanned and re-formatted duplicates, revised invoices with the same number, missing PO numbers (it asks, then remembers the answer), unit-rate mismatches, totals that do not add up, changed bank details, scans whose hidden text layer lies, credit and delivery notes, foreign currency, tax-inclusive totals, TDS and advances, the wrong GST type for the place of supply, and a small overrun of a PO line (inside a 1% / ₹5,000 tolerance it clears with a note; beyond it, it is held). It never learns bank-change or overspend approvals.

## Measured results
104 test invoices across 74 situations, run end to end with the hosted configuration (Tesseract plus Gemini): **99 decided exactly right, none wrongly cleared, 2 unnecessary holds.** The 5 misses are safe holds on blurry or degraded scans, where the AI reading can vary from run to run; all 55 clean digital PDFs are correct. Reproduce with `tests/eval_run.py`. These numbers were measured on a laptop; the free host has a fraction of a CPU and is slower, not different in what it decides.

## Run it locally
```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --port 8780
```
Set `GEMINI_API_KEY` in `.env` to enable the second reader (free tier is limited to about 5 requests a minute; without a key the rule reader runs alone and holds anything it is unsure about). Install `tesseract-ocr` for scans.

```
python -m pytest -q                # 106 tests: every scenario against ground truth, concurrency, idempotency
python tests/eval_run.py           # all 104 files through the real pipeline
```

## Connect it to other systems
REST (`POST /api/v1/invoices`), a signed webhook, CSV and case-file exports, and an MCP tool server (`mcp_server.py`) that can submit invoices and read decisions but cannot approve or pay. See the Integrate page.

## Layout
- `app/` the pipeline, rules, API and the single-page UI (`app/static/`)
- `data/` vendor master, purchase orders, starting ledger, benchmark result
- `invoices/` the 104 synthetic test files; `TEST_DATA.md` describes them
- `tests/` policy, learning, duplicate and memo tests plus the end-to-end evaluation
- `generator/` builds the test invoices and ground truth

## Limits, stated plainly
- The test set is synthetic. Real vendor invoices will find cases it has not seen; it is built to hold and ask rather than guess.
- Very blurry scans depend on the AI reader being available; when it is busy or down, those are held for review.
- The free host forgets its disk when it sleeps. It reloads 12 recorded example runs on wake so the dashboard is not blank.
