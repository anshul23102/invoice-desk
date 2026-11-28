# Invoice Desk (PS-1): how to run it

## Run the app
```
cd /Users/aj.ts1758/zamp-ps1
.venv313/bin/uvicorn app.main:app --port 8780
```
Open http://localhost:8780. Reset the ledger and clear runs from the Rules page ("Reset demo data").
Set `PS1_STAGE_DELAY=0.4` to pace the live view for a recording (default 0 = full speed).

## What is in `app/`
| File | Job |
|---|---|
| `ingest.py` | turns ANY upload (PDF, photos, HEIC, Word, Excel, CSV, HTML, text, .eml, ZIP) into a PDF; type decided from file bytes |
| `reading.py` | file triage (PDF? locked? truncated?), native text per page, OCR (Apple Vision, `ocr/vision_ocr.swift`) |
| `rule_reader.py` | label-based field extraction with evidence; same output schema an LLM reader would produce |
| `verify.py` | text-layer vs pixel cross-check; repairs OCR slips (rupee sign read as a digit) only if arithmetic then reconciles |
| `policy.py` | the deterministic decision layer (no AI). Order of checks is documented in the file and on the Rules page |
| `commit.py` | the only writer of the ledger; re-runs the policy inside a write lock |
| `pipeline.py` | stage runner; every stage writes a DB event that the live screen streams |
| `db.py` | SQLite schema, seed, balances |
| `main.py`, `static/` | API (SSE for the live view) and the five screens |

## Tests
```
.venv313/bin/python -m pytest tests -q          # policy vs ground truth for every scenario, concurrency, idempotency
.venv313/bin/python tests/eval_run.py           # all 59 files through the real pipeline (--split dev|test)
```
Regenerate test data: `.venv/bin/python generator/build.py` (see README.md for the scenarios).

## Latest results (2026-11-26)
- Policy with perfect extraction: 34/34 tests pass, including two invoices racing for one balance (exactly one clears) and the same invoice submitted twice (charged once).
- End to end, all 59 files: 56/59 decisions match. Digital PDFs 35/35. **Incorrect clearances: 0.**
- The 3 misses are blurry "degraded" or dense multi-page scans that the rule reader cannot read; each fails safe to "needs review".
- Caveat: the rule reader was tuned using failures from every layout, so the dev/test split is no longer a clean hold-out. Treat these numbers as optimistic until it is run on layouts it has never seen.

## Not built yet
1. LLM reader (vision) and the second-reader re-check of disputed crops. Interface is ready (same extraction schema); no API key is configured here.
2. OCR on Linux. Apple Vision only runs on a Mac; a hosted deployment needs a Tesseract (or similar) adapter in `reading.ocr_png`.
3. Hosting (the submission needs a public live link) and the 5-minute demo recording.


## Added 2026-11-27: any file type, real-world invoice variety
- Upload accepts PDF, JPG/PNG/HEIC/WebP/TIFF/GIF/BMP, Word/ODT/RTF, Excel/CSV, PowerPoint, text/HTML, .eml (uses the invoice attachment, else the body), ZIP. Select several files to combine them as pages of one invoice.
- Sideways/upside-down pages are turned upright; blank or unreadable images fail with a clear message.
- Arithmetic understands discounts, freight/packing, round-off, TDS deductions, whole-rupee amounts ("45,000/-"), EU number format, USD/EUR/GBP.
- Fewer false alarms: buyer with another state's GST registration, vendor-name variants, PO printed as "PO145" or "148", PO-line matching by wording, unit-rate rounding tolerance, missing subtotal derived (flagged), currency inferred (flagged).
- Both readers are compared field by field; if the chosen reading of an identity field (vendor, tax ID, bank account) does not match our records, the other reader's value is tried before raising an alarm.
- Test set is now 95 files (`generator/build.py`): the same invoice in 17 file formats, plus scenarios R01-R10 and layouts L9 (US), L10 (whole rupee), L11 (EU).
