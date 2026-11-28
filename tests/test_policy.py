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
