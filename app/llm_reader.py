"""Second reader: Gemini vision. It sees the page images and a strict schema - never the PO balance, vendor master, or
ledger - so it cannot 'correct' an amount to fit what we expect. Its output is a CLAIM, checked by merge() against the
rule reader and against independent text (text layer / OCR) before anything relies on it.
"""
import base64
import re
from decimal import Decimal as D

import httpx

from . import config, reading
from .rule_reader import clean_amount, parse_date, reconciles as _rr_reconciles
from .verify import tok_match

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
AMOUNTS = ("subtotal", "tax", "gross", "prepaid", "amount_due")
CRITICAL = ("invoice_number", "invoice_date", "po_reference", "subtotal", "gross", "prepaid", "amount_due")

PROMPT = """You are reading ONE vendor document (the page images attached). Extract what is PRINTED. Rules:
- Copy values exactly as printed. If a field is not printed, return null. Never guess, infer, or fill in a plausible value.
- Amounts: plain decimals with a dot and two decimals, no currency symbol or thousands separators (e.g. "45000.00"). Indian grouping such as 1,00,300.00 means 100300.00.
- adjustments: list EVERY row printed between the item lines and the final total that is not a tax: discounts (negative amounts), freight/packing/shipping/handling/other charges (positive), round-off (positive or negative), and kind "deduction" for TDS/withholding deducted from the payable amount AFTER the total. kind is one of discount, charge, round_off, deduction, other. Do not include tax rows or the subtotal/total themselves.
- subtotal = the sum of the item lines BEFORE discounts, charges and tax. tax = total tax (sum CGST+SGST if shown separately). gross = the invoice total including tax. prepaid = any advance/amount already paid. amount_due = balance payable after the advance. If only a GST-inclusive total is printed, leave subtotal and tax null and set tax_inclusive_rate (e.g. "0.18").
- invoice_number is the vendor's own invoice number, NOT the purchase order. po_reference is the customer's purchase order number if printed.
- invoice_date as YYYY-MM-DD; dates are day-first. If the day/month order is genuinely ambiguous, set ambiguity.
- document_type: Invoice (a vendor's tax invoice or bill with its own invoice number), Credit Note, Delivery Note, Receipt (a till receipt, order slip, cash memo or payment confirmation: it has an order/token number and payment tender lines but no vendor invoice number or tax breakup), or Other. documents_in_file: how many separate documents these pages contain.
- prepaid is ONLY an advance or earlier payment deducted from the total on a bill. Payment method lines (cash, card, UPI, wallet, PAYU, 'change due', 'tendered') are NOT prepaid; ignore them.
- Do not use an order number, token number or store ID as invoice_number unless the document calls it an invoice number.
- If two different totals appear without a clear payable amount (e.g. original and revised), set ambiguity and say which.
- bank_change_notice is true only if the document says the vendor's bank details have changed.
- For every non-null critical field add an evidence entry: field name, page number, and the exact printed text.
- lines: each billed line item (not carried-forward or brought-forward rows).
"""

_S = {"type": "STRING", "nullable": True}
SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "document_type": {"type": "STRING"}, "documents_in_file": {"type": "INTEGER"},
        "vendor_name": _S, "vendor_gstin": _S, "buyer_name": _S, "buyer_gstin": _S,
        "invoice_number": _S, "invoice_date": _S, "currency": _S, "po_reference": _S,
        "subtotal": _S, "tax": _S, "gross": _S, "prepaid": _S, "amount_due": _S, "tax_inclusive_rate": _S,
        "adjustments": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"label": _S, "amount": _S, "kind": {"type": "STRING"}}}},
        "bank_account": _S, "bank_ifsc": _S, "bank_change_notice": {"type": "BOOLEAN"}, "ambiguity": _S,
        "lines": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "description": _S, "qty": _S, "unit_price": _S, "amount": _S}}},
        "evidence": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "field": {"type": "STRING"}, "page": {"type": "INTEGER"}, "quote": {"type": "STRING"}}}},
    },
    "required": ["document_type", "evidence"],
}


