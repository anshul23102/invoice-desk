"""The workflow runner. Every stage writes a real event to the database; the live screen just reads those events."""
import os
import re
import time
import traceback

from . import config, db, ingest, llm_reader, reading, rule_reader, verify
from .commit import commit_run
from .db import Ref
from .policy import evaluate

ALL_MONEY = re.compile(r"\d[\d,]*\.\d{2}")


class Emitter:
    def __init__(self, run_id):
        self.run_id, self.n = run_id, 0

    def __call__(self, stage, status, title, detail=None):
        self.n += 1
        db.add_event(self.run_id, stage, status, title, detail, self.n)
        if config.STAGE_DELAY:
            time.sleep(config.STAGE_DELAY)


DRAFTS = {
    "MISSING_REQUIRED_FIELD": ("vendor", "Hello,\n\nWe received your invoice but could not process it because it is missing: {missing}. "
                               "Please resend a corrected copy.\n\nThank you,\nAccounts Payable"),
    "ARITHMETIC_MISMATCH": ("vendor", "Hello,\n\nThe amounts on invoice {no} do not reconcile: {detail}. "
                            "Please confirm the correct figures or send a corrected invoice.\n\nThank you,\nAccounts Payable"),
    "TAX_TYPE_MISMATCH": ("vendor", "Hello,\n\nThe GST on invoice {no} is not charged the way the place of supply requires. {detail} "
                          "Please send a corrected invoice; as printed we cannot claim the input tax credit.\n\nThank you,\nAccounts Payable"),
    "BUYER_MISMATCH": ("vendor", "Hello,\n\nInvoice {no} is addressed to a different legal entity. Please re-issue it to {buyer}.\n\nThank you,\nAccounts Payable"),
    "UNIT_PRICE_MISMATCH": ("procurement", "Invoice {no} ({vendor}) bills a different unit rate from the PO: {detail}. Please confirm the agreed rate."),
    "POSSIBLE_REVISION": ("procurement", "Invoice number {no} from {vendor} was already cleared, but this copy shows a different amount ({detail}). "
                          "Is this a revision or a second charge?"),
    "PO_BALANCE_EXCEEDED": ("procurement", "Invoice {no} ({vendor}) is {over} over the remaining balance on {po}. Was an additional amount authorised?"),
    "PO_REFERENCE_MISSING": ("procurement", "Invoice {no} ({vendor}) has no PO number. Best candidates: {cands}. Please confirm."),
    "AMBIGUOUS_PO_LINE": ("procurement", "Invoice {no} ({vendor}) does not exactly match a line on {po}. Which line applies? {cands}"),
    "BANK_DETAILS_CHANGED": ("ap-call-back", "Do NOT email the number on the invoice. Call {vendor} on the number held in the vendor master to confirm the new bank account before any payment."),
    "CURRENCY_MISMATCH": ("finance", "Invoice {no} ({vendor}) is in {inv_cur} but {po} is in {po_cur}. Please confirm the FX treatment."),
}


def draft(decision, ex):
    if not decision["reason_codes"]:
        return None
    code = decision["reason_codes"][0]
    if code not in DRAFTS:
        return None
    audience, tpl = DRAFTS[code]
    facts = dict(no=ex.get("invoice_number") or "(no number)", vendor=ex.get("vendor_name") or "the vendor", po=decision.get("po_number") or ex.get("po_reference") or "",
                 missing="", detail="", over="", cands="", buyer="", inv_cur=ex.get("currency") or "", po_cur="")
    for c in decision["checks"]:
        if c.get("code") == code:
            facts["detail"] = c["detail"]
    m = re.search(r"Missing: (.*)\.", " ".join(c["detail"] for c in decision["checks"]))
    facts["missing"] = m.group(1) if m else ""
    m = re.search(r"Over by ([\d,\.]+)", " ".join(c["detail"] for c in decision["checks"]))
    facts["over"] = m.group(1).rstrip(".") if m else ""
    facts["cands"] = "; ".join(f"{c['po_number']} line {c['line_no']}" for c in decision.get("candidates", []) if "po_number" in c)
    facts["buyer"] = "Hexa Retail Pvt Ltd"
    m = re.search(r"in (\w{3}) but \S+ is in (\w{3})", " ".join(c["detail"] for c in decision["checks"]))
    if m:
        facts["inv_cur"], facts["po_cur"] = m.group(1), m.group(2)
    return dict(audience=audience, text=tpl.format(**facts))


