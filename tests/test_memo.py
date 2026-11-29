from app import db, memo


def test_memo_shows_verdict_checks_and_escapes_text():
    run = dict(id="abc123", filename="x.pdf", sha256="f" * 64, outcome="review", finished_at=None,
               extraction=dict(vendor_name="<b>Evil</b> Ltd", currency="INR", subtotal="60000.00", tax="10800.00", gross="70800.00"),
               decision=dict(explanation="Over by 5,000.00", next_action="Ask the PO owner", pretax="60000.00",
                             checks=[dict(check="balance", status="fail", detail="Over by 5,000.00")], allocations=[], draft=None))
    html = memo.render(run, [])
    assert "Needs review" in html and "INR 60,000.00" in html and "Attention" in html
    assert "<b>Evil</b>" not in html and "&lt;b&gt;Evil" in html


def test_recorded_history_is_real_runs_and_leaves_starter_pos_alone():
    from app import history, db
    db.seed()
    ids = history.seed()
    assert len(ids) == len(history.SAMPLES) and history.count() == len(ids)
    outcomes = [db.get_run(i)["outcome"] for i in ids]
    assert outcomes.count("cleared") >= 5 and "duplicate" in outcomes and "review" in outcomes and "failed" in outcomes
    bal = {(b["po_number"], b["line_no"]): b for b in db.balances()}
    assert bal[("PO-104", 1)]["cleared"] in ("0", "0.00", 0)             # the starter examples still start from an untouched PO-104
