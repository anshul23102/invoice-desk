"""The learning loop: a reviewer's answer to a question the rules could not settle is remembered; money/fraud approvals are not."""
import copy

import specs
from app import db, learning
from app.commit import commit_run
from tests.helpers import extraction_from_spec

SC = {s["id"]: s for s in specs.SCENARIOS}


def setup_function(_):
    db.seed()


def approve(rid, ex, d, ov):
    d2 = commit_run(rid, ex, overrides=ov)
    assert d2["outcome"] == "cleared", d2["explanation"]
    return learning.learn_from_review(rid, ex, d2, ov, d["reason_codes"])


def test_missing_po_is_learned_and_next_invoice_clears_alone():
    ex1 = extraction_from_spec(SC["S05_missing_po_reference"])
    d1 = commit_run("r1", ex1)
    assert d1["outcome"] == "review" and d1["reason_codes"] == ["PO_REFERENCE_MISSING"]
    taught = approve("r1", ex1, d1, {"po_number": "PO-105", "line_no": 1})
    assert taught and any("PO-105" in t for t in taught)
    ex2 = copy.deepcopy(ex1)
    ex2["invoice_number"] = "OSL-2212"                      # a different invoice, same vendor, same wording, still no PO number
    d2 = commit_run("r2", ex2)
    assert d2["outcome"] == "cleared" and "LEARNED_PO_MATCH" in d2["flags"]
    assert db.list_learned()[0]["uses"] == 1                # and the rule is credited with saving a review


def test_different_wording_is_not_matched_by_a_learned_rule():
    ex1 = extraction_from_spec(SC["S05_missing_po_reference"])
    d1 = commit_run("r1", ex1)
    approve("r1", ex1, d1, {"po_number": "PO-105", "line_no": 1})
    ex2 = copy.deepcopy(ex1)
    ex2["invoice_number"] = "OSL-2213"
    ex2["lines"] = [dict(description="Annual recruitment campaign", qty="1", unit_price="150000.00", amount="150000.00")]
    assert commit_run("r2", ex2)["outcome"] == "review"


def test_ambiguous_vendor_name_is_learned():
    ex1 = extraction_from_spec(SC["S17a_ambiguous_vendor_name"])
    d1 = commit_run("r1", ex1)
    assert d1["reason_codes"] == ["AMBIGUOUS_VENDOR"]
    approve("r1", ex1, d1, {"vendor_id": "V009"})
    ex2 = copy.deepcopy(ex1)
    ex2["invoice_number"] = "GLC-3399"
    ex2["po_reference"] = "PO-120"
    d2 = commit_run("r2", ex2)
    assert d2["outcome"] == "cleared" and "LEARNED_VENDOR_ALIAS" in d2["flags"]


def test_ambiguous_po_line_is_learned():
    ex1 = extraction_from_spec(SC["S06_ambiguous_po_line"])
    d1 = commit_run("r1", ex1)
    assert d1["reason_codes"] == ["AMBIGUOUS_PO_LINE"]
    approve("r1", ex1, d1, {"po_number": "PO-109", "line_no": 2})
    ex2 = copy.deepcopy(ex1)
    ex2["invoice_number"] = "TSL/NOV/0499"
    ex2["lines"][0].update(unit_price="5000.00", amount="5000.00")        # the first invoice used most of line 2's budget
    ex2.update(subtotal="5000.00", tax="900.00", gross="5900.00")
    d2 = commit_run("r2", ex2)
    assert d2["outcome"] == "cleared" and "LEARNED_PO_LINE" in d2["flags"] and d2["allocations"][0]["line_no"] == 2


def test_bank_change_and_overage_approvals_are_never_learned():
    ex = extraction_from_spec(SC["S16_bank_details_changed"])
    d = commit_run("r1", ex)
    assert d["reason_codes"] == ["BANK_DETAILS_CHANGED"]
    approve("r1", ex, d, {"bank_verified": True})
    assert db.list_learned() == []
    ex2 = copy.deepcopy(ex)
    ex2["invoice_number"] = "TSL/NOV/0432"
    assert commit_run("r2", ex2)["outcome"] == "review"      # the same changed account still needs a person every time


def test_forgetting_a_rule_turns_it_off():
    ex1 = extraction_from_spec(SC["S05_missing_po_reference"])
    d1 = commit_run("r1", ex1)
    approve("r1", ex1, d1, {"po_number": "PO-105", "line_no": 1})
    db.forget(db.list_learned()[0]["id"])
    ex2 = copy.deepcopy(ex1)
    ex2["invoice_number"] = "OSL-2214"
    assert commit_run("r2", ex2)["outcome"] == "review"
