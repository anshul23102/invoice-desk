"""End-to-end evaluation: run every generated file through the real pipeline and compare with ground truth.
Usage: .venv313/bin/python tests/eval_run.py [--split dev|test] [--only substring]
"""
import json
import os
import sys
import time
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("PS1_DB", os.path.join(ROOT, "eval.db"))
os.environ.setdefault("PS1_UPLOADS", os.path.join(ROOT, "eval_uploads"))
from app import config, db, pipeline  # noqa: E402
import shutil  # noqa: E402

args = sys.argv[1:]
split = args[args.index("--split") + 1] if "--split" in args else None
only = args[args.index("--only") + 1] if "--only" in args else None

if os.path.exists(config.DB_PATH):
    os.remove(config.DB_PATH)
os.makedirs(config.UPLOAD_DIR, exist_ok=True)
db.seed()
gt = json.load(open(os.path.join(ROOT, "ground_truth.json")))

def order_key(e):
    return e["file"]

PREREQ = {"S02_over_balance_scan": "S01_clean_clearance__digital.pdf", "S18b_concurrent_split_b": "S18a_concurrent_split_a__digital.pdf"}


def run_file(name):
    src = os.path.join(ROOT, "invoices", name)
    dst = os.path.join(config.UPLOAD_DIR, name)
    shutil.copy(src, dst)
    rid = db.new_run(name, "", os.path.getsize(dst), dst)
    pipeline.process(rid, dst)
    return rid


rows, t_all = [], time.time()
for e in sorted(gt, key=order_key):
    if split and e["split"] != split:
        continue
    if only and only not in e["file"]:
        continue
    db.seed(reset_runs=False)                    # every file starts from the same ledger (scans of an invoice are not 'duplicates' of its digital twin)
    if e["scenario"] in PREREQ:
        run_file(PREREQ[e["scenario"]])
    t = time.time()
    rid = run_file(e["file"])
    run = db.get_run(rid)
    d, want = run["decision"] or {}, e["expected_decision"]
    ex, wx = run["extraction"] or {}, e["expected_extraction"] or {}
    outcome_ok = d.get("outcome") == want["outcome"] or (want["outcome"] == "one_of_group_cleared" and d.get("outcome") in ("cleared", "review"))
    reasons_ok = sorted(d.get("reason_codes", [])) == sorted(want["reason_codes"]) or want["outcome"] == "one_of_group_cleared"
    # critical field exact match
    fmis = []
    for k, wk in (("invoice_number", "invoice_number"), ("invoice_date", "invoice_date"), ("currency", "currency"), ("po_reference", "po_reference"),
                  ("subtotal", "subtotal"), ("tax", "tax"), ("gross", "gross"), ("prepaid", "prepaid"), ("amount_due", "amount_due")):
        if wx and wx.get(wk) is not None and str(ex.get(k)) != str(wx.get(wk)):
            fmis.append(f"{k}: got {ex.get(k)} want {wx.get(wk)}")
    rows.append(dict(file=e["file"], variant=e["variant"], split=e["split"], layout=e["layout"], outcome_ok=outcome_ok, reasons_ok=reasons_ok,
                     got=d.get("outcome"), got_reasons=d.get("reason_codes"), want=want["outcome"], want_reasons=want["reason_codes"],
                     fmis=fmis, secs=round(time.time() - t, 1), flags=d.get("flags")))
    mark = "OK " if outcome_ok and reasons_ok else "BAD"
    print(f"{mark} {e['file']:<58} {d.get('outcome'):<10} {','.join(d.get('reason_codes', [])):<34} {'; '.join(fmis)[:90]}", flush=True)

n = len(rows)
good = sum(r["outcome_ok"] and r["reasons_ok"] for r in rows)
print(f"\nDecision correct (outcome + reasons): {good}/{n}   fields all correct: {sum(not r['fmis'] for r in rows)}/{n}   total {time.time() - t_all:.0f}s")
false_clear = [r["file"] for r in rows if r["got"] == "cleared" and r["want"] not in ("cleared", "one_of_group_cleared")]
unneeded_hold = [r["file"] for r in rows if r["want"] == "cleared" and r["got"] != "cleared"]
print(f"INCORRECT CLEARANCES: {len(false_clear)} {false_clear}   unnecessary holds: {len(unneeded_hold)}")
by = defaultdict(lambda: [0, 0])
for r in rows:
    by[r["variant"]][1] += 1
    by[r["variant"]][0] += r["outcome_ok"] and r["reasons_ok"]
print("by variant:", {k: f"{v[0]}/{v[1]}" for k, v in by.items()})
json.dump(rows, open(os.path.join(ROOT, "eval_results.json"), "w"), indent=2)
if os.environ.get("PS1_BENCH_OUT") and not split and not only:
    from app import llm_reader, reading
    scen = {e["scenario"] for e in gt}
    json.dump(dict(
        date=time.strftime("%Y-%m-%d"), files=n, situations=len(scen), decisions_correct=good, fields_all_correct=sum(not r["fmis"] for r in rows),
        wrong_clearances=len(false_clear), unnecessary_holds=len(unneeded_hold), unnecessary_hold_files=unneeded_hold, wrong_clearance_files=false_clear,
        ocr=reading.ocr_engine(), second_reader=bool(llm_reader.available()), by_variant={k: dict(correct=v[0], total=v[1]) for k, v in by.items()},
        note="Synthetic invoices generated for this project. Every file is run from the same starting ledger. 'Wrong clearance' means the app cleared an invoice that should have been held.",
    ), open(os.environ["PS1_BENCH_OUT"], "w"), indent=2)

fl = Counter(f for r in rows for f in (r["flags"] or []))
print("reader flags:", {k: v for k, v in fl.items() if k in ("READERS_AGREE", "LLM_PRIMARY", "LLM_DISCARDED", "SECOND_READER_UNAVAILABLE", "OCR_AMOUNT_REPAIRED", "TEXT_LAYER_CONFLICT")})
print("disputes:", [r["file"] for r in rows if "READER_DISAGREEMENT" in (r["got_reasons"] or [])])