class ReaderError(Exception):
    pass


def _providers():
    return ["gemini"] if (config.GEMINI_API_KEY and "gemini" in config.READERS) else []


def available():
    return bool(_providers())


LAST_MODEL = None
import threading
import time as _time
_lock = threading.Lock()
_last_call = 0.0
_cooldown = {}          # model -> monotonic time until which we do not call it (quota exhausted)
STATS = dict(calls=0, throttled_seconds=0.0, rate_limited=0, overloaded=0, skipped_cooling=0)
LAST_OK = None            # wall-clock time of the last successful Gemini answer
LAST_ERR = None           # (wall-clock time, short message) of the last failure
_sleep = _time.sleep    # indirection so tests can run without real waiting
_now = _time.monotonic


def _throttle():
    """Space every request to Google at least 60/GEMINI_RPM seconds apart, across all threads."""
    global _last_call
    with _lock:
        wait = _last_call + 60.0 / max(config.GEMINI_RPM, 0.1) - _now()
        if wait > 0:
            _sleep(wait)
            STATS["throttled_seconds"] += wait
        _last_call = _now()
        STATS["calls"] += 1


def _retry_delay(text):
    """Google tells us how long to wait on a 429 (retryDelay). Daily quota exhaustion has no useful delay."""
    import re as _re
    if _re.search(r"PerDay|per day|daily", text, _re.I):
        return None
    m = _re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', text) or _re.search(r"retry in (\d+(?:\.\d+)?)s", text, _re.I)
    return min(float(m.group(1)) + 1, 65) if m else 30


def _call(parts):
    """generateContent, rate limited. 503 -> back off and retry; 429 -> wait as Google says (once), or park the model if its
    daily quota is spent; 404/other -> next model."""
    import json
    global LAST_MODEL, LAST_OK, LAST_ERR
    body = {"contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": SCHEMA}}
    errors = []
    deadline = _now() + config.GEMINI_BUDGET     # the second reader is a bonus; never hold an invoice up for minutes
    for model in config.GEMINI_MODELS:
        if _now() >= deadline:
            errors.append("time budget for the second reader used up")
            break
        if _cooldown.get(model, 0) > _now():
            STATS["skipped_cooling"] += 1
            errors.append(f"{model}: cooling down after quota error")
            continue
        waited_429 = False
        attempt = 0
        while attempt < 3:
            if _now() >= deadline:
                break
            _throttle()
            try:
                r = httpx.post(ENDPOINT.format(model=model), json=body, timeout=config.GEMINI_TIMEOUT,
                               headers={"x-goog-api-key": config.GEMINI_API_KEY, "Content-Type": "application/json"})
            except httpx.HTTPError as e:
                errors.append(f"{model}: network error {type(e).__name__}")
                break
            if r.status_code == 503:
                STATS["overloaded"] += 1
                if attempt < 2:
                    _sleep(2 * (attempt + 1))
                    attempt += 1
                    continue
                _cooldown[model] = _now() + 60       # overloaded: skip it for a minute instead of retrying on every invoice
            if r.status_code == 429:
                STATS["rate_limited"] += 1
                delay = _retry_delay(r.text)
                if delay is not None and not waited_429:
                    waited_429 = True
                    _sleep(delay)
                    continue
                _cooldown[model] = _now() + (3600 if delay is None else 120)
                errors.append(f"{model}: HTTP 429 quota")
                break
            if r.status_code != 200:
                errors.append(f"{model}: HTTP {r.status_code} {r.text[:120]}".replace(config.GEMINI_API_KEY, "***").replace("\n", " "))
                break
            try:
                out = json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
            except (KeyError, IndexError, ValueError):
                errors.append(f"{model}: empty or invalid response")
                break
            LAST_MODEL = model
            LAST_OK = _time.time()
            return out
    LAST_ERR = (_time.time(), "; ".join(errors)[:300])
    raise ReaderError("; ".join(errors)[:600])