def _fail(run_id, emit, code, message, t0, ex=None):
    decision = dict(outcome="failed", reason_codes=[code], flags=[], checks=[dict(check="triage", status="fail", detail=message, code=code)],
                    next_action=_FAIL_NEXT.get(code, "Resolve the problem and upload again."), consumed_pretax="0.00",
                    po_number=None, allocations=[], candidates=[], vendor_id=None, pretax=None, explanation=message)
    emit("decide", "fail", "Run stopped: " + code, dict(reason=message))
    db.update_run(run_id, status="completed", outcome="failed", decision=decision, extraction=ex,
                  finished_at=time.time(), duration_ms=int((time.time() - t0) * 1000))


_FAIL_NEXT = {
    "UNREADABLE_ENCRYPTED": "Ask the sender for an unlocked copy of the PDF.",
    "UNREADABLE_CORRUPT": "Ask the sender to resend the file; pages (possibly the totals) may be missing.",
    "UNSUPPORTED_FILE": "This file type cannot be read. Ask for a PDF, photo, Word or Excel copy.",
    "UNREADABLE_NO_TEXT": "Ask for a clearer copy: retake the photo in good light, flat and square-on, or send the original PDF.",
}


NO_SECOND_READER = set()      # run ids that must not call the AI reader (recorded example history)


def process(run_id, path, filename=None):
    t0 = time.time()
    emit = Emitter(run_id)
    db.update_run(run_id, status="running", versions=dict(pipeline=config.PIPELINE_VERSION, policy=config.POLICY_VERSION, reader="rule-reader" + (f"+{reading.ocr_engine()}" if reading.ocr_engine() else "") + (f"+{config.GEMINI_MODEL}" if llm_reader.available() and run_id not in NO_SECOND_READER else "")))
    try:
        _process(run_id, path, filename, emit, t0)
    except Exception as e:                                     # never leave a run hanging
        emit("error", "fail", "Processing failed", dict(error=str(e), trace=traceback.format_exc()[-600:]))
        db.update_run(run_id, status="failed", outcome="failed", finished_at=time.time(), duration_ms=int((time.time() - t0) * 1000),
                      decision=dict(outcome="failed", reason_codes=["PROCESSING_ERROR"], flags=[], checks=[], consumed_pretax="0.00",
                                    next_action="Retry the run. Nothing was reserved.", explanation=_plain_error(e), allocations=[], candidates=[]))


def _plain_error(e):
    """What a person should read when a run breaks. The raw error (paths, commands) stays in the event log only."""
    t = str(e).lower()
    if "timed out" in t or "timeout" in t:
        return "The scanner took too long to respond. Nothing was reserved and nothing was learned from this file. Retry it; if it keeps happening, the file may be unusually large or damaged."
    if "ocr" in t or "tesseract" in t or "vision" in t:
        return "The text reader could not process this file. Nothing was reserved. Retry it, or upload a clearer copy."
    return "Something went wrong while reading this file. Nothing was reserved and no balance changed. Retry it; the technical detail is saved under Audit."


