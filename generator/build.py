"""Generate the PS-1 test set: invoices, reference data, ground truth, manifest, TEST_DATA.md.

Run:  .venv/bin/python generator/build.py
"""
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
from decimal import Decimal as D

sys.path.insert(0, os.path.dirname(__file__))
import specs  # noqa: E402
from render import compute, money, render_digital, render_variant, STYLES, vendor_view, _num  # noqa: E402
import formats  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INV = os.path.join(ROOT, "invoices")
DATA = os.path.join(ROOT, "data")
SEED = os.path.join(DATA, "seed_invoices")
for d_ in (INV, SEED):
    shutil.rmtree(d_, ignore_errors=True)
    os.makedirs(d_)


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def resolve(sc):
    sc = dict(sc)
    if sc["lines"] == "MULTIPAGE":
        sc["lines"] = [(specs.TASKS[i], "998314", D(specs.TASK_HOURS[i]), D(2000)) for i in range(24)]
    return sc


def s2(x):
    return None if x is None else f"{x:.2f}"


def expected_extraction(sc):
    calc = compute(sc)
    v = None if sc["vendor"] == "UNKNOWN" else sc["vendor"]
    if "AMBIGUOUS_VENDOR" in sc["reasons"]:
        v = None
    is_note = sc["doc_type"] == "Delivery Note"
    incl = bool(sc.get("tax_inclusive"))
    return dict(
        document_type=sc["doc_type"], vendor_id=v, invoice_number=sc["number"], invoice_date=sc["date"].isoformat(),
        currency=sc["currency"], po_reference=sc["po"], line_count=len(calc["lines"]),
        subtotal=None if (is_note or incl) else s2(calc["subtotal"]),
        derived_pretax=s2(calc["taxable"]) if incl else None,
        tax=None if (is_note or incl) else s2(calc["tax"]),
        gross=None if is_note else s2(calc["gross"]),
        prepaid=s2(calc["advance"]) if calc["advance"] else None,
        amount_due=s2(calc["due"]) if calc["advance"] else None,
        printed_bank_account=(sc.get("bank_override") or vendor_view(sc)["bank"])["account_no"],
        buyer_name=(sc.get("buyer_override") or specs.BUYER)["name"],
    )


gt, manifest = [], []


def add(sc, variant, fname, seed_idx):
    path = os.path.join(INV, fname)
    render_variant(sc, variant, path, seed=1000 + seed_idx)
    split = "test" if sc["layout"] in specs.TEST_LAYOUTS else "dev"
    entry = dict(
        file=fname, scenario=sc["id"], variant=variant, layout=sc["layout"], split=split, group=sc["group"],
        sequence=sc["seq"], depends_on=sc.get("depends_on"), description=sc["desc"],
        expected_extraction=expected_extraction(sc),
        expected_decision=dict(outcome=sc["outcome"], reason_codes=sc["reasons"], flags=sc["flags"],
                               consumed_pretax=sc["consumed"], next_action=sc["next"],
                               candidates=sc.get("candidates", [])),
        sha256=sha(path),
    )
    gt.append(entry)
    return path


# ---- seed invoices (already cleared in the ledger) -------------------------
seed_hash = {}
for sc in specs.SEED_INVOICES:
    sc = resolve(sc)
    sc.setdefault("currency", "INR")
    p = os.path.join(SEED, sc["id"] + ".pdf")
    render_digital(sc, p)
    seed_hash[f"seed_invoices/{sc['id']}.pdf"] = sha(p)

# ---- main scenarios ---------------------------------------------------------
n = 0
for raw in specs.SCENARIOS:
    sc = resolve(raw)
    for variant in sc["variants"]:
        n += 1
        add(sc, variant, f"{sc['id']}__{variant}.pdf", n)

# ---- exact resubmission of the seeded invoice (same bytes, so same file hash) ---
exact = "S03b_exact_resubmission__digital.pdf"
shutil.copy(os.path.join(SEED, "ML-2026-041.pdf"), os.path.join(INV, exact))
seed_sc = resolve(specs.SEED_INVOICES[0])
gt.append(dict(file=exact, scenario="S03b_exact_resubmission", variant="digital", layout="L8", split="test", group=None,
               sequence=None, depends_on=None,
               description="Byte-identical resubmission of a cleared invoice: caught by file hash before any reading.",
               expected_extraction=expected_extraction(dict(seed_sc, reasons=[], doc_type="Invoice")),
               expected_decision=dict(outcome="duplicate", reason_codes=["DUPLICATE_FILE_HASH"], flags=[],
                                      consumed_pretax="0.00", next_action="Link to earlier record; consume 0.00.",
                                      candidates=[]),
               sha256=sha(os.path.join(INV, exact))))