def read(pdf_path, n_pages):
    """Render the pages once and ask Gemini."""
    parts = [{"text": PROMPT}]
    for p in range(1, min(n_pages, 6) + 1):
        png = reading.render_png(pdf_path, p, dpi=150)
        parts += [{"text": f"Page {p}:"}, {"inline_data": {"mime_type": "image/png", "data": base64.b64encode(open(png, "rb").read()).decode()}}]
    try:
        return normalise(_call(parts))
    except ReaderError:
        raise


def _amt(v):
    if v in (None, ""):
        return None
    s = re.sub(r"[^\d.,\-]", "", str(v))
    if not s:
        return None
    if re.search(r"[.,]\d{2}$", s):
        return clean_amount(s.lstrip("-"))
    try:
        return f"{D(s.replace(',', '')):.2f}"
    except Exception:
        return None


def normalise(j):
    """Gemini JSON -> the extraction schema the rest of the system uses. Anything malformed becomes None, never a guess."""
    ev = {}
    for e in j.get("evidence") or []:
        f = {"invoice_number": "number", "invoice_date": "date", "po_reference": "po"}.get(e.get("field"), e.get("field"))
        ev.setdefault(f, dict(page=e.get("page"), quote=(e.get("quote") or "")[:160]))
    date = j.get("invoice_date")
    ex = dict(
        document_type=j.get("document_type") if j.get("document_type") in ("Invoice", "Credit Note", "Delivery Note", "Receipt", "Other") else "Invoice",
        vendor_name=j.get("vendor_name"), vendor_gstin=(j.get("vendor_gstin") or None), buyer_name=j.get("buyer_name"),
        buyer_gstin=j.get("buyer_gstin") or None, invoice_number=(j.get("invoice_number") or None),
        invoice_date=date if date and re.match(r"^\d{4}-\d{2}-\d{2}$", date) else parse_date(date),
        currency=j.get("currency"), po_reference=j.get("po_reference") or None,
        **{k: _amt(j.get(k)) for k in AMOUNTS},
        tax_inclusive_rate=j.get("tax_inclusive_rate") or None,
        lines=[dict(description=l.get("description"), qty=_amt(l.get("qty")) if l.get("qty") and "." in str(l["qty"]) else (str(l["qty"]) if l.get("qty") else None),
                    unit_price=_amt(l.get("unit_price")), amount=_amt(l.get("amount"))) for l in (j.get("lines") or [])],
        bank_account=re.sub(r"\D", "", j.get("bank_account") or "") or None, bank_ifsc=j.get("bank_ifsc"),
        bank_change_notice=bool(j.get("bank_change_notice")),
        multiple_documents=j.get("documents_in_file") if (j.get("documents_in_file") or 1) > 1 else None,
        ambiguity=j.get("ambiguity"), evidence=ev, reader_flags=[], source_pages=["llm"],
    )
    ex["tax_rows"] = [ex["tax"]] if ex.get("tax") else []
    adjs = []
    for a in j.get("adjustments") or []:
        raw = str(a.get("amount") or "")
        v = _amt(raw)
        if v is None:
            continue
        kind = {"round_off": "roundoff"}.get(a.get("kind"), a.get("kind"))
        if kind not in ("discount", "charge", "roundoff", "deduction", "tcs", "other"):
            kind = "other"
        neg = "-" in raw or "(" in raw
        val = D(v)
        val = -abs(val) if kind == "discount" else (-val if neg and kind in ("roundoff", "deduction", "other") else val)
        adjs.append(dict(label=(a.get("label") or "")[:60], amount=f"{val:.2f}", kind=kind))
    ex["adjustments"] = adjs
    if not ex.get("currency") and ex.get("vendor_gstin") and ex["document_type"] == "Invoice":
        ex["currency"] = "INR"
        ex["reader_flags"] = ["CURRENCY_INFERRED_FROM_TAX_ID"]
    # "amount due" only means something when an advance was deducted; otherwise models echo the total, which is not a new fact.
    if not ex.get("prepaid") and ex.get("amount_due") == ex.get("gross"):
        ex["amount_due"] = None
    if ex.get("prepaid") and not ex.get("amount_due"):
        ex["prepaid"] = ex["prepaid"]
    return ex


