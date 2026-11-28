"""Learning from reviewers. When a person resolves a question the rules could not (which vendor is this? which PO does this wording
belong to? which PO line?), remember the answer so the same situation clears on its own next time.

What is NEVER learned: bank-detail approvals and over-budget authorisations. Those are decisions about money and fraud; each one
needs a person every time.
"""
from . import db
from .policy import compact, toks


def _sig(ex):
    s = set()
    for l in ex.get("lines") or []:
        s |= toks(l.get("description"))
    return " ".join(sorted(s))


def learn_from_review(run_id, ex, decision, ov, reasons):
    out = []
    name = ex.get("vendor_name") or ""
    vendor_id = decision.get("vendor_id")
    if ov.get("vendor_id") and "AMBIGUOUS_VENDOR" in reasons and compact(name):
        v = (db.Ref(db.connect()).vendor(ov["vendor_id"]) or {}).get("name", ov["vendor_id"])
        db.learn("vendor_alias", None, compact(name), {"vendor_id": ov["vendor_id"]}, run_id, f"'{name}' is {v}")
        out.append(f"'{name}' will be recognised as {v}")
    if "PO_REFERENCE_MISSING" in reasons and ov.get("po_number") and vendor_id and _sig(ex):
        db.learn("po_for_description", vendor_id, _sig(ex), {"po_number": ov["po_number"], "line_no": ov.get("line_no") or (decision.get("allocations") or [{}])[0].get("line_no")},
                 run_id, f"Invoices from this vendor worded like '{(ex.get('lines') or [{}])[0].get('description', '')[:50]}' belong to {ov['po_number']}")
        out.append(f"Invoices worded like this will go to {ov['po_number']}")
    if "AMBIGUOUS_PO_LINE" in reasons and ov.get("po_number") and ov.get("line_no"):
        for l in ex.get("lines") or []:
            sig = " ".join(sorted(toks(l.get("description"))))
            if sig:
                db.learn("po_line", None, sig, {"po_number": ov["po_number"], "line_no": int(ov["line_no"])}, run_id,
                         f"'{(l.get('description') or '')[:50]}' is {ov['po_number']} line {ov['line_no']}")
                out.append(f"'{(l.get('description') or '')[:40]}' will map to {ov['po_number']} line {ov['line_no']}")
    return out