# ---- unreadable / unsupported / multi-document files ---------------------------------
H = {resolve(x)["id"]: resolve(x) for x in specs.SCENARIOS}
base = H["H02_happy_L2"]
enc = "U01_encrypted_pdf__digital.pdf"
render_digital(base, os.path.join(INV, enc), encrypt="secret123")
trunc = "U02_truncated_pdf__digital.pdf"
tmp = os.path.join(INV, "_tmp.pdf")
render_digital(H["H04_happy_L4"], tmp)
b = open(tmp, "rb").read()
open(os.path.join(INV, trunc), "wb").write(b[: int(len(b) * 0.55)])
os.remove(tmp)
notpdf = "U03_not_a_pdf__digital.pdf"
from PIL import Image  # noqa: E402
open(os.path.join(INV, notpdf), "wb").write(bytes((i * 131 + 17) % 256 for i in range(4096)) + b"\x00\xff")  # binary junk named .pdf
multi = "U04_two_invoices_one_file__digital.pdf"
t1, t2 = os.path.join(INV, "_a.pdf"), os.path.join(INV, "_b.pdf")
render_digital(H["H03_happy_L3"], t1)
render_digital(H["H05_happy_L5"], t2)
subprocess.run(["pdfunite", t1, t2, os.path.join(INV, multi)], check=True)
os.remove(t1)
os.remove(t2)

def extra(fname, scen, layout, desc, outcome, reasons, nxt, extraction=None):
    gt.append(dict(file=fname, scenario=scen, variant="digital", layout=layout,
                   split="test" if layout in specs.TEST_LAYOUTS else "dev", group=None, sequence=None, depends_on=None,
                   description=desc, expected_extraction=extraction,
                   expected_decision=dict(outcome=outcome, reason_codes=reasons, flags=[], consumed_pretax="0.00",
                                          next_action=nxt, candidates=[]),
                   sha256=sha(os.path.join(INV, fname))))

extra(enc, "U01_encrypted_pdf", "L2", "Password-protected PDF.", "failed", ["UNREADABLE_ENCRYPTED"],
      "Ask the sender for an unlocked copy.")
extra(trunc, "U02_truncated_pdf", "L4", "PDF cut off mid-file (45% missing).", "failed", ["UNREADABLE_CORRUPT"],
      "Ask the sender to resend; the totals page may be missing.")
extra(notpdf, "U03_not_a_pdf", "L1", "Binary junk with a .pdf extension (not any supported type).", "failed", ["UNSUPPORTED_FILE"],
      "Reject with a clear message; do not retry the model.")
extra(multi, "U04_two_invoices_one_file", "L3", "Two different vendors' invoices merged into one PDF.", "review",
      ["MULTIPLE_DOCUMENTS"], "Ask the sender to upload each invoice separately.")

# ---- the same invoice in every file format ------------------------------------------------------------------
s01 = resolve(next(x for x in specs.SCENARIOS if x["id"] == "S01_clean_clearance"))
tmp_pdf = os.path.join(INV, "_s01.pdf")
render_digital(s01, tmp_pdf)
fmt_dir = os.path.join(INV, "_fmt")
os.makedirs(fmt_dir, exist_ok=True)
for fname in formats.make(s01, tmp_pdf, fmt_dir):
    final = "S01_format_" + fname[2:]
    shutil.move(os.path.join(fmt_dir, fname), os.path.join(INV, final))
    blank = "blank" in fname
    entry = dict(file=final, scenario="S01_format_" + os.path.splitext(fname[2:])[0], variant="format", layout="L5",
                 split="dev", group=None, sequence=None, depends_on=None,
                 description=("A blank image: nothing to read." if blank else "The S01 invoice delivered as " + fname.split(".")[-1].upper() + (" (rotated)" if "sideways" in fname or "upside" in fname else "") + "."),
                 expected_extraction=None if blank else expected_extraction(s01),
                 expected_decision=dict(outcome="failed" if blank else "cleared", reason_codes=["UNREADABLE_NO_TEXT"] if blank else [],
                                        flags=[], consumed_pretax="0.00" if blank else "60000.00",
                                        next_action="Ask for a clearer copy." if blank else "Reserve 60,000.00 pre-tax against PO-104.", candidates=[]),
                 sha256=sha(os.path.join(INV, final)))
    gt.append(entry)