# --------------------------------------------------------------------------------------------- merge
def _norm(k, v):
    if v in (None, ""):
        return None
    if k in AMOUNTS:
        try:
            return f"{D(str(v)):.2f}"
        except Exception:
            return str(v)
    return re.sub(r"[^A-Z0-9]", "", str(v).upper()) if k in ("invoice_number", "po_reference") else str(v)


def _reconciles(ex):
    return _rr_reconciles(ex)


def _tax_explained(v, tokens):
    """A total tax figure is often NOT printed: CGST and SGST appear as two halves. Accept it if it is the sum of two printed tokens."""
    try:
        want = D(v)
        vals = []
        for t in tokens:
            try:
                vals.append(D(t))
            except Exception:
                pass
        return any(abs(a + b - want) <= D("0.01") for i, a in enumerate(vals) for b in vals[i:])
    except Exception:
        return False


def _verified(ex, tokens):
    """Every amount the reader claims must appear somewhere in the independent text (text layer or OCR of the pixels)."""
    bad = []
    for k in ("subtotal", "tax", "gross", "prepaid", "amount_due"):
        v = ex.get(k)
        if v and not any(tok_match(v, t) for t in tokens):
            if k == "tax" and _tax_explained(v, tokens):
                continue
            bad.append(k)
    return bad


def _sanitize_lines(ex, tokens, ev):
    """Gemini sometimes fills in a unit price that is not printed (e.g. copies the line amount). A line value is kept
    only if it appears in the independent page text."""
    if not tokens:
        return
    dropped = 0
    for l in ex.get("lines") or []:
        for k in ("unit_price",):        # line amounts are validated by summing to the subtotal, not by token lookup (OCR drops rows)
            if l.get(k) and not any(tok_match(l[k], t) for t in tokens):
                l[k] = None
                dropped += 1
    if dropped:
        ev.append(("warn", f"Ignored {dropped} line value(s) from Gemini that are not printed on the page", {}))


def _lines_sum_ok(ex):
    try:
        ls = [D(l["amount"]) for l in ex.get("lines") or [] if l.get("amount")]
        return bool(ls) and abs(sum(ls) - D(ex["subtotal"])) <= D("0.01") and len(ls) == len(ex["lines"])
    except Exception:
        return False


def _fix_lines(out, ex_llm, ev):
    """Line items are secondary evidence. If the chosen reading's rows do not add up to its own subtotal but Gemini's do,
    take Gemini's rows (the header amounts were already cross-checked)."""
    gem_ok = bool(out.get("subtotal")) and _lines_sum_ok({**ex_llm, "subtotal": out["subtotal"]})
    if out.get("lines") and gem_ok and not _lines_sum_ok(out):
        out["lines"] = ex_llm["lines"]
        ev.append(("warn", "Line items taken from Gemini: the rule reader's rows did not add up to the subtotal; Gemini's do", {}))
    elif gem_ok and "ocr" in (out.get("source_pages") or []) and ex_llm.get("lines"):
        out["lines"] = ex_llm["lines"]               # OCR-parsed rows can add up yet have garbled wording; the model reads descriptions off the image better
        ev.append(("ok", "Line item wording taken from Gemini (the rule reader's rows came from OCR); amounts agree", {}))
    return out


IDENTITY = ("vendor_name", "vendor_gstin", "buyer_name", "buyer_gstin", "bank_account", "po_reference")


