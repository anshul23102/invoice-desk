"""Deterministic decision layer. No AI in here: given verified fields and the ledger, produce a decision.

Check order matters (e.g. duplicates are identified BEFORE the PO balance is looked at, so re-uploading a cleared
invoice reports 'duplicate' rather than a misleading 'over budget'). The first blocking check stops the run.
"""
import difflib
import re
from decimal import Decimal as D, ROUND_HALF_UP

from .db import norm_number

q2 = lambda x: x.quantize(D("0.01"), ROUND_HALF_UP)
DUP_CODES = {"DUPLICATE_OF_EXISTING", "DUPLICATE_FILE_HASH"}
NAME_SUFFIX = {"pvt", "ltd", "private", "limited", "llp", "co", "company", "inc", "corp", "corporation"}
STOP = {"the", "and", "for", "with", "services", "service", "november", "october", "december", "monthly", "per",
        "phase", "final", "nov", "oct", "dec", "contract"}


def dec(x):
    if x is None or x == "":
        return None
    try:
        return D(str(x).replace(",", ""))
    except Exception:
        return None


def compact(name):
    toks = re.findall(r"[a-z0-9]+", (name or "").lower().replace("&", " and "))
    return "".join(t for t in toks if t not in NAME_SUFFIX)


def sim(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def toks(s):
    out = set()
    for w in re.findall(r"[a-z]{3,}", (s or "").lower()):
        w = w[:-1] if w.endswith("s") else w
        if w not in STOP:
            out.add(w)
    return out


def overlap(a, b):
    ta, tb = toks(a), toks(b)
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def money(x):
    """Indian digit grouping (1,00,000.00), matching how the invoices and the UI show rupees."""
    x = q2(x)
    ip, fp = f"{abs(x):.2f}".split(".")
    if len(ip) > 3:
        head, tail, parts = ip[:-3], ip[-3:], []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        ip = ",".join(([head] if head else []) + parts + [tail])
    return f"{'-' if x < 0 else ''}{ip}.{fp}"


class Stop(Exception):
    pass


class Result:
    def __init__(self):
        self.reasons, self.flags, self.checks, self.facts = [], [], [], {}
        self.candidates, self.alloc, self.vendor_id = [], [], None

    def ok(self, check, detail, status="ok"):
        self.checks.append(dict(check=check, status=status, detail=detail))

    def flag(self, code, check, detail):
        if code not in self.flags:
            self.flags.append(code)
        self.checks.append(dict(check=check, status="warn", detail=detail))

    def fail(self, code, check, detail, stop=True):
        self.reasons.append(code)
        self.checks.append(dict(check=check, status="fail", detail=detail, code=code))
        if stop:
            raise Stop()


NEXT = {
    "READER_DISAGREEMENT": "Two independent readings of the page disagree ({detail}). Check the printed values on the source page.",
    "NOT_AN_INVOICE_RECEIPT": "This is a receipt or order slip, not a vendor invoice (no invoice number or tax breakup). If it is a staff expense, route it to expense claims; if a vendor is billing us, ask for a proper tax invoice.",
    "NOT_AN_INVOICE_OTHER": "Document is not an invoice. Ask the sender what it is for.",
    "NOT_AN_INVOICE_CREDIT_NOTE": "Route to the credit-note path. The PO balance is not restored automatically.",
    "NOT_AN_INVOICE_DELIVERY_NOTE": "Attach as goods-receipt evidence. No payment decision is made on a delivery note.",
    "MULTIPLE_DOCUMENTS": "Ask the sender to upload each invoice as its own file.",
    "MISSING_REQUIRED_FIELD": "Ask the vendor for the missing field(s): {missing}. Nothing is reserved.",
    "ARITHMETIC_MISMATCH": "Ask the vendor to confirm the amounts: {detail}",
    "TAX_TYPE_MISMATCH": "Ask the vendor to re-issue the invoice with the right GST: {detail}. As printed, the buyer cannot claim the input tax credit.",
    "BUYER_MISMATCH": "Ask the vendor to re-issue the invoice to {buyer}.",
    "VENDOR_NOT_APPROVED": "Vendor is not in the approved master. Procurement to investigate before anything else.",
    "VENDOR_BLOCKED": "Vendor is blocked in the master. Do not pay; route to procurement.",
    "AMBIGUOUS_VENDOR": "Printed name fits more than one vendor and no tax ID is shown. Confirm which vendor: {vendors}.",
    "BANK_DETAILS_CHANGED": "Bank account differs from the vendor master. Verify the new account by call-back to a known number before any payment.",
    "DUPLICATE_FILE_HASH": "This exact file was already processed. Link to the earlier record; nothing consumed.",
    "DUPLICATE_OF_EXISTING": "Same vendor, invoice number and amount as an invoice already cleared. Link to it; nothing consumed.",
    "POSSIBLE_DUPLICATE_NUMBER": "Number looks like an invoice already cleared for the same amount ({detail}). Confirm it is a different invoice before anything is reserved.",
    "POSSIBLE_REVISION": "Same vendor and invoice number as a cleared invoice but the amount differs ({detail}). Ask whether this is a revision or a second charge.",
    "PO_REFERENCE_MISSING": "No PO number on the invoice. Confirm the best candidate: {cands}.",
    "PO_NOT_FOUND": "PO {po} does not exist. Ask the vendor for the correct reference.",
    "PO_VENDOR_MISMATCH": "PO {po} belongs to a different vendor. Procurement to investigate.",
    "PO_NOT_OPEN": "PO {po} is not open. Procurement to confirm.",
    "CURRENCY_MISMATCH": "Invoice is in {inv_cur} but PO {po} is in {po_cur}. Finance to confirm the FX treatment.",
    "AMBIGUOUS_PO_LINE": "Invoice wording does not exactly match a PO line. Procurement to pick the line: {cands}.",
    "UNIT_PRICE_MISMATCH": "{detail}. Ask the vendor or PO owner to confirm the agreed rate.",
    "PO_BALANCE_EXCEEDED": "Ask the owner of {po} whether an extra {over} was authorised.",
}


def hamming(a, b):
    return sum(x != y for x, y in zip(a, b)) if a and b and len(a) == len(b) else 99


def evaluate(ex, ref, sha=None, overrides=None):
    pol = ref.policy()
    tol, over_tol, price_tol = D(pol["arithmetic_tolerance"]), D(pol["overspend_tolerance"]), D(pol["price_tolerance"])
    price_pct = D(pol.get("price_tolerance_pct", "0"))
    ov = overrides or {}
    r = Result()
    r.flags = list(ex.get("reader_flags") or [])     # flags raised while reading (e.g. text-layer conflict)
    pretax = None
    try:
        _doc(ex, r)
        _required(ex, r)
        pretax = _arith(ex, r, tol)
        _tax_type(ex, ref, r, pol, tol)
        _early_payment(ex, r)
        _buyer(ex, r, pol)
        vendor = _vendor(ex, ref, r, ov)
        _tax_ids(ex, r, vendor, pol)
        _bank(ex, r, vendor, bool(ov.get("bank_verified")), ref)
        _duplicate(ex, ref, r, vendor, pretax, tol, sha, ov)
        po, alloc = _po(ex, ref, r, vendor, pretax, tol, ov)
        _price(ex, r, po, alloc, price_tol, price_pct)
        _balance(ref, r, po, alloc, over_tol, ov, D(pol.get("overspend_tolerance_pct", "0")), D(pol.get("overspend_tolerance_cap", "0")))
    except Stop:
        pass
    return _finish(ex, r, pretax)


def _doc(ex, r):
    dt = ex.get("document_type") or "Invoice"
    if dt == "Credit Note":
        r.fail("NOT_AN_INVOICE_CREDIT_NOTE", "document type", "Document is a credit note, not an invoice.")
    if dt == "Receipt":
        r.fail("NOT_AN_INVOICE_RECEIPT", "document type", "Document is a receipt / order slip, not a vendor invoice.")
    if dt == "Other":
        r.fail("NOT_AN_INVOICE_OTHER", "document type", "Document is not an invoice.")
    if dt == "Delivery Note":
        r.fail("NOT_AN_INVOICE_DELIVERY_NOTE", "document type", "Document is a delivery challan, not an invoice.")
    if ex.get("multiple_documents"):
        r.fail("MULTIPLE_DOCUMENTS", "document type", f"File contains {ex['multiple_documents']} separate documents.")
    if ex.get("reader_dispute"):
        r.facts["detail"] = ex.get("reader_dispute_detail", ", ".join(ex["reader_dispute"]))
        r.fail("READER_DISAGREEMENT", "readers agree", "Two readers disagree and both readings are internally consistent: " + r.facts["detail"] + ".")
    r.ok("document type", "Single invoice.")


def _required(ex, r):
    missing = [f for f in ("vendor_name", "invoice_number", "invoice_date", "gross") if not ex.get(f)]
    if not ex.get("currency"):
        if ex.get("vendor_gstin") or ex.get("buyer_gstin") or ex.get("buyer_name"):
            ex["currency"] = "INR"             # Indian tax IDs / our own Indian entity and no currency printed: assume INR, visibly
            r.flag("CURRENCY_INFERRED", "required fields", "No currency printed; assumed INR because the invoice carries Indian tax IDs / our Indian entity as buyer.")
        else:
            missing.append("currency")
    if missing:
        r.facts["missing"] = ", ".join(missing)
        r.fail("MISSING_REQUIRED_FIELD", "required fields", f"Missing: {', '.join(missing)}.")
    try:
        from datetime import date as _d
        age = (_d.today() - _d.fromisoformat(ex["invoice_date"])).days
        if age < -7:
            r.flag("INVOICE_DATE_IN_FUTURE", "required fields", f"Invoice is dated {-age} days in the future; check the date.")
        elif age > 400:
            r.flag("INVOICE_DATE_OLD", "required fields", f"Invoice is {age} days old.")
    except Exception:
        pass
    r.ok("required fields", "Vendor, invoice number, date, currency and total are all present.")


def _adj(ex, kinds):
    return sum((dec(a.get("amount")) or D(0) for a in ex.get("adjustments") or [] if a.get("kind") in kinds), D(0))


def _arith(ex, r, tol):
    """subtotal + discount/charges/round-off + tax = total. The amount tracked against the PO is everything billed BEFORE
    tax, excluding rounding (so freight consumes PO budget, a discount releases it)."""
    gross, tax = dec(ex.get("gross")), dec(ex.get("tax")) or D(0)
    billed_adj = _adj(ex, ("discount", "charge", "other"))
    rounding = _adj(ex, ("roundoff", "tcs"))
    if ex.get("tax_inclusive_rate"):
        rate = D(str(ex["tax_inclusive_rate"]))
        pretax = q2((gross - rounding) / (1 + rate))
        r.flag("SUBTOTAL_DERIVED_FROM_INCLUSIVE_TOTAL", "arithmetic",
               f"Only a GST-inclusive total is printed. Pre-tax derived as {money(gross)} / {1 + rate} = {money(pretax)}.")
        r.facts.update(pretax=pretax, gross=gross)
        return pretax
    sub = dec(ex.get("subtotal"))
    if sub is None:
        # Many real invoices print only 'Taxable value' / total. Derive the pre-tax amount instead of blocking.
        sub = gross - tax - billed_adj - rounding
        r.flag("SUBTOTAL_DERIVED", "arithmetic", f"No subtotal printed; pre-tax derived as total {money(gross)} - tax {money(tax)}"
               + (f" - other rows {money(billed_adj + rounding)}" if billed_adj + rounding else "") + f" = {money(sub)}."
               + ("" if tax else " No tax is shown on the invoice."))
        ex["subtotal"] = f"{sub:.2f}"
    expected = sub + billed_adj + rounding + tax
    if abs(expected - gross) > tol:
        r.facts["detail"] = (f"printed total {money(gross)} but subtotal {money(sub)}"
                             + (f" + other rows {money(billed_adj + rounding)}" if billed_adj + rounding else "") + f" + tax {money(tax)} = {money(expected)} "
                             f"(difference {money(abs(gross - expected))})")
        r.fail("ARITHMETIC_MISMATCH", "arithmetic", r.facts["detail"].capitalize() + ".")
    lines = [dec(l.get("amount")) for l in ex.get("lines", []) if dec(l.get("amount")) is not None]
    if lines and abs(sum(lines) - sub) > tol:
        # Line items may be listed net or gross of a per-line discount; accept either reading of the subtotal.
        if abs(sum(lines) + _adj(ex, ("discount",)) - sub) > tol and abs(sum(lines) - (sub - billed_adj)) > tol:
            r.facts["detail"] = f"line items add to {money(sum(lines))} but the printed subtotal is {money(sub)}"
            r.fail("ARITHMETIC_MISMATCH", "arithmetic", r.facts["detail"].capitalize() + ".")
    pre, due, ded = dec(ex.get("prepaid")), dec(ex.get("amount_due")), _adj(ex, ("deduction",))
    if pre is not None and due is not None and abs(gross - pre + ded - due) > tol:
        r.facts["detail"] = f"total {money(gross)} less advance {money(pre)} should be {money(gross - pre + ded)}, printed {money(due)}"
        r.fail("ARITHMETIC_MISMATCH", "arithmetic", r.facts["detail"].capitalize() + ".")
    pretax = sub + billed_adj
    r.ok("arithmetic", f"Subtotal {money(sub)}" + (f", other rows {money(billed_adj + rounding)}" if billed_adj + rounding else "") + f", tax {money(tax)} = total {money(gross)}; line items reconcile."
         + (f" Advance {money(pre)} leaves {money(due)} due; the PO is tested on the pre-tax {money(pretax)}." if pre else ""))
    r.facts.update(pretax=pretax, gross=gross)
    return pretax


def _tax_type(ex, ref, r, pol, tol):
    """Same state as the buyer -> the invoice must charge CGST and SGST in equal halves; another state -> IGST only. A wrong tax type means the
    buyer cannot claim the input tax credit. Needs the tax lines to be separately labelled and the supplier's registration state; otherwise skipped."""
    parts = ex.get("tax_parts") or []
    if not parts or not {p.get("type") for p in parts} <= {"CGST", "SGST", "IGST"}:
        return
    res = _resolve_vendor(ref.vendors(), ex.get("vendor_name") or "", ex.get("vendor_gstin"), "ocr" in (ex.get("source_pages") or []))
    g = (res.get("vendor") or {}).get("gstin") if res["status"] == "resolved" else None
    if not g or gstin_problems(g):
        return
    bg = ex.get("buyer_gstin") or ""
    buyer_state = bg[:2] if (bg[2:12] == pol["buyer_gstin"][2:12] and not gstin_problems(bg)) else pol["buyer_gstin"][:2]
    intra = g[:2] == buyer_state
    types = {p["type"] for p in parts}
    where = "within the same state" if intra else f"from state {g[:2]} to state {buyer_state}"
    problem = None
    if intra and types != {"CGST", "SGST"}:
        problem = f"a supply {where} must charge CGST and SGST, but the invoice charges {' and '.join(sorted(types))}"
    elif not intra and types != {"IGST"}:
        problem = f"a supply {where} must charge IGST, but the invoice charges {' and '.join(sorted(types))}"
    elif intra:
        c, sg = (sum((dec(p["amount"]) or D(0) for p in parts if p["type"] == t), D(0)) for t in ("CGST", "SGST"))
        printed_tax = dec(ex.get("tax"))
        if printed_tax is not None and abs(c + sg - printed_tax) <= tol and abs(c - sg) > tol:        # only when the parts are the reconciled tax
            problem = f"CGST ({money(c)}) and SGST ({money(sg)}) must be equal halves"
    if problem:
        r.facts["detail"] = problem
        r.fail("TAX_TYPE_MISMATCH", "arithmetic", problem[0].upper() + problem[1:] + ".")
    r.ok("tax type", f"Tax charged as {' + '.join(sorted(types))}, which is right for a supply {where}.")


def _buyer(ex, r, pol):
    name, gst = ex.get("buyer_name"), ex.get("buyer_gstin")
    if not name and not gst:
        r.ok("buyer", "No buyer printed; not checked.", "skip")
        return
    ocr = "ocr" in (ex.get("source_pages") or [])
    same_pan = bool(gst) and len(gst) == 15 and gst[2:12] == pol["buyer_gstin"][2:12]      # same legal entity, another state registration
    gst_bad = gst and gst != pol["buyer_gstin"] and not same_pan and not (ocr and hamming(gst, pol["buyer_gstin"]) <= 1)
    if same_pan and gst != pol["buyer_gstin"]:
        r.flag("BUYER_OTHER_STATE_REGISTRATION", "buyer", f"Billed to {gst}: same PAN as {pol['buyer_gstin']} (another state registration of the same company).")
    if gst and gst != pol["buyer_gstin"] and not gst_bad:
        r.flag("GSTIN_OCR_TOLERANCE", "buyer", f"Buyer tax ID read as {gst}, one character from {pol['buyer_gstin']}; accepted because the page was read by OCR.")
    bad = (name and compact(name) != compact(pol["buyer_name"])) or gst_bad
    if bad:
        r.facts["buyer"] = pol["buyer_name"]
        r.fail("BUYER_MISMATCH", "buyer", f"Billed to '{name}' ({gst or 'no tax ID'}); expected {pol['buyer_name']}.")
    r.ok("buyer", f"Billed to {pol['buyer_name']}.")


_GST_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


GST_STATE_CODES = {f"{i:02d}" for i in list(range(1, 39)) + [97, 99]}      # 01-38 states and UTs, 97 other territory, 99 centre


def gstin_problems(g):
    """What is wrong with a GSTIN, as plain phrases; an empty list means it is well formed with a correct check character.
    Layout: 2-digit state, 10-character PAN, entity number, 'Z', check character."""
    g = (g or "").strip().upper()
    if not re.fullmatch(r"\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]", g):
        return ["it is not a 15-character GSTIN (2-digit state, 10-character PAN, entity number, Z, check character)"]
    out = []
    if g[:2] not in GST_STATE_CODES:
        out.append(f"{g[:2]} is not a state code")
    if g[5] not in "ABCFGHJLPT":
        out.append(f"the PAN inside it has an impossible holder type '{g[5]}'")
    if gstin_check_digit_fails(g):
        out.append("its check character does not match, so it is a typo or a misread")
    return out


def gstin_check_digit_fails(g):
    """True only for a well-formed 15-character GSTIN whose last character does not match the standard mod-36 check digit."""
    if not g or not re.fullmatch(r"\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]", g):
        return False
    total = 0
    for i, ch in enumerate(g[:14]):
        v = _GST_CHARS.index(ch) * (1 if i % 2 == 0 else 2)
        total += v // 36 + v % 36
    return _GST_CHARS[(36 - total % 36) % 36] != g[14]


def _resolve_vendor(vendors, name, gst, ocr):
    """-> dict(status resolved|ambiguous|unknown, vendor, cands, flags[(code, detail)], note)"""
    flags = []
    if gst:
        m = [x for x in vendors if x.get("gstin") == gst]
        if not m and ocr:
            near = [x for x in vendors if hamming(x.get("gstin"), gst) <= 1]
            near2 = [x for x in vendors if hamming(x.get("gstin"), gst) <= 2 and max(sim(compact(name), compact(n)) for n in [x["name"]] + x.get("aliases", [])) >= 0.85]
            pick = near if len(near) == 1 else near2 if len(near2) == 1 else []
            if pick:
                m = pick
                flags.append(("GSTIN_OCR_TOLERANCE", f"Tax ID read as {gst}, within OCR error of {pick[0]['gstin']} ({pick[0]['name']}); accepted because the page was read by OCR."))
        if not m:
            typo = " Its check digit also fails, so it may be a typo or a misread." if gstin_check_digit_fails(gst) else ""
            return dict(status="unknown", vendor=None, cands=[], flags=flags, note=f"Tax ID {gst} ('{name}') is not in the approved vendor master.{typo}")
        v = m[0]
        if name.strip().lower() != v["name"].lower():
            flags.append(("VENDOR_RESOLVED_BY_GSTIN", f"Printed name '{name}' differs from master '{v['name']}'; resolved by tax ID {v['gstin']}."))
        return dict(status="resolved", vendor=v, cands=[], flags=flags, note=f"{v['name']} matched by tax ID.")
    cands = []
    for x in vendors:
        best = max(sim(compact(name), compact(n)) for n in [x["name"]] + x.get("aliases", []))
        if best >= 0.85:
            cands.append((best, x))
    cands.sort(key=lambda t: -t[0])
    exact = [x for sc_, x in cands if sc_ >= 0.999]
    if len(exact) == 1:
        v = exact[0]
        return dict(status="resolved", vendor=v, cands=cands, flags=flags, note=f"{v['name']} matched by exact name" + (" (no tax ID printed)." if v.get("gstin") else "."))
    if cands and not exact and cands[0][0] >= 0.92 and (len(cands) == 1 or cands[0][0] - cands[1][0] >= 0.08):
        v = cands[0][1]
        flags.append(("VENDOR_FUZZY_NAME", f"'{name}' is a near-exact match for {v['name']} ({cands[0][0]:.0%}) and no other vendor is close; accepted. Bank and tax checks still apply."))
        return dict(status="resolved", vendor=v, cands=cands, flags=flags, note="")
    if len(cands) >= 2 or (cands and not exact):
        return dict(status="ambiguous", vendor=None, cands=cands, flags=flags,
                    note=f"'{name}' is close to: " + "; ".join(f"{x['name']} ({sc_:.0%})" for sc_, x in cands) + ". No tax ID printed.")
    return dict(status="unknown", vendor=None, cands=[], flags=flags, note=f"'{name}' is not in the approved vendor master.")


def _vendor(ex, ref, r, ov):
    vendors = ref.vendors()
    name, gst = ex.get("vendor_name") or "", ex.get("vendor_gstin")
    ocr = "ocr" in (ex.get("source_pages") or [])
    v = None
    if ov.get("vendor_id"):
        v = ref.vendor(ov["vendor_id"])
        r.flag("REVIEWER_OVERRIDE", "vendor", f"Vendor set to {v['name']} by reviewer.")
    else:
        res = _resolve_vendor(vendors, name, gst, ocr)
        if res["status"] != "resolved":
            for row in ref.learned("vendor_alias"):                       # a reviewer once told us who this name is
                if row["key"] == compact(name) and ref.vendor(row["value"]["vendor_id"]):
                    v0 = ref.vendor(row["value"]["vendor_id"])
                    res = dict(status="resolved", vendor=v0, cands=[], note="",
                               flags=[("LEARNED_VENDOR_ALIAS", f"'{name}' is recognised as {v0['name']} because a reviewer confirmed it on run {row['source_run']}.")])
                    r.facts.setdefault("learned_ids", []).append(row["id"])
                    break
        if res["status"] != "resolved":
            alts = ex.get("alternates") or {}
            for an in ([name] + alts.get("vendor_name", [])):
                for ag in ([gst] + alts.get("vendor_gstin", [])):
                    if (an, ag) == (name, gst):
                        continue
                    r2 = _resolve_vendor(vendors, an or "", ag, ocr)
                    if r2["status"] == "resolved":
                        res = r2
                        res["flags"].append(("READER_ALTERNATE_USED", f"The first reading ('{name}', {gst or 'no tax ID'}) did not match a vendor; the other reader's ('{an}', {ag or 'no tax ID'}) did."))
                        break
                if res["status"] == "resolved":
                    break
        for code, detail in res["flags"]:
            r.flag(code, "vendor", detail)
        if res["status"] == "ambiguous":
            r.facts["vendors"] = " or ".join(x["name"] for _, x in res["cands"])
            r.fail("AMBIGUOUS_VENDOR", "vendor", res["note"])
        if res["status"] == "unknown":
            r.fail("VENDOR_NOT_APPROVED", "vendor", res["note"], stop=False)
            _po_owner_hint(ex, ref, r)
            raise Stop()
        v = res["vendor"]
        if res["note"]:
            r.ok("vendor", res["note"])
    if v.get("status") == "blocked":
        r.fail("VENDOR_BLOCKED", "vendor", f"{v['name']} is blocked in the vendor master.")
    r.vendor_id = v["vendor_id"]
    return v


def _tax_ids(ex, r, vendor, pol):
    """Notes on the tax IDs of every invoice: the printed ones, and the vendor master's own. They explain; they never hold."""
    if "GSTIN_OCR_TOLERANCE" not in r.flags and ex.get("vendor_gstin") and gstin_problems(ex["vendor_gstin"]):
        r.flag("GSTIN_INVALID", "vendor", f"Printed vendor tax ID {ex['vendor_gstin']}: " + "; ".join(gstin_problems(ex["vendor_gstin"])) + ".")
    if ex.get("buyer_gstin") and ex["buyer_gstin"] != pol["buyer_gstin"] and gstin_problems(ex["buyer_gstin"]):
        r.flag("GSTIN_INVALID", "buyer", f"Printed buyer tax ID {ex['buyer_gstin']}: " + "; ".join(gstin_problems(ex["buyer_gstin"])) + ".")
    if vendor.get("gstin") and gstin_problems(vendor["gstin"]):
        r.flag("VENDOR_MASTER_GSTIN_INVALID", "vendor", f"The tax ID on file for {vendor['name']} ({vendor['gstin']}) is not valid: " + "; ".join(gstin_problems(vendor["gstin"])) + ". Fix the vendor master.")


def _po_owner_hint(ex, ref, r):
    po = ref.resolve_po(ex["po_reference"]) if ex.get("po_reference") else None
    if po:
        r.facts["po"] = po["po_number"]
        r.fail("PO_VENDOR_MISMATCH", "PO owner", f"{po['po_number']} belongs to {po['vendor_id']}, not to the invoicing party.", stop=False)


def _bank(ex, r, v, ov_bank=False, ref=None):
    printed = re.sub(r"\D", "", ex.get("bank_account") or "")
    master = re.sub(r"\D", "", v["bank"]["account_no"])
    if printed != master and not ov_bank:
        for alt in (ex.get("alternates") or {}).get("bank_account", []):
            if re.sub(r"\D", "", alt) == master:
                r.flag("READER_ALTERNATE_USED", "bank details", f"First reading of the account number ({printed[-4:] or 'none'}) differed; the other reader's matches the vendor master.")
                printed = master
                break
    if not printed:
        r.ok("bank details", "No bank account printed.", "skip")
    elif printed != master and ov_bank:
        r.flag("BANK_VERIFIED_BY_REVIEWER", "bank details", f"New account ending {printed[-4:]} confirmed by call-back (reviewer).")
    elif printed != master:
        owner = next((x for x in (ref.vendors() if ref else []) if x["vendor_id"] != v["vendor_id"]
                      and re.sub(r"\D", "", (x.get("bank") or {}).get("account_no", "")) == printed), None)
        if owner:
            r.flag("BANK_ACCOUNT_BELONGS_TO_OTHER_VENDOR", "bank details", f"The printed account is the one on file for {owner['name']}. Paying it would send {v['name']}'s money to a different vendor.")
        r.fail("BANK_DETAILS_CHANGED", "bank details",
               f"Printed account ending {printed[-4:]} differs from master ending {master[-4:]}."
               + (" The invoice also says the account has changed." if ex.get("bank_change_notice") else "")
               + (f" That account is on file for {owner['name']}." if owner else ""))
    else:
        r.ok("bank details", f"Account ending {master[-4:]} matches the vendor master.")


def _early_payment(ex, r):
    ep = ex.get("early_payment")
    if not ep or not ex.get("gross") or not ex.get("invoice_date"):
        return
    from datetime import date, timedelta
    try:
        save = (D(ex["gross"]) * D(ep["pct"]) / 100).quantize(D("0.01"), ROUND_HALF_UP)
        by = date.fromisoformat(ex["invoice_date"]) + timedelta(days=int(ep["days"]))
    except (ValueError, ArithmeticError):
        return
    r.flag("EARLY_PAYMENT_DISCOUNT", "payment terms",
           f"Terms offer {ep['pct']}% off if paid within {ep['days']} days: paying by {by:%d %b %Y} saves {money(save)} on the invoice total." + (f" Otherwise due in {ep['net_days']} days." if ep.get("net_days") else ""))


def lookalike_core(n):
    """Digits of an invoice number after fixing letters OCR and typists swap for digits (O/0, I/1, L/1), minus leading zeros.
    INV-0042, INV-O042, 0042 and 42/A all give '42'. Fewer than 3 digits is too little to compare."""
    t, swap = norm_number(n), str.maketrans("OIL", "011")
    while True:                       # only letters touching a digit are swapped, so the prefix INV is not turned into 1NV
        u = re.sub(r"(?<=\d)[OIL]|[OIL](?=\d)", lambda m: m.group().translate(swap), t)
        if u == t:
            break
        t = u
    core = re.sub(r"\D", "", t).lstrip("0")
    return core if len(core) >= 3 else None


def within_one_edit(a, b):
    """True when two strings differ by exactly one typo: a changed, added or dropped character, or two neighbours swapped."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        d = [i for i in range(len(a)) if a[i] != b[i]]
        return len(d) == 1 or (len(d) == 2 and d[1] == d[0] + 1 and a[d[0]] == b[d[1]] and a[d[1]] == b[d[0]])
    a, b = (a, b) if len(a) < len(b) else (b, a)
    i = next((i for i in range(len(a)) if a[i] != b[i]), len(a))
    return a[i:] == b[i + 1:]


def _duplicate(ex, ref, r, v, pretax, tol, sha, ov):
    if sha and ref.hash_seen(sha):
        r.fail("DUPLICATE_FILE_HASH", "duplicate check", "This exact file was already processed.")
    rows = ref.ledger_for_invoice(v["vendor_id"], norm_number(ex["invoice_number"]))
    if rows:
        prior = sum((D(x["pretax"]) for x in rows), D(0))
        if abs(prior - pretax) <= tol:
            r.fail("DUPLICATE_OF_EXISTING", "duplicate check",
                   f"{v['name']} invoice {ex['invoice_number']} was already cleared for {money(prior)} pre-tax.")
        r.facts["detail"] = f"cleared at {money(prior)} pre-tax, now {money(pretax)}"
        r.fail("POSSIBLE_REVISION", "duplicate check",
               f"Invoice number {ex['invoice_number']} was already cleared for {money(prior)} pre-tax; this one shows {money(pretax)}.")
    core = lookalike_core(ex["invoice_number"])
    if core and not ov.get("not_duplicate") and pretax is not None:
        for x in ref.ledger_for_vendor(v["vendor_id"]):
            if x["norm_number"] != norm_number(ex["invoice_number"]) and lookalike_core(x["norm_number"]) == core and abs(D(x["pretax"]) - pretax) <= tol:
                r.facts["detail"] = f"{x['norm_number']} for {money(D(x['pretax']))}"
                r.fail("POSSIBLE_DUPLICATE_NUMBER", "duplicate check",
                       f"Invoice number {ex['invoice_number']} looks like {x['norm_number']}, already cleared for the same amount ({money(D(x['pretax']))} pre-tax). A resend with a reformatted number is a classic double payment.")
    n_now = norm_number(ex["invoice_number"])
    if pretax is not None and len(n_now) >= 5 and not ov.get("not_duplicate"):
        for x in ref.ledger_for_vendor(v["vendor_id"]):
            if within_one_edit(n_now, x["norm_number"]) and abs(D(x["pretax"]) - pretax) <= tol:
                r.flag("NEAR_DUPLICATE_NUMBER", "duplicate check", f"Invoice number {ex['invoice_number']} is one typo away from {x['norm_number']}, cleared for the same amount ({money(D(x['pretax']))} pre-tax). Worth a look; not held.")
                break
    r.ok("duplicate check", "No earlier invoice with this vendor and number.")


def _po(ex, ref, r, v, pretax, tol, ov):
    num = ov.get("po_number") or ex.get("po_reference")
    inv_lines = ex.get("lines") or []
    learned_line = None
    if not num:
        sig = set().union(*[toks(il.get("description")) for il in inv_lines]) if inv_lines else set()
        for row in ref.learned("po_for_description", v["vendor_id"]):
            known = set(row["key"].split())
            if sig and known and len(sig & known) / len(sig | known) >= 0.6:
                p0 = ref.po(row["value"]["po_number"])
                if p0 and p0["status"] == "open" and p0["currency"] == ex.get("currency"):
                    num = p0["po_number"]
                    learned_line = row["value"].get("line_no")
                    r.flag("LEARNED_PO_MATCH", "PO match", f"No PO number printed. This wording from {v['name']} was matched to {num} because a reviewer confirmed it on run {row['source_run']}.")
                    r.facts.setdefault("learned_ids", []).append(row["id"])
                    break
    if not num:
        cands = []
        for po in ref.pos_for_vendor(v["vendor_id"]):
            if po["status"] != "open" or po["currency"] != ex["currency"]:
                continue
            for l in po["lines"]:
                rem = D(l["authorized_pretax"]) - ref.cleared_on_line(po["po_number"], l["line_no"])
                if rem + D(0) < pretax - tol:
                    continue
                score = max([overlap(il.get("description"), l["description"]) for il in inv_lines] or [0])
                cands.append(dict(po_number=po["po_number"], line_no=l["line_no"], description=l["description"],
                                  remaining=str(rem), score=round(score, 2)))
        cands.sort(key=lambda c: -c["score"])
        r.candidates = cands[:3]
        r.facts["cands"] = "; ".join(f"{c['po_number']} line {c['line_no']} ({c['description']})" for c in r.candidates) or "none can cover this amount"
        r.fail("PO_REFERENCE_MISSING", "PO match", "No PO number on the invoice. Candidates (open, same vendor and currency, enough balance): "
               + (r.facts["cands"]))
    po = ref.resolve_po(num)
    r.facts["po"] = po["po_number"] if po else num
    if po and po["po_number"] != num:
        r.flag("PO_REFERENCE_NORMALISED", "PO match", f"Printed PO reference '{num}' matched to {po['po_number']}.")
        num = po["po_number"]
    if not po:
        r.fail("PO_NOT_FOUND", "PO match", f"{num} is not a known purchase order.")
    if po["vendor_id"] != v["vendor_id"]:
        r.fail("PO_VENDOR_MISMATCH", "PO match", f"{num} belongs to {po['vendor_id']}, but the invoice is from {v['vendor_id']}.")
    if po["status"] != "open":
        r.fail("PO_NOT_OPEN", "PO match", f"{num} is {po['status']}.")
    if po["currency"] != ex["currency"]:
        r.facts.update(inv_cur=ex["currency"], po_cur=po["currency"])
        r.fail("CURRENCY_MISMATCH", "PO match", f"Invoice is in {ex['currency']} but {num} is in {po['currency']}.")
    if po.get("issued") and ex.get("invoice_date") and ex["invoice_date"] < po["issued"]:
        r.flag("INVOICE_BEFORE_PO", "PO match", f"Invoice is dated {ex['invoice_date']}, before {num} was issued on {po['issued']}. The work may have been bought first and the PO raised afterwards.")
    lines = po["lines"]
    if ov.get("line_no"):
        alloc = [dict(line_no=int(ov["line_no"]), pretax=pretax, invoice_lines=inv_lines)]
        r.flag("REVIEWER_OVERRIDE", "PO line", f"Reviewer allocated to {num} line {ov['line_no']}.")
    elif learned_line:
        alloc = [dict(line_no=int(learned_line), pretax=pretax, invoice_lines=inv_lines)]
    elif len(lines) == 1:
        alloc = [dict(line_no=lines[0]["line_no"], pretax=pretax, invoice_lines=inv_lines)]
    else:
        by_line, unmatched = {}, []
        for il in inv_lines:
            d = il.get("description") or ""
            exact = [l for l in lines if compact(l["description"]) and (compact(l["description"]) == compact(d) or compact(l["description"]) in compact(d))]
            ranked = sorted(((overlap(d, l["description"]), l) for l in lines), key=lambda t: -t[0])
            if len(exact) == 1:
                by_line.setdefault(exact[0]["line_no"], []).append(il)
            elif ranked and ranked[0][0] >= 0.5 and ranked[0][0] - (ranked[1][0] if len(ranked) > 1 else 0) >= 0.2:
                by_line.setdefault(ranked[0][1]["line_no"], []).append(il)          # clear winner on wording
                r.flag("PO_LINE_MATCHED_BY_WORDING", "PO line", f"'{d}' matched to line {ranked[0][1]['line_no']} ({ranked[0][1]['description']}) by wording ({ranked[0][0]:.0%}).")
            else:
                hit = None
                sig = toks(d)
                for row in ref.learned("po_line"):
                    known = set(row["key"].split())
                    if row["value"].get("po_number") == num and sig and known and len(sig & known) / len(sig | known) >= 0.6:
                        hit = row
                        break
                if hit:
                    by_line.setdefault(hit["value"]["line_no"], []).append(il)
                    r.flag("LEARNED_PO_LINE", "PO line", f"'{d}' was matched to line {hit['value']['line_no']} because a reviewer confirmed it on run {hit['source_run']}.")
                    r.facts.setdefault("learned_ids", []).append(hit["id"])
                else:
                    unmatched.append(il)
        if unmatched or not by_line:
            ranked = sorted(lines, key=lambda l: -max([overlap(il.get("description"), l["description"]) for il in unmatched or inv_lines] or [0]))
            r.candidates = [dict(po_number=num, line_no=l["line_no"], description=l["description"],
                                 remaining=str(D(l["authorized_pretax"]) - ref.cleared_on_line(num, l["line_no"]))) for l in ranked]
            r.facts["cands"] = "; ".join(f"line {c['line_no']} ({c['description']})" for c in r.candidates)
            r.fail("AMBIGUOUS_PO_LINE", "PO line", f"Invoice wording '{(unmatched or inv_lines)[0].get('description')}' does not clearly match any line on {num}; "
                   f"closest lines: {r.facts['cands']}.")
        alloc = [dict(line_no=ln, pretax=q2(sum(dec(x.get("amount")) or D(0) for x in ils)), invoice_lines=ils) for ln, ils in sorted(by_line.items())]
    r.alloc = alloc
    r.ok("PO match", f"{num} is open, belongs to the vendor, same currency; allocated to line(s) "
         + ", ".join(str(a["line_no"]) for a in alloc) + ".")
    return po, alloc


def _price(ex, r, po, alloc, tol, pct=D(0)):
    for a in alloc:
        pl = next(l for l in po["lines"] if l["line_no"] == a["line_no"])
        if D(pl["qty"]) <= 1:
            continue                           # lump-sum line: no unit rate to compare
        for il in a["invoice_lines"]:
            u = dec(il.get("unit_price"))
            if u is not None and abs(u - D(pl["unit_price"])) > max(tol, D(pl["unit_price"]) * pct / 100):
                r.facts["detail"] = (f"Invoice rate {money(u)} per {pl['uom']} but {po['po_number']} line {pl['line_no']} "
                                     f"agrees {money(D(pl['unit_price']))}")
                r.fail("UNIT_PRICE_MISMATCH", "unit price", r.facts["detail"] + ".")
    r.ok("unit price", "Unit rates agree with the PO (or the PO line is lump-sum).")


def _balance(ref, r, po, alloc, over_tol, ov, tier_pct=D(0), tier_cap=D(0)):
    for a in alloc:
        pl = next(l for l in po["lines"] if l["line_no"] == a["line_no"])
        auth = D(pl["authorized_pretax"])
        used = ref.cleared_on_line(po["po_number"], pl["line_no"])
        rem = auth - used
        a.update(authorized=auth, already_cleared=used, remaining=rem)
        over = a["pretax"] - rem
        allowed = max(over_tol, min(auth * tier_pct / 100, tier_cap))       # a small overage is normal: the lesser of a percentage and a rupee cap
        if over > over_tol and over <= allowed:
            r.flag("WITHIN_PO_TOLERANCE", "balance", f"{po['po_number']} line {pl['line_no']} goes over by {money(over)} ({over / auth * 100:.2f}% of the line), inside the allowed {tier_pct}% (at most {money(tier_cap)}). Cleared and noted.")
        elif over > allowed:
            if ov.get("authorize_overage"):
                r.flag("OVERAGE_AUTHORISED_BY_REVIEWER", "balance", f"Overage of {money(over)} authorised by reviewer.")
                continue
            r.facts["over"] = money(over)
            r.fail("PO_BALANCE_EXCEEDED", "balance",
                   f"Pre-tax {money(a['pretax'])} against {po['po_number']} line {pl['line_no']}: authorised {money(auth)}, "
                   f"already cleared {money(used)}, remaining {money(rem)}. Over by {money(over)}.")
    r.ok("balance", "; ".join(f"{po['po_number']} line {a['line_no']}: {money(a['pretax'])} within remaining {money(a['remaining'])}"
                              if a["pretax"] <= a["remaining"] else
                              f"{po['po_number']} line {a['line_no']}: {money(a['pretax'])} against remaining {money(a['remaining'])}, {money(a['pretax'] - a['remaining'])} over but inside the tolerance"
                              for a in alloc) + ".")


def _finish(ex, r, pretax):
    reasons = r.reasons
    if not reasons:
        outcome = "cleared"
    elif any(c in DUP_CODES for c in reasons):
        outcome = "duplicate"
    else:
        outcome = "review"
    if outcome == "cleared":
        nxt = "Reserve " + " and ".join(f"{money(a['pretax'])} on {r.facts.get('po')} line {a['line_no']}" for a in r.alloc) + "."
    else:
        nxt = _fmt_next(reasons[0], r)
    alloc = [dict(line_no=a["line_no"], pretax=str(a["pretax"]), remaining=str(a.get("remaining", "")),
                  authorized=str(a.get("authorized", "")), already_cleared=str(a.get("already_cleared", ""))) for a in r.alloc]
    return dict(outcome=outcome, reason_codes=reasons, flags=r.flags, checks=r.checks, next_action=nxt, learned_ids=r.facts.get("learned_ids", []),
                consumed_pretax=(str(q2(sum(D(a["pretax"]) for a in alloc))) if outcome == "cleared" else "0.00"),
                po_number=r.facts.get("po") if r.alloc else None, allocations=alloc if r.alloc else [],
                candidates=r.candidates, vendor_id=r.vendor_id,
                pretax=str(pretax) if pretax is not None else None, explanation=_explain(outcome, reasons, r))


def _fmt_next(code, r):
    class SafeDict(dict):
        def __missing__(self, k):
            return ""
    return NEXT[code].format_map(SafeDict(r.facts))


def _explain(outcome, reasons, r):
    if outcome == "cleared":
        return "All checks passed: " + "; ".join(c["detail"] for c in r.checks if c["status"] == "ok" and c["check"] in ("balance", "PO match"))
    fails = [c["detail"] for c in r.checks if c["status"] == "fail"]
    return " ".join(fails)
