"""HTTP API + static UI. Run: .venv313/bin/uvicorn app.main:app --port 8780"""
import asyncio
import csv
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import threading
import time
from decimal import Decimal as D

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db, ingest, learning, llm_reader, pipeline, reading
from .commit import commit_run

app = FastAPI(title="Invoice Desk")
_slots = threading.BoundedSemaphore(4)          # at most 4 invoices processed at once (protects LibreOffice, OCR and the Gemini limit)


def public_run(r, base=""):
    """The stable, documented shape other systems integrate against (REST response, webhook body, MCP tool result)."""
    d, ex = r.get("decision") or {}, r.get("extraction") or {}
    return dict(
        id=r["id"], status=r["status"], outcome=r["outcome"], reason_codes=d.get("reason_codes", []), flags=d.get("flags", []),
        explanation=d.get("explanation"), next_action=d.get("next_action"), file=r["filename"], processing_ms=r["duration_ms"],
        invoice=dict(vendor=ex.get("vendor_name"), vendor_id=d.get("vendor_id"), number=ex.get("invoice_number"), date=ex.get("invoice_date"),
                     currency=ex.get("currency"), po_reference=ex.get("po_reference"), document_type=ex.get("document_type")),
        amounts=dict(subtotal=ex.get("subtotal"), tax=ex.get("tax"), total=ex.get("gross"), pretax_for_po=d.get("pretax"),
                     prepaid=ex.get("prepaid"), amount_due=ex.get("amount_due")),
        po=dict(number=d.get("po_number"), allocations=d.get("allocations", []), reserved_pretax=d.get("consumed_pretax")),
        draft_message=d.get("draft"), candidates=d.get("candidates", []),
        links=dict(self=f"{base}/api/v1/invoices/{r['id']}", case_file=f"{base}/api/runs/{r['id']}/export", document=f"{base}/api/runs/{r['id']}/pdf",
                   ui=f"{base}/#/run/{r['id']}"))


def _notify_webhook(rid):
    url = os.environ.get("PS1_WEBHOOK_URL")
    if not url:
        return
    import httpx
    body = json.dumps(public_run(db.get_run(rid)), default=str).encode()
    headers = {"Content-Type": "application/json", "X-InvoiceDesk-Event": "invoice.processed"}
    secret = os.environ.get("PS1_WEBHOOK_SECRET")
    if secret:
        headers["X-InvoiceDesk-Signature"] = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    try:
        r = httpx.post(url, content=body, headers=headers, timeout=10)
        db.add_event(rid, "webhook", "ok" if r.status_code < 300 else "warn", f"Webhook delivered ({r.status_code})", dict(url=url.split("?")[0]))
    except Exception as e:
        db.add_event(rid, "webhook", "warn", "Webhook delivery failed", dict(error=type(e).__name__, url=url.split("?")[0]))


def _run_limited(*a, **k):
    with _slots:
        pipeline.process(*a, **k)
    try:
        _notify_webhook(a[0])
    except Exception:
        pass


def _require_admin(token):
    """Destructive or policy-changing actions need PS1_ADMIN_TOKEN when one is set (always set it on a public deployment)."""
    want = os.environ.get("PS1_ADMIN_TOKEN")
    if want and not hmac.compare_digest(token or "", want):
        raise HTTPException(401, "Admin token required for this action.")


_hits = {}


def _rate_limit(request: Request):
    """Per-visitor cap on anything that starts a run, so a public link cannot burn the Gemini quota. PS1_RATE_PER_MIN (default 15)."""
    limit = int(os.environ.get("PS1_RATE_PER_MIN", "15"))
    ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "?")).split(",")[0].strip()
    now = time.time()
    q = [t for t in _hits.get(ip, []) if now - t < 60]
    if len(q) >= limit:
        raise HTTPException(429, f"Too many uploads from your address: wait a minute and try again (limit {limit} a minute).")
    q.append(now)
    _hits[ip] = q


