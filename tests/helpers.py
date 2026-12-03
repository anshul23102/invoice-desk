"""Build the extraction a PERFECT reader would produce from a generator scenario (so the policy is tested alone)."""
from decimal import Decimal as D

import specs
from render import STYLES, compute, tax_split, vendor_view

s2 = lambda x: None if x is None else f"{x:.2f}"


def extraction_from_spec(sc):
    sc = dict(sc)
    if sc["lines"] == "MULTIPAGE":
        sc["lines"] = [(specs.TASKS[i], "998314", D(specs.TASK_HOURS[i]), D(2000)) for i in range(24)]
    calc = compute(sc)
    v = vendor_view(sc)
    buyer = sc.get("buyer_override") or specs.BUYER
    incl = sc.get("tax_inclusive")
    ex = dict(
        document_type=sc["doc_type"], vendor_name=v["name"], vendor_gstin=v.get("gstin") or None,
        buyer_name=buyer["name"], buyer_gstin=buyer["gstin"], invoice_number=sc["number"],
        invoice_date=sc["date"].isoformat(), currency=sc["currency"], po_reference=sc["po"],
        subtotal=None if (incl or sc.get("hide_subtotal")) else s2(calc["subtotal"]), tax=None if incl else s2(calc["tax"]),
        gross=s2(calc["gross"]), prepaid=s2(calc["advance"]) if calc["advance"] else None,
        amount_due=s2(calc["due"]) if calc["advance"] else None,
        tax_inclusive_rate=str(calc["rate"]) if incl else None,
        lines=[dict(description=l["desc"], qty=str(l["qty"]), unit_price=s2(l["unit"]), amount=s2(l["amount"]))
               for l in calc["lines"]],
        adjustments=[dict(label=l, amount=f"{a:.2f}", kind=k) for (l, a, k) in calc.get("adjustments", [])],
        bank_account=v["bank"]["account_no"], bank_ifsc=v["bank"]["ifsc"],
        reader_flags=[f for f in sc.get('flags', []) if f == 'TEXT_LAYER_CONFLICT'],
        bank_change_notice=any("bank account has changed" in n for n in sc.get("notes", [])),
    )
    ex["tax_parts"] = [dict(type=t, amount=s2(a)) for (_l, a, t) in tax_split(sc, calc, v, STYLES[sc["layout"]])]
    if sc["doc_type"] == "Delivery Note":
        ex.update(subtotal=None, tax=None, gross=None, lines=[], tax_parts=[])
    return ex
