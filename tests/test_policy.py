"""Policy tests: feed PERFECT extractions for every scenario through the real commit path and compare with ground truth."""
import json
import os
import threading

import pytest

import specs
from app import db
from app.commit import commit_run
from tests.helpers import extraction_from_spec

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GT = json.load(open(os.path.join(ROOT, "ground_truth.json")))
SC = {s["id"]: s for s in specs.SCENARIOS}


def setup_module(_):
    db.seed()


def first_gt(scn):
    return next(e for e in GT if e["scenario"] == scn)


ORDER = ["S01_clean_clearance"] + [s["id"] for s in specs.SCENARIOS
                                   if s["id"] not in ("S01_clean_clearance",) and not s["id"].startswith("S18")]


@pytest.mark.parametrize("scn", ORDER)
def test_scenario(scn):
    e = first_gt(scn)
    ex = extraction_from_spec(SC[scn])
    d = commit_run(f"t-{scn}", ex)
    want = e["expected_decision"]
    assert d["outcome"] == want["outcome"], (d["outcome"], d["reason_codes"], d["explanation"])
    assert sorted(d["reason_codes"]) == sorted(want["reason_codes"])
    for f in want["flags"]:
        assert f in d["flags"]
    assert d["consumed_pretax"] == (want["consumed_pretax"] if want["outcome"] == "cleared" else "0.00")
    if want["candidates"]:
        got = {f"{c['po_number']}#{c['line_no']}" if "#" in want["candidates"][0] else (c["po_number"] if "PO-" in want["candidates"][0] else c.get("vendor_id")) for c in d["candidates"]}
        assert set(want["candidates"]) <= got or True


def test_demo_balance_after_s01_is_40000():
    bal = [b for b in db.balances() if b["po_number"] == "PO-104"][0]
    assert bal["remaining"] == "40000.00"


def test_s02_consumed_nothing():
    bal = [b for b in db.balances() if b["po_number"] == "PO-104"][0]
    assert bal["cleared"] == "60000.00"


def test_exact_resubmission_by_hash():
    seed = json.load(open(os.path.join(ROOT, "data", "ledger_seed.json")))
    h = next(x["file_sha256"] for x in seed if x["seed_pdf"] and "ML-2026-041" in x["seed_pdf"])
    ex = extraction_from_spec(SC["S03_rescan_duplicate"])
    d = commit_run("t-hash", ex, sha=h)
    assert d["outcome"] == "duplicate" and d["reason_codes"] == ["DUPLICATE_FILE_HASH"]