def _process(run_id, upload_path, filename, emit, t0):
    raw = open(upload_path, "rb").read()
    sha = reading.sha256_bytes(raw)                       # hash of the ORIGINAL upload: an exact re-upload is caught whatever the format
    filename = filename or os.path.basename(upload_path)
    emit("intake", "ok", "File received", dict(filename=filename, size_bytes=len(raw), sha256=sha[:16] + "..."))
    # ---- 0. any format -> PDF -----------------------------------------------------------------------------------
    try:
        info = ingest.normalize(upload_path, filename, os.path.splitext(upload_path)[0] + ".converted.pdf")
    except ingest.IngestError as e:
        emit("ingest", "fail", "File cannot be read", dict(code=e.code, message=e.message))
        return _fail(run_id, emit, e.code, e.message, t0)
    path = info["pdf"]
    ingest_flags = list(info["flags"])
    if info["converted"] or info["notes"]:
        emit("ingest", "ok", f"Uploaded as {info['kind'].upper()}; converted to PDF" if info["converted"] else f"Uploaded as {info['kind'].upper()}",
             dict(notes="; ".join(info["notes"]) or None))
    db.update_run(run_id, pdf_path=path)
    # ---- 1. triage ------------------------------------------------------------------------------------------
    tri = reading.triage(path)
    if not tri["ok"]:
        emit("triage", "fail", "File cannot be read", dict(code=tri["code"], message=tri["message"]))
        return _fail(run_id, emit, tri["code"], tri["message"], t0)
    emit("triage", "ok", f"Valid PDF, {tri['n_pages']} page(s)", dict(pages=tri["n_pages"]))
    conn = db.connect()
    seen = Ref(conn).hash_seen(sha)
    conn.close()
    if seen:
        emit("duplicate-hash", "fail", "This exact file was already processed", dict(sha256=sha[:16] + "..."))
        decision = evaluate_dup_hash(sha)
        emit("decide", "warn", "Duplicate: nothing reserved", dict(outcome="duplicate"))
        db.update_run(run_id, status="completed", outcome="duplicate", decision=decision, finished_at=time.time(),
                      duration_ms=int((time.time() - t0) * 1000))
        return
    # ---- 2. read each page: native text AND an independent pixel reading --------------------------------------
    native = reading.native_pages(path)
    routes = []
    for p in native:
        route = "native text" if p["chars"] >= 40 else "image only -> OCR"
        routes.append(route)
        emit("route", "ok", f"Page {p['page']}: {route}", dict(page=p["page"], text_chars=p["chars"], image_coverage=p["image_coverage"]))
    ocr = []
    for p in native:
        o = reading.ocr_page(path, p["page"])
        ocr.append(o)
        emit("ocr", "ok", f"Page {p['page']}: pixel reading done", dict(page=p["page"], lines=len(o["lines"]), min_confidence=o["min_confidence"]))
    # ---- 2b. sideways / upside-down pages, and pages with nothing readable ---------------------------------------------
    rot = {}
    for n, o in zip(native, ocr):
        if n["chars"] < 40 and reading.ocr_engine() == "tesseract":
            try:
                deg = reading.osd_rotation(path, n["page"])
            except Exception:
                deg = 0
            if deg:
                rot[n["page"]] = deg
        elif n["chars"] < 40:                                    # image-only page: is it upright? (Apple Vision has no orientation report, so judge by structure)
            base = (len(o["lines"]), _order_score(o["lines"]))
            if base[0] < 10 or base[1] < 0:                      # few rows (sideways text merges rows) or footer-before-header (upside down)
                best, best_deg = base, 0
                for deg in (90, 180, 270):
                    o2 = reading.ocr_page(path, n["page"], rotate=deg)
                    cand = (len(o2["lines"]), _order_score(o2["lines"]))
                    if cand[0] > best[0] + 3 or (abs(cand[0] - best[0]) <= 3 and cand[1] > best[1]):
                        best, best_deg = cand, deg
                if best_deg:
                    rot[n["page"]] = best_deg
    if rot:
        path = reading.rotated_copy(path, rot, os.path.splitext(upload_path)[0] + ".upright.pdf")
        db.update_run(run_id, pdf_path=path)
        ocr = [reading.ocr_page(path, p["page"]) for p in native]
        emit("route", "warn", "Sideways or upside-down page(s) turned upright: " + ", ".join(f"page {k} by {v}°" for k, v in rot.items()), dict(rotated=rot))
    if sum(len(o["lines"]) for o in ocr) < 3 and not any(n["chars"] >= 40 for n in native):
        msg = "No readable text found on the page(s). The image may be blank, too dark, too blurry or too small."
        emit("ocr", "fail", "Nothing readable", dict(message=msg))
        return _fail(run_id, emit, "UNREADABLE_NO_TEXT", msg, t0)
    # ---- 3. extract ------------------------------------------------------------------------------------------------
    agree = [reading.layer_agreement(n["lines"], o["lines"]) if n["chars"] >= 40 else None for n, o in zip(native, ocr)]
    junk = [a is not None and a < 0.85 for a in agree]
    for n, a, j in zip(native, agree, junk):
        if j:
            emit("route", "warn", f"Page {n['page']}: the embedded text layer is unreliable (matches only {a:.0%} of the words on the page); reading from the pixels instead", dict(page=n["page"], agreement=a))
    use_native = all(p["chars"] >= 40 for p in native) and not any(junk)
    ex_ocr = rule_reader.read_invoice(ocr)
    ex_nat = rule_reader.read_invoice(native) if use_native else None
    ex, flags = (ex_nat or ex_ocr), []
    if ex_nat:
        emit("extract", "ok", "Fields read from the text layer", _summary(ex_nat))
    else:
        emit("extract", "ok", "Fields read from the OCR text (no usable text layer)", _summary(ex_ocr))
    # ---- 4. verify ----------------------------------------------------------------------------------------------------
    if ex_nat:
        ocr_tokens = [t for o in ocr for l in o["lines"] for _, t in rule_reader.money_tokens(l)]
        bad = verify.layer_conflicts(ex_nat, ocr_tokens)
        if bad:
            changes = verify.reconcile_amounts(ex_ocr)
            ocr_ok = _reconciles(ex_ocr)
            if ocr_ok:
                emit("verify", "warn", "Text layer disagrees with the printed page; using the pixels",
                     dict(fields=bad, text_layer={k: ex_nat.get(k) for k in bad}, pixels={k: ex_ocr.get(k) for k in bad}))
                ex = ex_ocr
                flags.append("TEXT_LAYER_CONFLICT")
            else:
                emit("verify", "warn", "Text layer and pixels disagree and the pixel reading does not reconcile; keeping text layer",
                     dict(fields=bad))
                flags.append("OCR_VERIFY_INCONCLUSIVE")
        elif not any(ex_nat.get(k) for k in verify.CRITICAL):
            emit("verify", "warn", "The text layer yielded no amounts to compare with the pixels")
        else:
            emit("verify", "ok", "Pixels agree with the text layer on every critical amount")
    else:
        ch = verify.reconcile_amounts(ex)
        ch += verify.reconcile_lines(ex)
        ch += verify.fix_unit_rates(ex)
        if ch:
            flags.append("OCR_AMOUNT_REPAIRED")
            emit("verify", "warn", "OCR slips repaired by arithmetic reconciliation", dict(changes=ch))
        elif _reconciles(ex):
            emit("verify", "ok", "OCR amounts reconcile as read")
        elif ex.get("document_type") != "Invoice":
            emit("verify", "ok", f"Not an invoice ({ex.get('document_type')}); amounts not reconciled")
        else:
            emit("verify", "warn", "OCR amounts do not reconcile and could not be repaired; the checks will hold this invoice")
        if "OCR_ROW_ORDER_REPAIRED" in (ex.get("reader_flags") or []):
            emit("verify", "warn", "Amounts were printed before their labels in the OCR; re-paired and confirmed by arithmetic")
    if ex.get("vendor_gstin") and "GSTIN_REPAIRED_FROM_OCR" in (ex.get("reader_flags") or []):
        emit("verify", "warn", "Tax ID repaired using its character pattern", dict(gstin=ex["vendor_gstin"]))
    ex["reader_flags"] = list(dict.fromkeys((ex.get("reader_flags") or []) + flags + ingest_flags))
    # ---- 4b. second reader (Gemini vision), checked against the rule reader and the independent page text -------------
    if llm_reader.available() and run_id not in NO_SECOND_READER and (config.READ_MODE == "always" or not _confident(ex)):
        try:
            ex_llm = llm_reader.read(path, tri["n_pages"])
            emit("extract", "ok", f"Second reader ({llm_reader.LAST_MODEL or config.GEMINI_MODEL}) read the page images", _summary(ex_llm))
            tokens = [t for pg in (native + ocr) for l in pg["lines"] for _, t in rule_reader.money_tokens(l)]
            ex, evs = llm_reader.merge(ex, ex_llm, tokens, " ".join(l for pg in (native + ocr) for l in pg["lines"]))
            for status, title, detail in evs:
                emit("verify", status, title, detail)
            ex["reader_flags"] = list(dict.fromkeys((ex.get("reader_flags") or []) + flags + (ex.get("reader_flags") or [])))
        except llm_reader.ReaderError as e:
            emit("extract", "warn", "Second reader unavailable; continuing with the rule reader only", dict(reason=str(e)))
            ex["reader_flags"] = list(dict.fromkeys((ex.get("reader_flags") or []) + ["SECOND_READER_UNAVAILABLE"]))
    db.update_run(run_id, extraction=ex)
    # ---- 5. deterministic checks (read-only pre-check, shown step by step) -----------------------------------------
    conn = db.connect()
    pre = evaluate(ex, Ref(conn), sha=sha)
    conn.close()
    for c in pre["checks"]:
        emit("check:" + c["check"], {"ok": "ok", "warn": "warn", "fail": "fail", "skip": "skip"}[c["status"]], c["check"].capitalize(), dict(detail=c["detail"], code=c.get("code")))
    # ---- 6. commit (re-checks inside a write lock) ---------------------------------------------------------------------
    final = commit_run(run_id, ex, sha=sha)
    if final["outcome"] == "cleared":
        emit("commit", "ok", "Cleared and reserved", dict(reserved=final["consumed_pretax"], po=final["po_number"], allocations=final["allocations"]))
    elif pre["outcome"] == "cleared":
        emit("commit", "warn", "Balance changed between check and commit: no longer clear", dict(now=final["outcome"], reasons=final["reason_codes"]))
    else:
        emit("commit", "ok", "Nothing reserved", dict(outcome=final["outcome"]))
    final["draft"] = draft(final, ex)
    emit("decide", {"cleared": "ok", "review": "warn", "duplicate": "warn"}.get(final["outcome"], "fail"),
         {"cleared": "Cleared", "review": "Needs review", "duplicate": "Duplicate"}.get(final["outcome"], final["outcome"]),
         dict(outcome=final["outcome"], reasons=final["reason_codes"], next_action=final["next_action"]))
    db.update_run(run_id, status="completed", outcome=final["outcome"], decision=final, extraction=ex,
                  finished_at=time.time(), duration_ms=int((time.time() - t0) * 1000))


