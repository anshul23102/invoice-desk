"""Look-alike invoice numbers: a reformatted resend is held, a genuinely different recurring invoice is not."""
import copy

import specs
from app import db
from app.commit import commit_run
from app.policy import lookalike_core
from tests.helpers import extraction_from_spec

SC = {s["id"]: s for s in specs.SCENARIOS}
CODE = "POSSIBLE_DUPLICATE_NUMBER"


def setup_function(_):
    db.seed()


def cleared_first():
    ex = extraction_from_spec(SC["S01_clean_clearance"])
    assert commit_run("a1", ex)["outcome"] == "cleared"
    return ex


def test_lookalike_core():
    assert lookalike_core("INV-0042") is None                      # too few digits to compare safely
    assert lookalike_core("NCC/2026/0118") == lookalike_core("NCC/2026/O118") == "20260118"
    assert lookalike_core("NCC/2026/0118") != lookalike_core("NCC/2026/0119")
    assert lookalike_core("A1") is None


def test_reformatted_number_same_amount_is_held():
    ex = cleared_first()
    ex2 = copy.deepcopy(ex)
    ex2["invoice_number"] = "NCC/2026/O118"
    d = commit_run("a2", ex2)
    assert d["outcome"] == "review" and CODE in d["reason_codes"]


def test_reviewer_can_confirm_it_is_different():
    ex = cleared_first()
    ex2 = copy.deepcopy(ex)
    ex2["invoice_number"] = "NCC/2026/O118"
    d = commit_run("a2", ex2, overrides={"not_duplicate": True})
    assert CODE not in d["reason_codes"]


def test_recurring_invoice_with_a_different_number_is_not_held():
    ex = cleared_first()
    ex2 = copy.deepcopy(ex)
    ex2["invoice_number"] = "NCC/2026/0119"
    d = commit_run("a2", ex2)
    assert CODE not in d["reason_codes"]


def test_early_payment_terms_are_parsed_and_noted():
    from app.rule_reader import parse_discount_terms
    assert parse_discount_terms("Terms: 2/10 net 30") == dict(pct="2", days=10, net_days=30)
    assert parse_discount_terms("1.5% discount if paid within 7 days") == dict(pct="1.5", days=7, net_days=None)
    assert parse_discount_terms("Net 30") is None
    ex = extraction_from_spec(SC["S01_clean_clearance"])
    ex["early_payment"] = dict(pct="2", days=10, net_days=30)
    d = commit_run("e1", ex)
    assert d["outcome"] == "cleared" and "EARLY_PAYMENT_DISCOUNT" in d["flags"]
    assert any("1,416.00" in c["detail"] for c in d["checks"] if c["check"] == "payment terms")   # 2% of 70,800


def test_gstin_check_digit():
    from app.policy import gstin_check_digit_fails
    assert not gstin_check_digit_fails("27AAPFU0939F1ZV") and not gstin_check_digit_fails("27AAACR5055K1Z7")
    assert gstin_check_digit_fails("27AAPFU0939F1ZW")
    assert not gstin_check_digit_fails("not a gstin") and not gstin_check_digit_fails(None)
