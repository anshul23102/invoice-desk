"""Sanity checks on the generated test set. Run: .venv/bin/python generator/validate.py"""
import json
import os
import subprocess
import sys
from decimal import Decimal as D

sys.path.insert(0, os.path.dirname(__file__))
from render import STYLES, indian, western, vendor_view, _num  # noqa: E402
import specs  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
gt = json.load(open(os.path.join(ROOT, "ground_truth.json")))
sc_by_id = {s["id"]: s for s in specs.SCENARIOS}
fails, checks = [], 0


def text(path):
    r = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True)
    return r.stdout


def fmt(v, layout, cur):
    return _num(D(v), STYLES[layout], cur)


def check(ok, msg):
    global checks
    checks += 1
    if not ok:
        fails.append(msg)


for e in gt:
    f = os.path.join(ROOT, "invoices", e["file"])
    ex, dec = e["expected_extraction"], e["expected_decision"]
    check(os.path.exists(f), f"missing file {e['file']}")
    if dec["outcome"] == "failed":
        continue
    t = text(f)
    if e["variant"] == "format":
        continue
    if e["variant"] in ("scan", "degraded", "photo"):
        check(len(t.strip()) == 0, f"{e['file']}: scan has a text layer")
        continue
    if e["scenario"] == "U04_two_invoices_one_file":
        check("MLA/2026/122" in t and "TSL/NOV/0440" in t, "U04 missing both invoices")
        continue
    if ex is None:
        continue
    if e["variant"] == "hybrid_stale":
        check("18,000.00" in t and "13,000.00" not in t, f"{e['file']}: stale text layer wrong")
        continue
    if ex["invoice_number"]:
        check(ex["invoice_number"] in t, f"{e['file']}: invoice number not in text")
    cur = ex["currency"]
    for key in ("subtotal", "tax", "gross", "prepaid", "amount_due"):
        if ex.get(key):
            ok = fmt(ex[key], e["layout"], cur) in t
            if not ok and key == "tax":  # same-state vendors print CGST + SGST halves instead of one tax line
                ok = fmt(D(ex[key]) / 2, e["layout"], cur) in t
            check(ok, f"{e['file']}: {key} {ex[key]} not found in text")
    # arithmetic consistency unless the scenario is a deliberate mismatch
    sc_ = sc_by_id.get(e["scenario"], {})
    has_adj = any(k in sc_ for k in ("charges", "discount_pct", "auto_round", "tds_pct"))
    if ex.get("subtotal") and not has_adj and "ARITHMETIC_MISMATCH" not in dec["reason_codes"]:
        check(D(ex["subtotal"]) + D(ex["tax"]) == D(ex["gross"]), f"{e['file']}: subtotal+tax != gross")
    if "ARITHMETIC_MISMATCH" in dec["reason_codes"]:
        check(D(ex["subtotal"]) + D(ex["tax"]) != D(ex["gross"]), f"{e['file']}: mismatch scenario reconciles")

# --- ledger logic sanity (expected outcomes agree with PO balances) ---
pos = {p["po_number"]: p for p in specs.PURCHASE_ORDERS}
consumed = {}
for l in specs.LEDGER_SEED:
    consumed[l["po_number"]] = consumed.get(l["po_number"], D(0)) + D(l["pretax"])
bal = lambda po: D(pos[po]["lines"][0]["authorized_pretax"]) - consumed.get(po, D(0))
check(bal("PO-104") == D("100000"), "PO-104 start balance")
after_s01 = bal("PO-104") - D("60000")
check(after_s01 == D("40000"), "PO-104 balance after S01 must be 40,000")
check(D("45000") - after_s01 == D("5000"), "S02 overage must be 5,000")
check(bal("PO-121") == D("40000"), "PO-121 balance must be 40,000 (two 30,000 invoices cannot both clear)")
check(bal("PO-114") == D("15000") and D("13000") <= bal("PO-114") < D("18000"), "PO-114: 13,000 fits, 18,000 does not")
check(D(pos["PO-107"]["lines"][0]["unit_price"]) == D("4000"), "PO-107 unit rate")
check(bal("PO-110") == D("30000") and bal("PO-108") == D("70000"), "seeded balances")

# split integrity: every layout is wholly in dev or test
seen = {}
for e in gt:
    seen.setdefault(e["layout"], set()).add(e["split"])
check(all(len(v) == 1 for v in seen.values()), "a layout appears in both splits")

print(f"{checks} checks, {len(fails)} failed")
for m in fails:
    print("FAIL:", m)
sys.exit(1 if fails else 0)