os.remove(tmp_pdf)
shutil.rmtree(fmt_dir, ignore_errors=True)

# ---- reference data ---------------------------------------------------------------------------
def dump(name, obj):
    json.dump(obj, open(os.path.join(DATA, name), "w"), indent=2, ensure_ascii=False)

ledger = []
for e in specs.LEDGER_SEED:
    e = dict(e)
    e["file_sha256"] = seed_hash.get(e["seed_pdf"]) if e["seed_pdf"] else None
    ledger.append(e)
dump("vendors.json", list(specs.VENDORS.values()))
dump("purchase_orders.json", specs.PURCHASE_ORDERS)
dump("ledger_seed.json", ledger)
dump("buyer.json", specs.BUYER)
dump("policy.json", specs.POLICY)
json.dump(gt, open(os.path.join(ROOT, "ground_truth.json"), "w"), indent=2, ensure_ascii=False)

with open(os.path.join(ROOT, "manifest.csv"), "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["file", "scenario", "variant", "layout", "split", "outcome", "reasons", "flags", "consumed_pretax"])
    for e in gt:
        d = e["expected_decision"]
        w.writerow([e["file"], e["scenario"], e["variant"], e["layout"], e["split"], d["outcome"],
                    "|".join(d["reason_codes"]), "|".join(d["flags"]), d["consumed_pretax"]])

order = dict(
    note="Reset the ledger from data/ledger_seed.json before each full run.",
    independent="every file except those listed in sequences / concurrent",
    sequences=[["S01_clean_clearance__*", "S02_over_balance_scan__*"]],
    concurrent=[["S18a_concurrent_split_a__digital.pdf", "S18b_concurrent_split_b__digital.pdf"]],
)
dump("run_order.json", order)

print(f"files: {len(gt)}  ->  {INV}")


# ---- README (regenerated each build) -------------------------------------------------------------
by_sc = {}
for e in gt:
    by_sc.setdefault(e["scenario"], []).append(e)
rows = []
for scn, es in by_sc.items():
    e0 = es[0]
    d = e0["expected_decision"]
    rows.append(f"| {scn} | {e0['layout']}/{e0['split']} | {', '.join(x['variant'] for x in es)} | **{d['outcome']}** | "
                f"{', '.join(d['reason_codes'] + d['flags']) or '-'} | {e0['description']} |")
readme = f"""# PS-1 invoice test set (synthetic)

Everything here is made up. Generated by `generator/build.py`; check with `generator/validate.py`.

## Folders
- `invoices/` - {len(gt)} PDFs to upload. File name = `<scenario>__<variant>.pdf`.
- `data/vendors.json` - approved vendor master (aliases, tax IDs, bank details, status).
- `data/purchase_orders.json` - POs with lines and authorised pre-tax amounts.
- `data/ledger_seed.json` - what is already cleared before any run. **Reset to this before every full run.**
- `data/seed_invoices/` - originals of already-cleared invoices (for duplicate/revision comparison).
- `data/policy.json`, `data/buyer.json`, `data/run_order.json` - rules, buyer identity, ordering notes.
- `ground_truth.json` - per file: expected extracted fields and expected decision. `manifest.csv` - same, flat.

## Variants
digital (clean text PDF) | scan (image only) | degraded (low-res, blur, noise, stain, fold) |
photo (perspective, vignette) | hybrid_stale (image page plus a hidden text layer with WRONG amounts).

## Dev / test split
Layouts L1-L5 are `dev` (tune on these). L6-L8 are `test` (never tune on these). A layout is never in both.

## Order matters in three places
1. `S01` must be processed before `S02` (PO-104: 1,00,000 -> 40,000 left -> S02's 45,000 is over by 5,000).
2. `S18a` and `S18b` are submitted at the same time; exactly one may clear (PO-121 has 40,000 left).
3. Reset the ledger between full runs.

## Scenarios
| Scenario | Layout/split | Variants | Expected | Reasons / flags | What it tests |
|---|---|---|---|---|---|
""" + "\n".join(rows) + "\n"
open(os.path.join(ROOT, "TEST_DATA.md"), "w").write(readme)
print("README written")
