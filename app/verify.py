"""Cross-checks between independent readings of the same page, and repair of OCR slips by arithmetic reconciliation.

Two ideas:
  1. A text layer is not trusted on its own. Critical amounts are re-read from the rendered pixels (OCR); if the layers
     disagree the pixels win - but only if the pixel reading reconciles arithmetically.
  2. The rupee sign is often misread as a digit ('1', '7', '2'), turning 8,100.00 into 18,100.00. We only 'repair' when
     the repaired set of numbers satisfies subtotal + tax = total and total - advance = due. Otherwise we change nothing.
"""
import itertools
from decimal import Decimal as D

from .rule_reader import to_dec


def alts(tok):
    """Possible true values for an OCR token: itself, or itself minus one leading misread currency glyph."""
    out = [tok]
    digits = tok.replace(",", "")
    if tok and tok[0] in "127" and len(digits.split(".")[0]) >= 3:
        rest = tok[1:].lstrip(",")
        if rest and rest[0] != "0":
            out.append(rest)
    return out


def _d(t):
    return to_dec(t)


def _sat(sub, taxes, gross, pre, due, adj=D(0)):
    ok = True
    if sub is not None and gross is not None:
        ok = ok and abs(sub + adj + sum(taxes, D(0)) - gross) <= D("0.01")
    if pre is not None and due is not None and gross is not None:
        ok = ok and abs(gross - pre - due) <= D("0.01")
    return ok


def reconcile_amounts(ex):
    """Repair currency-glyph slips in-place. Returns list of human-readable changes (empty if none needed/possible)."""
    fields = []
    if ex.get("subtotal"):
        fields.append(("subtotal", None, ex["subtotal"]))
    for i, t in enumerate(ex.get("tax_rows") or []):
        fields.append(("tax", i, t))
    for k in ("gross", "prepaid", "amount_due"):
        if ex.get(k):
            fields.append((k, None, ex[k]))
    adjs = [a for a in ex.get("adjustments") or [] if a.get("kind") in ("discount", "charge", "roundoff") and a.get("amount")]
    for i, a in enumerate(adjs):
        fields.append(("adj", i, a["amount"].lstrip("-")))
    signs = [D(-1) if a["amount"].startswith("-") else D(1) for a in adjs]
    if not fields or (ex.get("tax_inclusive_rate") and not ex.get("subtotal")):
        return []
    def get(vals, name):
        v = [x for (n, i, _), x in zip(fields, vals) if n == name]
        return v
    base = [_d(t) for (_, _, t) in fields]
    sub = (get(base, "subtotal") or [None])[0]
    adjv = lambda vals: sum((sg * v for sg, v in zip(signs, get(vals, "adj"))), D(0))
    if _sat(sub, get(base, "tax"), (get(base, "gross") or [None])[0], (get(base, "prepaid") or [None])[0], (get(base, "amount_due") or [None])[0], adjv(base)):
        return []
    options = [[_d(a) for a in alts(t)] for (_, _, t) in fields]
    sols = []
    for combo in itertools.product(*options):
        if _sat((get(combo, "subtotal") or [None])[0], get(combo, "tax"), (get(combo, "gross") or [None])[0],
                (get(combo, "prepaid") or [None])[0], (get(combo, "amount_due") or [None])[0], adjv(combo)):
            changed = sum(1 for c, b in zip(combo, base) if c != b)
            sols.append((changed, combo))
    if not sols:
        return []
    sols.sort(key=lambda s: s[0])
    if len(sols) > 1 and sols[0][0] == sols[1][0] and sols[0][1] != sols[1][1]:
        return []                                  # ambiguous repair: do not guess
    _, combo = sols[0]
    changes, taxes = [], []
    for (n, i, old), new in zip(fields, combo):
        if new != _d(old):
            changes.append(f"{n} {old} -> {new:.2f}")
        s = f"{new:.2f}"
        if n == "adj":
            a = adjs[i]
            a["amount"] = ("-" if a["amount"].startswith("-") else "") + s
        elif n == "tax":
            taxes.append(s)
        else:
            ex[n] = s
    if taxes:
        ex["tax_rows"] = taxes
        ex["tax"] = f"{sum((D(t) for t in taxes), D(0)):.2f}"
    return changes


def reconcile_lines(ex):
    """If line items do not add up to the subtotal, try repairing up to two misread line amounts."""
    lines, sub = ex.get("lines") or [], ex.get("subtotal")
    if not lines or not sub or any(not l.get("amount") for l in lines) or len(lines) > 12:
        return []
    target = _d(sub)
    base = [_d(l["amount"]) for l in lines]
    if abs(sum(base) - target) <= D("0.01"):
        return []
    for k in (1, 2):
        for idx in itertools.combinations(range(len(lines)), k):
            opts = [[_d(a) for a in alts(lines[i]["amount"])[1:]] or [None] for i in idx]
            for combo in itertools.product(*opts):
                if None in combo:
                    continue
                v = list(base)
                for i, c in zip(idx, combo):
                    v[i] = c
                if abs(sum(v) - target) <= D("0.01"):
                    ch = []
                    for i, c in zip(idx, combo):
                        ch.append(f"line {i + 1} amount {lines[i]['amount']} -> {c:.2f}")
                        lines[i]["amount"] = f"{c:.2f}"
                    return ch
    return []


def fix_unit_rates(ex):
    """qty x rate must equal the line amount; repair a misread rate, otherwise drop it rather than guess."""
    notes = []
    for i, l in enumerate(ex.get("lines") or []):
        if l.get("qty") and l.get("unit_price") and l.get("amount"):
            q, r, a = _d(l["qty"]), _d(l["unit_price"]), _d(l["amount"])
            if abs(q * r - a) > D("0.01"):
                good = [x for x in alts(l["unit_price"]) if abs(q * _d(x) - a) <= D("0.01")]
                if good:
                    notes.append(f"line {i + 1} rate {l['unit_price']} -> {good[-1]}")
                    l["unit_price"] = good[-1]
                else:
                    notes.append(f"line {i + 1} rate unreadable (qty x rate != amount); not used")
                    l["unit_price"] = None
    return notes


def _tok_digits(t):
    return t.replace(",", "").replace(".", "")


def tok_match(n, o):
    """Native token n vs OCR token o: equal, or o has one extra leading misread glyph digit."""
    dn, do = _tok_digits(n), _tok_digits(o)
    return dn == do or (len(do) == len(dn) + 1 and do.endswith(dn) and do[0] in "127")


CRITICAL = ("subtotal", "gross", "prepaid", "amount_due")


def layer_conflicts(native_ex, ocr_tokens):
    """Critical amounts present in the text layer but absent from the rendered pixels."""
    bad = []
    for k in CRITICAL:
        v = native_ex.get(k)
        if v and not any(tok_match(f"{D(v):,.2f}", o) or tok_match(v, o) for o in ocr_tokens):
            bad.append(k)
    return bad