def _cleanup_uploads(days=3):
    cutoff = time.time() - days * 86400
    try:
        for f in os.listdir(config.UPLOAD_DIR):
            fp = os.path.join(config.UPLOAD_DIR, f)
            if os.path.isfile(fp) and os.path.getmtime(fp) < cutoff:
                os.remove(fp)
    except OSError:
        pass


_cleanup_uploads()


@app.get("/favicon.svg", include_in_schema=False)
def favicon():
    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="#171717"/><path d="M9 11h14M9 16h14M9 21h8" stroke="#fff" stroke-width="2.6" stroke-linecap="round"/></svg>'
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/healthz")
def healthz():
    return {"ok": True}


_ocr_cache = {"t": 0, "v": None}


def _ocr_status():
    if time.time() - _ocr_cache["t"] > 120:
        eng = reading.ocr_engine()
        ok = False
        if eng:
            try:                                                # a real round trip on a tiny generated image
                from PIL import Image, ImageDraw, ImageFont
                im = Image.new("RGB", (900, 160), "white")
                ImageDraw.Draw(im).text((30, 50), "TOTAL 1,234.00", fill="black", font=ImageFont.load_default(size=56))
                tmp = os.path.join(config.UPLOAD_DIR, "_selftest.png")
                im.save(tmp)
                lines, _, _ = reading.ocr_png(tmp)
                ok = any("1,234" in l or "1234" in l for l in lines)
                os.remove(tmp)
            except Exception:
                ok = False
        _ocr_cache.update(t=time.time(), v=dict(engine=eng, ok=ok))
    return _ocr_cache["v"]


@app.get("/api/status")
def system_status():
    return dict(ai=llm_reader.status(), ocr=_ocr_status(), running=sum(1 for r in db.list_runs(50) if r["status"] in ("queued", "running")),
                notice=os.environ.get("PS1_DEMO_NOTICE", ""), admin_protected=bool(os.environ.get("PS1_ADMIN_TOKEN")))


@app.post("/api/status/probe")
def status_probe(request: Request):
    _rate_limit(request)
    return llm_reader.probe()


ASSUME_DEFAULTS = {"manual_minutes": "10", "manual_cost": "780", "review_minutes": "4"}