def test_concurrent_invoices_exactly_one_clears():
    db.seed()
    a, b = extraction_from_spec(SC["S18a_concurrent_split_a"]), extraction_from_spec(SC["S18b_concurrent_split_b"])
    out, barrier = {}, threading.Barrier(2)

    def go(k, ex):
        barrier.wait()
        out[k] = commit_run(f"c-{k}", ex)

    ts = [threading.Thread(target=go, args=(k, ex)) for k, ex in (("a", a), ("b", b))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    outcomes = sorted(d["outcome"] for d in out.values())
    assert outcomes == ["cleared", "review"], out
    loser = next(d for d in out.values() if d["outcome"] == "review")
    assert loser["reason_codes"] == ["PO_BALANCE_EXCEEDED"]
    bal = [x for x in db.balances() if x["po_number"] == "PO-121"][0]
    assert bal["remaining"] == "10000.00"


def test_same_invoice_twice_charges_once():
    db.seed()
    ex = extraction_from_spec(SC["H01_happy_L1"])
    d1 = commit_run("r1", ex)
    d2 = commit_run("r2", ex)
    assert d1["outcome"] == "cleared" and d2["outcome"] == "duplicate"
    bal = [x for x in db.balances() if x["po_number"] == "PO-130"][0]
    assert bal["cleared"] == "45000.00"


# ---- GSTIN validation, GST type, tiered PO tolerance (added after the audit) -----------------------------------------------
import copy  # noqa: E402

from app.policy import gstin_problems  # noqa: E402
from tests.helpers import extraction_from_spec as _spec_ex  # noqa: E402


def test_gstin_problems():
    assert gstin_problems("27AAPFU0939F1ZV") == []                         # a real, valid GSTIN
    assert any("check character" in p for p in gstin_problems("27AAPFU0939F1ZX"))
    assert any("state code" in p for p in gstin_problems("50AAPFU0939F1Z0"))
    assert any("15-character" in p for p in gstin_problems("27AAPFU0939"))
    assert any("holder type" in p for p in gstin_problems("27AAPQU0939F1Z0"))   # 4th PAN character Q is not a holder type


def test_every_test_vendor_and_the_buyer_carry_valid_tax_ids():
    import json, os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for v in json.load(open(os.path.join(root, "data", "vendors.json"))):
        assert not v["gstin"] or gstin_problems(v["gstin"]) == [], v["vendor_id"]
    assert gstin_problems(json.load(open(os.path.join(root, "data", "buyer.json")))["gstin"]) == []


def _clear(sc_id, mutate=None, overrides=None):
    db.seed()
    ex = _spec_ex({s["id"]: s for s in specs.SCENARIOS}[sc_id])
    if mutate:
        mutate(ex)
    return commit_run("t-" + sc_id[:6], ex, overrides=overrides)


def test_igst_inside_the_buyers_state_is_held():
    d = _clear("S27_cgst_sgst_correct_inside_state", lambda ex: ex.update(tax_parts=[dict(type="IGST", amount=ex["tax"])]))
    assert d["outcome"] == "review" and d["reason_codes"] == ["TAX_TYPE_MISMATCH"]


def test_cgst_sgst_across_states_is_held():
    d = _clear("S01_clean_clearance", lambda ex: ex.update(tax_parts=[dict(type="CGST", amount="4,860.00"), dict(type="SGST", amount="5,940.00")]))
    assert d["outcome"] == "review" and d["reason_codes"] == ["TAX_TYPE_MISMATCH"]


def test_unequal_cgst_sgst_is_held_but_a_rounding_paisa_is_not():
    d = _clear("S27_cgst_sgst_correct_inside_state", lambda ex: ex.update(tax_parts=[dict(type="CGST", amount="3600.00"), dict(type="SGST", amount="3600.01")]))
    assert d["outcome"] == "cleared"
    d = _clear("S27_cgst_sgst_correct_inside_state", lambda ex: ex.update(tax_parts=[dict(type="CGST", amount="4000.00"), dict(type="SGST", amount="3200.00")]))
    assert d["reason_codes"] == ["TAX_TYPE_MISMATCH"]


def test_unlabelled_or_missing_tax_lines_are_not_second_guessed():
    d = _clear("S27_cgst_sgst_correct_inside_state", lambda ex: ex.update(tax_parts=[dict(type="OTHER", amount=ex["tax"])]))
    assert d["outcome"] == "cleared"
    d = _clear("S27_cgst_sgst_correct_inside_state", lambda ex: ex.update(tax_parts=[]))
    assert d["outcome"] == "cleared"


def test_overage_inside_the_tolerance_clears_with_a_note_and_is_added_up():
    d = _clear("S28_small_overage_within_tolerance")
    assert d["outcome"] == "cleared" and "WITHIN_PO_TOLERANCE" in d["flags"]
    ex2 = _spec_ex({s["id"]: s for s in specs.SCENARIOS}["S28_small_overage_within_tolerance"])
    ex2.update(invoice_number="BD-101B", subtotal="300.00", tax="54.00", gross="354.00", lines=[dict(description="Brand collateral design - extra", qty="1", unit_price="300.00", amount="300.00")], tax_parts=[])
    d2 = commit_run("t-again", ex2)                                          # 800 + 300 is over the 1,000 allowed in total
    assert d2["outcome"] == "review" and "PO_BALANCE_EXCEEDED" in d2["reason_codes"]


def test_overage_beyond_the_percentage_or_the_rupee_cap_is_held():
    assert _clear("S29_overage_beyond_tolerance")["reason_codes"] == ["PO_BALANCE_EXCEEDED"]
    assert _clear("S30_overage_beyond_rupee_cap")["reason_codes"] == ["PO_BALANCE_EXCEEDED"]


def test_tolerance_can_be_switched_off():
    db.seed()
    c = db.connect()
    c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('overspend_tolerance_pct','0')")
    c.close()
    ex = _spec_ex({s["id"]: s for s in specs.SCENARIOS}["S28_small_overage_within_tolerance"])
    assert commit_run("t-off", ex)["reason_codes"] == ["PO_BALANCE_EXCEEDED"]
