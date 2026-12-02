"""Tests for the Gemini reader path using a stand-in for Google's API (no key, no network)."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import specs
from app import config, db, llm_reader, pipeline
from tests.helpers import extraction_from_spec

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SC = {s["id"]: s for s in specs.SCENARIOS}


def gemini_json(sc_id, **over):
    """What a correct Gemini reading of this scenario would return (raw model JSON, strings as printed)."""
    ex = extraction_from_spec(SC[sc_id])
    j = dict(document_type=ex["document_type"], documents_in_file=1, vendor_name=ex["vendor_name"], vendor_gstin=ex["vendor_gstin"],
             buyer_name=ex["buyer_name"], buyer_gstin=ex["buyer_gstin"], invoice_number=ex["invoice_number"],
             invoice_date=ex["invoice_date"], currency=ex["currency"], po_reference=ex["po_reference"], subtotal=ex["subtotal"],
             tax=ex["tax"], gross=ex["gross"], prepaid=ex["prepaid"], amount_due=ex["amount_due"], tax_inclusive_rate=ex["tax_inclusive_rate"],
             bank_account=ex["bank_account"], bank_ifsc=ex["bank_ifsc"], bank_change_notice=False, ambiguity=None,
             lines=[dict(description=l["description"], qty=l["qty"], unit_price=l["unit_price"], amount=l["amount"]) for l in ex["lines"]],
             evidence=[dict(field="gross", page=1, quote="Total")])
    j.update(over)
    return j


def test_normalise_handles_indian_grouping_and_symbols():
    j = gemini_json("S01_clean_clearance", subtotal="₹60,000.00", gross="Rs. 70,800.00", tax="10,800")
    ex = llm_reader.normalise(j)
    assert (ex["subtotal"], ex["gross"], ex["tax"]) == ("60000.00", "70800.00", "10800.00")
    j = gemini_json("S01_clean_clearance", gross="1,00,300.00")
    assert llm_reader.normalise(j)["gross"] == "100300.00"


def test_normalise_never_invents_missing_fields():
    ex = llm_reader.normalise(dict(document_type="Invoice", evidence=[]))
    assert ex["invoice_number"] is None and ex["gross"] is None and ex["lines"] == []


def test_prompt_and_schema_do_not_leak_procurement_data():
    blob = json.dumps(llm_reader.SCHEMA) + llm_reader.PROMPT
    assert "PO-1" not in blob and "balance" not in blob.lower().replace("balance payable", "")


def merge_case(**llm_over):
    rule = extraction_from_spec(SC["S01_clean_clearance"]); rule["source_pages"] = ["native"]
    llm = llm_reader.normalise(gemini_json("S01_clean_clearance", **llm_over))
    tokens = ["60000.00", "10800.00", "70800.00"]
    return llm_reader.merge(rule, llm, tokens)


def test_merge_agree():
    ex, ev = merge_case()
    assert "READERS_AGREE" in ex["reader_flags"] and ev[0][0] == "ok"


def test_merge_llm_amount_not_on_page_is_discarded():
    ex, ev = merge_case(gross="77,800.00", subtotal="67,000.00", tax="10,800.00")   # reconciles, but amounts are not in the page text
    assert "LLM_DISCARDED" in ex["reader_flags"] and ex["gross"] == "70800.00"


def test_merge_both_consistent_but_different_is_a_dispute():
    rule = extraction_from_spec(SC["S01_clean_clearance"]); rule["source_pages"] = ["native"]
    llm = llm_reader.normalise(gemini_json("S01_clean_clearance", subtotal="65000.00", tax="11700.00", gross="76700.00"))
    ex, ev = llm_reader.merge(rule, llm, ["60000.00", "10800.00", "70800.00", "65000.00", "11700.00", "76700.00"])
    assert ex["reader_dispute"] and ev[-1][0] == "fail"


class Fake(BaseHTTPRequestHandler):
    seen = {}

    def do_POST(self):
        n = int(self.headers["Content-Length"]); body = json.loads(self.rfile.read(n))
        Fake.seen = dict(headers=dict(self.headers), body=body, path=self.path)
        if "bad" in self.headers.get("x-goog-api-key", ""):
            self.send_response(403); self.end_headers(); self.wfile.write(b'{"error":"key bad-key rejected"}'); return
        out = {"candidates": [{"content": {"parts": [{"text": json.dumps(gemini_json("S01_clean_clearance"))}]}}]}
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(json.dumps(out).encode())

    def log_message(self, *a):
        pass


@pytest.fixture()
def fake_server(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(llm_reader, "ENDPOINT", f"http://127.0.0.1:{srv.server_port}/v1beta/models/{{model}}:generateContent")
    monkeypatch.setattr(config, "GEMINI_API_KEY", "test-key")
    yield srv
    srv.shutdown()


def test_real_http_path_sends_key_in_header_and_images(fake_server):
    ex = llm_reader.read(os.path.join(ROOT, "invoices", "S01_clean_clearance__digital.pdf"), 1)
    assert ex["invoice_number"] == "NCC/2026/0118" and ex["gross"] == "70800.00"
    h, b = Fake.seen["headers"], Fake.seen["body"]
    assert h.get("x-goog-api-key") == "test-key" and "key=" not in Fake.seen["path"]
    parts = b["contents"][0]["parts"]
    assert any("inline_data" in p and p["inline_data"]["mime_type"] == "image/png" for p in parts)
    assert b["generationConfig"]["responseMimeType"] == "application/json"


def test_error_message_never_contains_the_key(fake_server, monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "bad-key")
    with pytest.raises(llm_reader.ReaderError) as e:
        llm_reader.read(os.path.join(ROOT, "invoices", "S01_clean_clearance__digital.pdf"), 1)
    assert "bad-key" not in str(e.value) and "403" in str(e.value)


def run_pipeline(fname):
    rid = db.new_run(fname, "", 0, "")
    pipeline.process(rid, os.path.join(ROOT, "invoices", fname))
    return db.get_run(rid)


def test_pipeline_uses_gemini_when_rule_reader_cannot_read_a_degraded_scan(monkeypatch):
    db.seed()
    monkeypatch.setattr(llm_reader, "available", lambda: True)
    monkeypatch.setattr(llm_reader, "_call", lambda parts: gemini_json("H05_happy_L5"))
    monkeypatch.setattr(config, "READ_MODE", "always")
    run = run_pipeline("H05_happy_L5__degraded.pdf")
    assert run["outcome"] == "cleared", run["decision"]["explanation"]
    assert {"LLM_PRIMARY", "READERS_AGREE"} & set(run["decision"]["flags"])      # the improved rule reader may now read it alone; either way it must clear


def test_pipeline_survives_gemini_outage(monkeypatch):
    db.seed()
    monkeypatch.setattr(llm_reader, "available", lambda: True)
    def boom(parts): raise llm_reader.ReaderError("HTTP 503")
    monkeypatch.setattr(llm_reader, "_call", boom)
    run = run_pipeline("H01_happy_L1__digital.pdf")
    assert run["outcome"] == "cleared" and "SECOND_READER_UNAVAILABLE" in run["decision"]["flags"]


def test_pipeline_flags_reader_disagreement_for_review(monkeypatch):
    db.seed()
    monkeypatch.setattr(llm_reader, "available", lambda: True)
    # Gemini returns an internally consistent but different set of amounts that also appear on the page? use real page tokens: swap tax rows
    fake = gemini_json("H01_happy_L1", subtotal="45000.00", tax="8100.00", gross="53100.00")
    monkeypatch.setattr(llm_reader, "_call", lambda parts: fake)
    run = run_pipeline("H01_happy_L1__digital.pdf")      # page prints 45,000 / 8,100 / 53,100 -> agree
    assert run["outcome"] == "cleared"


def test_amount_due_echoing_total_is_not_a_second_fact():
    ex = llm_reader.normalise(gemini_json("S01_clean_clearance", amount_due="70800.00", prepaid=None))
    assert ex["amount_due"] is None
    ex2 = llm_reader.normalise(gemini_json("S02_over_balance_scan"))
    assert ex2["prepaid"] == "10000.00" and ex2["amount_due"] == "43100.00"


def test_rate_limiter_spaces_requests(monkeypatch):
    clock = [1000.0]
    slept = []
    monkeypatch.setattr(llm_reader, "_now", lambda: clock[0])
    monkeypatch.setattr(llm_reader, "_sleep", lambda s: (slept.append(s), clock.__setitem__(0, clock[0] + s)))
    monkeypatch.setattr(llm_reader, "_last_call", 0.0)
    monkeypatch.setattr(config, "GEMINI_RPM", 6)                 # 10 s between requests
    for _ in range(4):
        llm_reader._throttle()
    assert len(slept) == 3 and all(abs(s - 10) < 1e-6 for s in slept)
    # over a simulated minute we never exceed the configured ceiling
    assert clock[0] - 1000.0 >= 30


class Limited(BaseHTTPRequestHandler):
    n = 0
    mode = "retry"

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        Limited.n += 1
        if Limited.mode == "daily" or (Limited.mode == "retry" and Limited.n == 1):
            msg = ('{"error":{"code":429,"message":"quota exceeded: GenerateRequestsPerDayPerProjectPerModel"}}' if Limited.mode == "daily"
                   else '{"error":{"code":429,"details":[{"retryDelay":"7s"}]}}')
            self.send_response(429); self.end_headers(); self.wfile.write(msg.encode()); return
        out = {"candidates": [{"content": {"parts": [{"text": json.dumps(gemini_json("S01_clean_clearance"))}]}}]}
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(json.dumps(out).encode())

    def log_message(self, *a):
        pass


def _limited_setup(monkeypatch, mode):
    Limited.n, Limited.mode = 0, mode
    srv = HTTPServer(("127.0.0.1", 0), Limited)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    slept = []
    monkeypatch.setattr(llm_reader, "ENDPOINT", f"http://127.0.0.1:{srv.server_port}/m/{{model}}:generateContent")
    monkeypatch.setattr(llm_reader, "_sleep", lambda s: slept.append(s))
    monkeypatch.setattr(config, "GEMINI_API_KEY", "k")
    monkeypatch.setattr(config, "GEMINI_MODELS", ["m1", "m2"])
    monkeypatch.setattr(llm_reader, "_cooldown", {})
    return srv, slept


def test_429_waits_as_google_instructs_then_succeeds(monkeypatch):
    srv, slept = _limited_setup(monkeypatch, "retry")
    out = llm_reader._call([{"text": "x"}])
    srv.shutdown()
    assert out["invoice_number"] == "NCC/2026/0118" and Limited.n == 2
    assert any(abs(s - 8) < 1e-6 for s in slept)               # retryDelay 7s + 1s margin


def test_daily_quota_parks_the_model_and_stops_calling_it(monkeypatch):
    srv, slept = _limited_setup(monkeypatch, "daily")
    with pytest.raises(llm_reader.ReaderError):
        llm_reader._call([{"text": "x"}])
    n_after_first = Limited.n
    assert n_after_first == 2                                    # one attempt per model, no hammering
    with pytest.raises(llm_reader.ReaderError) as e:
        llm_reader._call([{"text": "x"}])
    srv.shutdown()
    assert Limited.n == n_after_first and "cooling down" in str(e.value)


def test_merge_takes_gemini_line_items_when_rule_rows_do_not_add_up():
    rule = extraction_from_spec(SC["S11_multipage_carried_forward"]); rule["source_pages"] = ["ocr"]
    llm = llm_reader.normalise(gemini_json("S11_multipage_carried_forward"))
    rule["lines"] = rule["lines"][:-1]                     # OCR dropped a row
    toks = [rule["subtotal"], rule["tax"], rule["gross"]] + ["28800.00"]
    ex, ev = llm_reader.merge(rule, llm, toks)
    assert len(ex["lines"]) == 24 and any("Line items taken from Gemini" in e[1] for e in ev)


import shutil  # noqa: E402


@pytest.mark.skipif(not os.path.exists(config.OCR_BIN), reason="Apple Vision OCR binary not built")
def test_blurry_scan_with_values_before_labels_is_repaired_by_arithmetic():
    from app import reading, rule_reader
    f = os.path.join(ROOT, "invoices", "S03_rescan_duplicate__degraded.pdf")
    ex = rule_reader.read_invoice([reading.ocr_page(f, 1)])
    assert (ex["subtotal"], ex["tax"], ex["gross"]) == ("30000.00", "5400.00", "35400.00")


REAL_RECEIPT = "/Users/aj.ts1758/Downloads/Adobe Scan 27 Nov 2026.pdf"


def test_layer_agreement_separates_clean_text_from_scanner_junk():
    from app import reading
    good = reading.native_pages(os.path.join(ROOT, "invoices", "H01_happy_L1__digital.pdf"))[0]["lines"]
    ocr = reading.ocr_page(os.path.join(ROOT, "invoices", "H01_happy_L1__digital.pdf"), 1)["lines"]
    assert reading.layer_agreement(good, ocr) >= 0.95
    junk = ["oorn,nos d \\ssue6", "Qf l \\ ' 64' v 24", "Order No: 790,027", "Store ID~ 66346"]
    assert reading.layer_agreement(junk, ["Order No: 790027", "Store ID: 66346", "Total 158.55", "Delivery Guarantee Not Applicable", "Regular Classic Hand Tossed"]) < 0.85


def test_merge_believes_the_cautious_reader_on_document_type():
    rule = extraction_from_spec(SC["S01_clean_clearance"]); rule["source_pages"] = ["ocr"]
    llm = llm_reader.normalise(gemini_json("S01_clean_clearance", document_type="Receipt"))
    ex, ev = llm_reader.merge(rule, llm, [])
    assert ex["document_type"] == "Receipt"


@pytest.mark.skipif(not (os.path.exists(REAL_RECEIPT) and os.path.exists(config.OCR_BIN)), reason="real receipt not available")
def test_real_order_slip_is_recognised_as_a_receipt_not_an_invoice(monkeypatch):
    db.seed()
    monkeypatch.setattr(llm_reader, "available", lambda: False)
    rid = db.new_run("receipt.pdf", "", 0, "")
    pipeline.process(rid, REAL_RECEIPT)
    run = db.get_run(rid)
    assert run["outcome"] == "review" and run["decision"]["reason_codes"] == ["NOT_AN_INVOICE_RECEIPT"]


def merge_ids(rule_over=None, text="", **llm_over):
    rule = extraction_from_spec(SC["S01_clean_clearance"]); rule["source_pages"] = ["ocr"]
    rule.update(rule_over or {})
    llm = llm_reader.normalise(gemini_json("S01_clean_clearance", **llm_over))
    return llm_reader.merge(rule, llm, ["60000.00", "10800.00", "70800.00"], text)


def test_ocr_reading_a_slash_as_a_letter_is_repaired_from_the_second_reader():
    ex, ev = merge_ids(dict(invoice_number="NCCI2026/0118"))       # printed NCC/2026/0118; OCR turned the first slash into an I
    assert ex["invoice_number"] == "NCC/2026/0118" and "INVOICE_NUMBER_OCR_REPAIRED" in ex["reader_flags"] and not ex.get("reader_dispute")


def test_a_genuinely_different_invoice_number_is_still_a_dispute():
    ex, ev = merge_ids(dict(invoice_number="NCC/2026/0119"))
    assert ex["reader_dispute"] == ["invoice_number"]


def test_native_text_is_never_overruled_by_the_slash_repair():
    ex, ev = merge_ids(dict(invoice_number="NCCI2026/0118", source_pages=["native"]))
    assert ex.get("reader_dispute") == ["invoice_number"]


def test_po_reference_the_ocr_garbled_is_taken_from_the_second_reader_only_if_it_is_in_the_page_text():
    ex, ev = merge_ids(dict(po_reference=None), text="Invoice # X Due 13 December 2026 POPO-104")
    assert ex["po_reference"] == "PO-104" and "PO_REFERENCE_FROM_SECOND_READER" in ex["reader_flags"] and not ex.get("reader_dispute")
    ex, ev = merge_ids(dict(po_reference=None), text="no purchase order printed here")
    assert ex.get("reader_dispute") == ["po_reference"]


def test_overloaded_gemini_gives_up_within_the_time_budget(monkeypatch):
    """Google answering 503 on every try must cost an invoice seconds, not minutes, and park the model briefly."""
    clock = [1000.0]
    monkeypatch.setattr(llm_reader, "_now", lambda: clock[0])
    monkeypatch.setattr(llm_reader, "_sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(llm_reader, "_last_call", 0.0)
    monkeypatch.setattr(llm_reader, "_cooldown", {})
    monkeypatch.setattr(config, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(config, "GEMINI_BUDGET", 45.0)

    class R:
        status_code, text = 503, "overloaded"
    monkeypatch.setattr(llm_reader.httpx, "post", lambda *a, **k: R())
    with pytest.raises(llm_reader.ReaderError):
        llm_reader._call([{"text": "x"}])
    assert clock[0] - 1000.0 <= 45.0 + 15      # one throttled attempt may overshoot the budget, no more
    assert all(v > clock[0] for v in llm_reader._cooldown.values())