def evaluate_dup_hash(sha):
    return dict(outcome="duplicate", reason_codes=["DUPLICATE_FILE_HASH"], flags=[], checks=[dict(check="duplicate check", status="fail", code="DUPLICATE_FILE_HASH",
                detail="This exact file was already processed.")], next_action="This exact file was already processed. Link to the earlier record; nothing consumed.",
                consumed_pretax="0.00", po_number=None, allocations=[], candidates=[], vendor_id=None, pretax=None,
                explanation="This exact file was already processed.")


def _confident(ex):
    """Rule reader is confident: native text, all required fields present, amounts reconcile."""
    return ("native" in (ex.get("source_pages") or [])) and bool(ex.get("invoice_number") and ex.get("invoice_date") and ex.get("gross")) and _reconciles(ex)


_FOOTER = re.compile(r"signature|computer generated|payment terms|thank you|jurisdiction|ifsc|a/c no|authori[sz]ed signatory", re.I)


def _order_score(lines):
    """Footer words should come in the second half of an upright page; positive = upright reading order."""
    half = len(lines) // 2
    return sum(bool(_FOOTER.search(l)) for l in lines[half:]) - sum(bool(_FOOTER.search(l)) for l in lines[:half])


_KW = re.compile(r"invoice|total|amount|date|bill|tax|gst|qty|quantity|price|rate|payment|due|order|receipt|description|subtotal|balance|vendor|supplier|customer|gstin|account|ifsc", re.I)


def _kw_score(lines):
    """How invoice-like is this OCR text? Upright pages mention several invoice words; sideways ones read as noise."""
    return len({m.group(0).lower() for l in lines for m in _KW.finditer(l)})


def _reconciles(ex):
    return rule_reader.reconciles(ex)


def _summary(ex):
    keys = ("vendor_name", "invoice_number", "invoice_date", "currency", "po_reference", "subtotal", "tax", "gross", "prepaid", "amount_due")
    return {k: ex.get(k) for k in keys if ex.get(k)} | dict(line_items=len(ex.get("lines") or []), evidence=ex.get("evidence"))