def _assumptions():
    c = db.connect()
    rows = {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM settings WHERE key LIKE 'assume_%'")}
    c.close()
    return {k: rows.get("assume_" + k, v) for k, v in ASSUME_DEFAULTS.items()}


class AssumeReq(BaseModel):
    manual_minutes: str
    manual_cost: str
    review_minutes: str


@app.get("/api/assumptions")
def get_assumptions():
    return _assumptions()


@app.post("/api/assumptions")
def set_assumptions(req: AssumeReq, x_admin_token: str | None = Header(default=None)):
    _require_admin(x_admin_token)
    c = db.connect()
    for k, v in req.model_dump().items():
        try:
            if D(v) < 0 or D(v) > 1000000:
                raise ValueError
        except Exception:
            raise HTTPException(422, f"{k} must be a non-negative number.")
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", ("assume_" + k, str(D(v))))
    c.close()
    return _assumptions()


RISK_CODES = {"DUPLICATE_FILE_HASH", "DUPLICATE_OF_EXISTING", "POSSIBLE_REVISION", "PO_BALANCE_EXCEEDED", "BANK_DETAILS_CHANGED", "VENDOR_NOT_APPROVED",
              "VENDOR_BLOCKED", "PO_VENDOR_MISMATCH", "UNIT_PRICE_MISMATCH", "CURRENCY_MISMATCH", "BUYER_MISMATCH", "ARITHMETIC_MISMATCH", "TAX_TYPE_MISMATCH"}


@app.get("/api/impact")
def impact():
    """What the tool has done, in business terms. Time and cost use the editable assumptions, shown beside every number."""
    a = _assumptions()
    runs = [summary(r) for r in db.list_runs(5000) if r["status"] in ("completed", "failed")]
    n = len(runs)
    touchless = [r for r in runs if r["outcome"] == "cleared" and not r["resolved"]]
    reviewed = [r for r in runs if r["outcome"] in ("review", "rejected") or r["resolved"]]
    g = lambda r: D(r["gross"]) if r.get("gross") else D(0)
    risky = [r for r in runs if r["outcome"] in ("review", "duplicate", "rejected") and set(r["reasons"]) & RISK_CODES]
    dup = [r for r in runs if r["outcome"] == "duplicate"]
    avg_s = (sum(r["duration_ms"] or 0 for r in runs) / n / 1000) if n else 0
    return dict(invoices=n, touchless=len(touchless), touchless_rate=(len(touchless) / n if n else 0), needing_a_person=len(reviewed),
                avg_seconds=round(avg_s, 1), manual_minutes_per_invoice=float(a["manual_minutes"]),
                hours_avoided=round(len(touchless) * float(a["manual_minutes"]) / 60, 1),
                cost_avoided=str(D(a["manual_cost"]) * len(touchless)),
                held_back_value=str(sum((g(r) for r in risky), D(0))), held_back_count=len(risky),
                duplicates_value=str(sum((g(r) for r in dup), D(0))), duplicates_count=len(dup),
                review_hours=round(len(reviewed) * float(a["review_minutes"]) / 60, 1), assumptions=a)


def _require_key(x_api_key):
    want = os.environ.get("PS1_API_KEY")
    if want and not hmac.compare_digest(x_api_key or "", want):
        raise HTTPException(401, "Missing or wrong X-API-Key.")


@app.middleware("http")
async def security_headers(request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    if not request.url.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-cache")      # always revalidate the app shell so updates show immediately
    if not request.url.path.startswith("/api/"):         # the app shell: no third-party scripts, styles or frames, ever
        resp.headers.setdefault("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; "
                                "frame-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")
    return resp
db.init()
if not db.balances():
    db.seed(reset_runs=False)
if os.environ.get("PS1_SEED_HISTORY") == "1" and not db.list_runs(1):
    from . import history
    threading.Thread(target=history.seed, daemon=True).start()
STATIC = os.path.join(os.path.dirname(__file__), "static")
SAMPLES_DIR = os.path.join(config.ROOT, "invoices")


def summary(r):
    d, ex = r.get("decision") or {}, r.get("extraction") or {}
    return dict(id=r["id"], filename=r["filename"], status=r["status"], outcome=r["outcome"], created_at=r["created_at"],
                duration_ms=r["duration_ms"], reasons=d.get("reason_codes", []), flags=d.get("flags", []),
                vendor=ex.get("vendor_name"), invoice_number=ex.get("invoice_number"), currency=ex.get("currency"),
                pretax=d.get("pretax"), gross=ex.get("gross"), consumed=d.get("consumed_pretax"), po=d.get("po_number"),
                resolved=(r.get("resolved") or {}).get("action"))


def start(path, filename):
    """Keep the upload exactly as received (uploads/<id>.src), then process it on a worker thread."""
    raw = open(path, "rb").read()
    rid = db.new_run(filename, reading.sha256_bytes(raw), len(raw), "")
    src = os.path.join(config.UPLOAD_DIR, f"{rid}.src")
    shutil.move(path, src)
    db.update_run(rid, pdf_path=src)
    threading.Thread(target=_run_limited, args=(rid, src, filename), daemon=True).start()
    return rid


def _clean_name(n):
    return re.sub(r"[^\w.\- ()]", "_", os.path.basename(n or "upload"))[:120] or "upload"


@app.post("/api/runs")
async def upload(request: Request, files: list[UploadFile] = File(default=None), file: UploadFile = File(default=None), combine: str = Form("false")):
    """One or more files. combine=true joins them into ONE document (e.g. photos of the pages of one invoice);
    otherwise each file becomes its own run. (`file` is the old single-file field name, kept so a stale cached page still works.)"""
    _rate_limit(request)
    files = list(files or []) + ([file] if file else [])
    if not files:
        raise HTTPException(400, "No file received.")
    blobs = []
    for f in files[:20]:
        data = await f.read()
        if not data:
            raise HTTPException(400, f"{_clean_name(f.filename)} is empty.")
        if len(data) > config.MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"{_clean_name(f.filename)} is larger than {config.MAX_UPLOAD_BYTES // 1024 // 1024} MB.")
        blobs.append((_clean_name(f.filename), data))
    ids = []
    stamp = int(time.time() * 1000)
    if combine.lower() == "true" and len(blobs) > 1:
        parts = []
        try:
            for i, (name, data) in enumerate(blobs):
                src = os.path.join(config.UPLOAD_DIR, f"tmp-{stamp}-{i}.in")
                open(src, "wb").write(data)
                info = ingest.normalize(src, name, os.path.join(config.UPLOAD_DIR, f"tmp-{stamp}-{i}.pdf"))
                parts.append(info["pdf"])
            out = os.path.join(config.UPLOAD_DIR, f"tmp-{stamp}.upload")
            ingest.combine(parts, out)
        except ingest.IngestError as e:
            raise HTTPException(422, f"{name}: {e.message}")
        ids.append(start(out, f"{blobs[0][0]} (+{len(blobs) - 1} more, combined)"))
    else:
        for i, (name, data) in enumerate(blobs):
            tmp = os.path.join(config.UPLOAD_DIR, f"tmp-{stamp}-{i}.upload")
            open(tmp, "wb").write(data)
            ids.append(start(tmp, name))
    return {"id": ids[0], "ids": ids}


@app.post("/api/v1/invoices")
async def v1_submit(request: Request, file: UploadFile = File(...), wait: bool = Form(True), x_api_key: str | None = Header(default=None)):
    """Integration endpoint: submit ONE invoice file (any supported type). wait=true (default) returns the decision when ready,
    up to 120 s; wait=false returns the run id immediately for polling or a webhook."""
    _require_key(x_api_key)
    _rate_limit(request)
    data = await file.read()
    if not data or len(data) > config.MAX_UPLOAD_BYTES:
        raise HTTPException(413 if data else 400, "Empty file." if not data else "File too large.")
    tmp = os.path.join(config.UPLOAD_DIR, f"tmp-{int(time.time() * 1000)}.upload")
    open(tmp, "wb").write(data)
    rid = start(tmp, _clean_name(file.filename))
    if wait:
        for _ in range(480):
            r = db.get_run(rid)
            if r["status"] in ("completed", "failed"):
                return public_run(r)
            await asyncio.sleep(0.25)
    return JSONResponse(public_run(db.get_run(rid)), status_code=202)


@app.get("/api/v1/invoices/{rid}")
def v1_get(rid: str, x_api_key: str | None = Header(default=None)):
    _require_key(x_api_key)
    r = db.get_run(rid)
    if not r:
        raise HTTPException(404, "No such invoice run.")
    return public_run(r)


@app.get("/api/v1/review-queue")
def v1_queue(x_api_key: str | None = Header(default=None)):
    _require_key(x_api_key)
    return [public_run(r) for r in db.list_runs(200) if r["outcome"] == "review"]


@app.get("/api/runs/{rid}/export")
def export_case(rid: str):
    """The whole case file for one invoice: what was read, every check, the decision, the reviewer trail. For audit."""
    r = db.get_run(rid)
    if not r:
        raise HTTPException(404, "No such run.")
    c = db.connect()
    reviews = [dict(x) for x in c.execute("SELECT * FROM reviews WHERE run_id=? ORDER BY id", (rid,))]
    c.close()
    case = dict(summary=public_run(r), extraction=r["extraction"], decision=r["decision"], events=db.events_after(rid), reviews=reviews,
                versions=r["versions"], original_sha256=r["sha256"])
    return JSONResponse(case, headers={"Content-Disposition": f'attachment; filename="case-{rid}.json"'})


@app.get("/api/runs/{rid}/memo", response_class=HTMLResponse)
def memo(rid: str):
    r = db.get_run(rid)
    if not r:
        raise HTTPException(404, "No such run.")
    c = db.connect()
    reviews = [dict(x) for x in c.execute("SELECT * FROM reviews WHERE run_id=? ORDER BY id", (rid,))]
    c.close()
    from . import memo as memo_page
    return HTMLResponse(memo_page.render(r, reviews))


@app.get("/api/benchmark")
def benchmark():
    """Measured results from tests/eval_run.py on the synthetic test set; empty when no run has been recorded."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "benchmark.json")
    try:
        return json.load(open(path))
    except (OSError, ValueError):
        return {}


@app.get("/api/export/runs.csv")
def export_csv():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["run_id", "received", "file", "vendor", "invoice_number", "invoice_date", "currency", "pretax_for_po", "total", "outcome", "reasons", "po", "reserved_pretax", "seconds"])
    for r in db.list_runs(5000):
        d, ex = r.get("decision") or {}, r.get("extraction") or {}
        w.writerow([r["id"], time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["created_at"])), r["filename"], ex.get("vendor_name"), ex.get("invoice_number"),
                    ex.get("invoice_date"), ex.get("currency"), d.get("pretax"), ex.get("gross"), r["outcome"], "|".join(d.get("reason_codes", [])),
                    d.get("po_number"), d.get("consumed_pretax"), round((r["duration_ms"] or 0) / 1000, 1)])
    return HTMLResponse(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="invoice-runs.csv"'})


@app.get("/api/integration")
def integration_info():
    return dict(api_key_required=bool(os.environ.get("PS1_API_KEY")), webhook_configured=bool(os.environ.get("PS1_WEBHOOK_URL")),
                webhook_signed=bool(os.environ.get("PS1_WEBHOOK_SECRET")), openapi="/docs")


@app.get("/api/runs/{rid}/original")
def original(rid: str):
    src = os.path.join(config.UPLOAD_DIR, f"{rid}.src")
    r = db.get_run(rid)
    if not os.path.exists(src):
        raise HTTPException(404, "Original not found.")
    kind = ingest.sniff(open(src, "rb").read(65536), r["filename"] if r else "")
    mt = {"pdf": "application/pdf", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp",
          "bmp": "image/bmp", "tiff": "image/tiff", "text": "text/plain", "csv": "text/csv", "html": "text/plain"}.get(kind, "application/octet-stream")
    return FileResponse(src, media_type=mt, filename=(r["filename"] if r else f"{rid}"),
                        headers={"Content-Disposition": "attachment" if mt == "application/octet-stream" else "inline"})


@app.get("/api/samples")
def samples():
    gt_path = os.path.join(config.ROOT, "ground_truth.json")
    if not os.path.exists(gt_path):
        return []
    return [dict(file=e["file"], scenario=e["scenario"], variant=e["variant"], description=e["description"],
                 expected=e["expected_decision"]["outcome"], reasons=e["expected_decision"]["reason_codes"],
                 group=e.get("group"), sequence=e.get("sequence"), depends_on=e.get("depends_on"))
            for e in json.load(open(gt_path))]


class SampleReq(BaseModel):
    file: str


@app.post("/api/runs/sample")
def run_sample(req: SampleReq, request: Request):
    _rate_limit(request)
    name = os.path.basename(req.file)
    src = os.path.join(SAMPLES_DIR, name)
    if not os.path.isfile(src):
        raise HTTPException(404, "Unknown sample.")
    tmp = os.path.join(config.UPLOAD_DIR, f"tmp-{int(time.time() * 1000)}.upload")
    shutil.copy(src, tmp)
    return {"id": start(tmp, name)}


@app.get("/api/runs")
def runs():
    return [summary(r) for r in db.list_runs()]


@app.get("/api/runs/{rid}")
def run(rid: str):
    r = db.get_run(rid)
    if not r:
        raise HTTPException(404, "No such run.")
    r["events"] = db.events_after(rid)
    c = db.connect()
    r["reviews"] = [dict(x) for x in c.execute("SELECT * FROM reviews WHERE run_id=? ORDER BY id", (rid,))]
    c.close()
    return r


@app.get("/api/runs/{rid}/pdf")
def pdf(rid: str):
    r = db.get_run(rid)
    if not r or not r.get("pdf_path") or not os.path.exists(r["pdf_path"]):
        raise HTTPException(404, "File not found.")
    return FileResponse(r["pdf_path"], media_type="application/pdf", headers={"Content-Disposition": "inline"})


@app.get("/api/runs/{rid}/stream")
async def stream(rid: str):
    if not db.get_run(rid):
        raise HTTPException(404, "No such run.")

    async def gen():
        last = 0
        while True:
            for e in db.events_after(rid, last):
                last = e["id"]
                yield f"data: {json.dumps(e)}\n\n"
            r = db.get_run(rid)
            if r["status"] in ("completed", "failed"):
                for e in db.events_after(rid, last):          # flush anything written between the two reads
                    last = e["id"]
                    yield f"data: {json.dumps(e)}\n\n"
                yield "event: done\ndata: {}\n\n"
                return
            await asyncio.sleep(0.15)
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/runs/{rid}/retry")
def retry(rid: str):
    r = db.get_run(rid)
    if not r:
        raise HTTPException(404, "No such run.")
    if r["status"] != "failed":
        raise HTTPException(409, "Only runs that failed in processing can be retried.")
    c = db.connect()
    c.execute("DELETE FROM run_events WHERE run_id=?", (rid,))
    c.close()
    db.update_run(rid, status="queued", outcome=None, decision=None)
    src = os.path.join(config.UPLOAD_DIR, f"{rid}.src")
    threading.Thread(target=_run_limited, args=(rid, src if os.path.exists(src) else r["pdf_path"], r["filename"]), daemon=True).start()
    return {"id": rid}


class Review(BaseModel):
    action: str                       # approve | reject
    reason: str
    actor: str = "AP reviewer"
    vendor_id: str | None = None
    po_number: str | None = None
    line_no: int | None = None
    authorize_overage: bool = False
    bank_verified: bool = False
    not_duplicate: bool = False


# Reasons a reviewer can resolve with an override. Everything else needs a corrected invoice, not an override.
RESOLVABLE = {"AMBIGUOUS_VENDOR", "PO_REFERENCE_MISSING", "AMBIGUOUS_PO_LINE", "PO_BALANCE_EXCEEDED", "BANK_DETAILS_CHANGED", "POSSIBLE_DUPLICATE_NUMBER"}


@app.post("/api/runs/{rid}/review")
def review(rid: str, req: Review):
    r = db.get_run(rid)
    if not r:
        raise HTTPException(404, "No such run.")
    if r["outcome"] != "review":
        raise HTTPException(409, "Only runs waiting for review can be reviewed.")
    if len(req.reason.strip()) < 5:
        raise HTTPException(422, "Give a reason (at least a few words); it is written to the audit log.")
    c = db.connect()
    if req.action == "reject":
        c.execute("INSERT INTO reviews(run_id,ts,action,actor,reason,payload) VALUES(?,?,?,?,?,?)", (rid, time.time(), "reject", req.actor, req.reason, "{}"))
        c.close()
        db.update_run(rid, outcome="rejected", resolved=dict(action="rejected", actor=req.actor, reason=req.reason))
        return {"outcome": "rejected"}
    c.close()
    if req.action != "approve":
        raise HTTPException(422, "action must be approve or reject")
    reasons = (r["decision"] or {}).get("reason_codes", [])
    blocked = [x for x in reasons if x not in RESOLVABLE]
    if blocked:
        raise HTTPException(409, f"{', '.join(blocked)} cannot be overridden: the invoice itself needs correcting. Reject it or request a corrected copy.")
    ov = {k: v for k, v in dict(vendor_id=req.vendor_id, po_number=req.po_number, line_no=req.line_no,
                                authorize_overage=req.authorize_overage, bank_verified=req.bank_verified, not_duplicate=req.not_duplicate).items() if v}
    d = commit_run(rid, r["extraction"], sha=None, overrides=ov)
    if d["outcome"] != "cleared":
        raise HTTPException(409, f"Still not clear after the override: {d['explanation']}")
    d["flags"] = list(dict.fromkeys(d["flags"] + ["APPROVED_AFTER_REVIEW"]))
    taught = learning.learn_from_review(rid, r["extraction"], d, ov, reasons)
    c = db.connect()
    c.execute("INSERT INTO reviews(run_id,ts,action,actor,reason,payload) VALUES(?,?,?,?,?,?)", (rid, time.time(), "approve", req.actor, req.reason, json.dumps(ov)))
    c.close()
    db.update_run(rid, outcome="cleared", decision=d, resolved=dict(action="approved", actor=req.actor, reason=req.reason, overrides=ov))
    return {"outcome": "cleared", "consumed_pretax": d["consumed_pretax"], "learned": taught}


@app.get("/api/vendors")
def vendors():
    c = db.connect()
    v = [dict(vendor_id=x["vendor_id"], name=x["name"], status=x["status"]) for x in db.Ref(c).vendors()]
    c.close()
    return v


@app.get("/api/learned")
def learned_list():
    return db.list_learned()


@app.delete("/api/learned/{lid}")
def learned_forget(lid: int, x_admin_token: str | None = Header(default=None)):
    _require_admin(x_admin_token)
    db.forget(lid)
    return {"ok": True}


@app.get("/api/balances")
def balances():
    return db.balances()


@app.get("/api/stats")
def stats():
    from . import history
    rs = [summary(r) for r in db.list_runs(1000)]
    done = [r for r in rs if r["status"] in ("completed", "failed")]
    by = {}
    for r in done:
        by[r["outcome"]] = by.get(r["outcome"], 0) + 1
    cleared = [r for r in done if r["outcome"] == "cleared"]
    touchless = [r for r in cleared if not r["resolved"]]
    held = sum((D(r["gross"]) for r in done if r["outcome"] == "review" and r["gross"]), D(0))
    spent = sum((D(r["consumed"]) for r in cleared if r["consumed"]), D(0))
    reasons = {}
    for r in done:
        for x in r["reasons"]:
            reasons[x] = reasons.get(x, 0) + 1
    return dict(total=len(done), by_outcome=by, touchless=len(touchless),
                touchless_rate=(len(touchless) / len(done)) if done else 0,
                avg_ms=int(sum(r["duration_ms"] or 0 for r in done) / len(done)) if done else 0,
                held_value=str(held), reserved_pretax=str(spent), top_reasons=sorted(reasons.items(), key=lambda t: -t[1])[:8],
                second_reader=dict(enabled=llm_reader.available(), max_requests_per_minute=config.GEMINI_RPM, **llm_reader.STATS), demo_history=history.count())


@app.get("/api/policy")
def get_policy():
    c = db.connect()
    p = db.Ref(c).policy()
    c.close()
    return p


class PolicyReq(BaseModel):
    arithmetic_tolerance: str
    overspend_tolerance: str
    price_tolerance: str
    price_tolerance_pct: str = "0.5"
    overspend_tolerance_pct: str = "1.0"
    overspend_tolerance_cap: str = "5000.00"


@app.post("/api/policy")
def set_policy(req: PolicyReq, x_admin_token: str | None = Header(default=None)):
    _require_admin(x_admin_token)
    for k, v in req.model_dump().items():
        try:
            if D(v) < 0 or D(v) > 100000:
                raise ValueError
        except Exception:
            raise HTTPException(422, f"{k} must be a non-negative number.")
    c = db.connect()
    for k, v in req.model_dump().items():
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(D(v))))
    c.close()
    return get_policy()


@app.post("/api/reset")
def reset(x_admin_token: str | None = Header(default=None)):
    _require_admin(x_admin_token)
    db.seed(reset_runs=True)
    return {"ok": True}


def _asset_version():
    return str(int(max(os.path.getmtime(os.path.join(STATIC, f)) for f in ("app.js", "style.css", "index.html"))))


@app.get("/", response_class=HTMLResponse)
def index():
    """Serve the shell with a version on its script and stylesheet URLs, so a browser can never keep running an old copy."""
    v = _asset_version()
    html = open(os.path.join(STATIC, "index.html")).read().replace('/style.css"', f'/style.css?v={v}"').replace('/app.js"', f'/app.js?v={v}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