def merge(ex_rule, ex_llm, tokens, text=""):
    out, ev = _merge(ex_rule, ex_llm, tokens, text)
    # Identity fields (who the vendor is, which bank account) are looked up against our records. If the chosen reading's value
    # is garbled, the other reader's value is offered as an ALTERNATE; the policy uses it only if the primary fails to match.
    alt = {}
    for k in IDENTITY:
        for src in (ex_rule, ex_llm):
            v = src.get(k)
            if v and v != out.get(k) and v not in alt.setdefault(k, []):
                alt[k].append(v)
    out["alternates"] = {k: v for k, v in alt.items() if v}
    return _fix_lines(out, ex_llm, ev), ev


def _alnum(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def _separator_misread(rule_no, llm_no):
    """True when the OCR number equals Gemini's with exactly one separator replaced by a look-alike letter (OCR read '/' as 'I')."""
    a, b = (rule_no or "").upper(), (llm_no or "").upper()
    if not a or len(a) != len(b):
        return False
    diff = [(x, y) for x, y in zip(a, b) if x != y]
    return len(diff) == 1 and diff[0][1] in "/-." and diff[0][0] in "IL1|"


def _merge(ex_rule, ex_llm, tokens, text=""):
    """Decide what to trust when two readers have read the same page.
    Returns (extraction, events) where events = list of (status, title, detail)."""
    ev = []
    ex_rule = dict(ex_rule)
    # An identifier one reader lost or garbled is not a disagreement when the other reader's value is explained by the page itself.
    if ex_rule.get("invoice_number") != ex_llm.get("invoice_number") and "ocr" in (ex_rule.get("source_pages") or []) \
            and _separator_misread(ex_rule.get("invoice_number"), ex_llm.get("invoice_number")):
        ev.append(("ok", f"Invoice number repaired: OCR read {ex_rule['invoice_number']}, the page image shows {ex_llm['invoice_number']} (a separator misread as a letter)", {}))
        ex_rule["invoice_number"] = ex_llm["invoice_number"]
        ex_rule["reader_flags"] = list(ex_rule.get("reader_flags") or []) + ["INVOICE_NUMBER_OCR_REPAIRED"]
    po = ex_llm.get("po_reference")
    if not ex_rule.get("po_reference") and po and len(_alnum(po)) >= 4 and text and _alnum(po) in _alnum(text):
        ev.append(("ok", f"PO reference {po} taken from the second reader: the OCR text contains it but the rule reader could not isolate it", {}))
        ex_rule["po_reference"] = po
        ex_rule["reader_flags"] = list(ex_rule.get("reader_flags") or []) + ["PO_REFERENCE_FROM_SECOND_READER"]
    filled = []
    for k in AMOUNTS:                      # a value only one reader found is not a disagreement: take it if the page text contains it
        if not ex_rule.get(k) and ex_llm.get(k) and tokens and any(tok_match(ex_llm[k], t) for t in tokens):
            ex_rule[k] = ex_llm[k]
            filled.append(k)
    if filled:
        ev.append(("ok", "Filled in from Gemini (found on the page, missed by the rule reader): " + ", ".join(filled), {}))
    # If either reader says this is not an invoice, believe the more cautious one.
    kinds = {ex_rule.get("document_type"), ex_llm.get("document_type")} - {"Invoice", None}
    if kinds:
        out = dict(ex_llm if ex_llm.get("document_type") != "Invoice" else ex_rule)
        out["reader_flags"] = list(out.get("reader_flags") or [])
        ev.append(("warn", f"Document classified as {sorted(kinds)[0]}, not an invoice", dict(rule_reader=ex_rule.get("document_type"), gemini=ex_llm.get("document_type"))))
        return out, ev
    _sanitize_lines(ex_llm, tokens, ev)
    diffs = [k for k in CRITICAL if _norm(k, ex_rule.get(k)) != _norm(k, ex_llm.get(k))]
    unverified = _verified(ex_llm, tokens) if tokens else []
    if ex_llm.get("ambiguity"):
        ev.append(("warn", "Second reader flagged an ambiguity on the page", dict(detail=ex_llm["ambiguity"])))
    if not diffs and not unverified:
        out = dict(ex_rule)
        out["reader_flags"] = list(ex_rule.get("reader_flags") or []) + ["READERS_AGREE"]
        ev.append(("ok", "Both readers agree on every critical field", dict(fields=len(CRITICAL))))
        return out, ev
    r_ok = _reconciles(ex_rule) and bool(ex_rule.get("invoice_number")) and bool(ex_rule.get("invoice_date"))
    l_ok = _reconciles(ex_llm) and not unverified and bool(ex_llm.get("invoice_number")) and bool(ex_llm.get("invoice_date"))
    detail = dict(fields=diffs, rule_reader={k: ex_rule.get(k) for k in diffs}, gemini={k: ex_llm.get(k) for k in diffs},
                  unverified_in_gemini=unverified)
    if l_ok and not r_ok:
        out = dict(ex_llm)
        out["reader_flags"] = ["LLM_PRIMARY"]
        out["evidence"] = {**ex_rule.get("evidence", {}), **ex_llm.get("evidence", {})}
        ev.append(("warn", "Rule reader could not read this page cleanly; using Gemini (amounts found in the page text and reconcile)", detail))
        return out, ev
    if r_ok and not l_ok:
        out = dict(ex_rule)
        out["reader_flags"] = list(ex_rule.get("reader_flags") or []) + ["LLM_DISCARDED"]
        ev.append(("warn", "Gemini's reading failed a check (does not reconcile or an amount is not on the page); keeping the rule reader", detail))
        return out, ev
    if r_ok and l_ok:
        out = dict(ex_rule)
        out["reader_dispute"] = diffs
        out["reader_dispute_detail"] = "; ".join(f"{k}: rule reader {ex_rule.get(k)} vs Gemini {ex_llm.get(k)}" for k in diffs)
        ev.append(("fail", "Both readings are internally consistent but disagree", detail))
        return out, ev
    out = dict(ex_llm if sum(bool(ex_llm.get(k)) for k in CRITICAL) > sum(bool(ex_rule.get(k)) for k in CRITICAL) else ex_rule)
    ev.append(("warn", "Neither reading reconciles cleanly; passing the better-populated one to the checks", detail))
    return out, ev


def status():
    """What the status light shows. Derived from real traffic so it costs no quota; probe() checks on demand."""
    if not _providers():
        return dict(state="off", label="AI off", detail="No Gemini key is configured, so invoices are read by the rule reader alone.")
    now = _time.time()
    cooling = [m for m, t in _cooldown.items() if t > _now()]
    if LAST_ERR and (not LAST_OK or LAST_ERR[0] > LAST_OK):
        return dict(state="down", label="AI unavailable", detail=f"The last request to Gemini failed: {LAST_ERR[1]}. Invoices are still read by the rule reader.",
                    seconds_since=int(now - LAST_ERR[0]), cooling=cooling, model=LAST_MODEL, stats=dict(STATS))
    if cooling:
        return dict(state="busy", label="AI busy", detail="Some Gemini models are cooling down after a quota or overload error; the app is using the others.",
                    cooling=cooling, model=LAST_MODEL, stats=dict(STATS))
    if LAST_OK and now - LAST_OK < 900:
        return dict(state="ready", label="AI ready", detail=f"Last answer from {LAST_MODEL} {int(now - LAST_OK)} s ago.", seconds_since=int(now - LAST_OK), model=LAST_MODEL, stats=dict(STATS))
    return dict(state="idle", label="AI idle", detail="A Gemini key is configured. Press Check now to confirm it is reachable.", model=LAST_MODEL, stats=dict(STATS))


def probe():
    """One tiny real request, to confirm Gemini is reachable right now."""
    global LAST_ERR
    t = _time.time()
    try:
        _call([{"text": 'Reply with exactly this JSON: {"document_type": "Other", "evidence": []}'}])
    except ReaderError as e:
        LAST_ERR = (_time.time(), str(e)[:300])
    st = status()
    st["probe_seconds"] = round(_time.time() - t, 1)
    return st
