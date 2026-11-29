"""SQLite storage: reference data, ledger (the source of truth for PO balances), runs and their events."""
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from decimal import Decimal as D

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS vendors(vendor_id TEXT PRIMARY KEY, doc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS purchase_orders(po_number TEXT PRIMARY KEY, vendor_id TEXT, currency TEXT, status TEXT, issued TEXT);
CREATE TABLE IF NOT EXISTS po_lines(po_number TEXT, line_no INTEGER, description TEXT, uom TEXT, qty TEXT,
    unit_price TEXT, authorized_pretax TEXT, PRIMARY KEY(po_number, line_no));
-- One row per amount reserved against a PO line. The UNIQUE key is the idempotency guard: the same invoice can
-- never be charged to the same line twice, even if a request is retried.
CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, run_id TEXT, vendor_id TEXT,
    invoice_number TEXT, norm_number TEXT, invoice_date TEXT, po_number TEXT, line_no INTEGER, pretax TEXT, gross TEXT,
    file_sha256 TEXT, created_at REAL, note TEXT,
    UNIQUE(vendor_id, norm_number, po_number, line_no));
CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, filename TEXT, sha256 TEXT, size INTEGER, pdf_path TEXT,
    status TEXT, outcome TEXT, created_at REAL, finished_at REAL, duration_ms INTEGER, extraction TEXT, decision TEXT,
    resolved TEXT, versions TEXT);
CREATE TABLE IF NOT EXISTS run_events(id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts REAL, seq INTEGER,
    stage TEXT, status TEXT, title TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS ix_events_run ON run_events(run_id, id);
CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts REAL, action TEXT, actor TEXT,
    reason TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
-- What reviewers have taught the system. Each row is one confirmed mapping; 'uses' counts how often it later saved a review.
CREATE TABLE IF NOT EXISTS learned(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, vendor_id TEXT, key TEXT, value TEXT, source_run TEXT,
    confirmations INTEGER DEFAULT 1, uses INTEGER DEFAULT 0, created_at REAL, active INTEGER DEFAULT 1, label TEXT,
    UNIQUE(kind, vendor_id, key));
"""


def connect():
    conn = sqlite3.connect(config.DB_PATH, timeout=30, isolation_level=None)  # autocommit; we open transactions explicitly
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def tx(conn):
    """Write transaction that takes the write lock up front (BEGIN IMMEDIATE) so check-then-write is atomic."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def init():
    c = connect()
    c.executescript(SCHEMA)
    c.close()


def norm_number(n):
    import re
    return re.sub(r"[^A-Z0-9]", "", (n or "").upper())


def seed(reset_runs=True):
    """(Re)load reference data and the starting ledger from data/*.json."""
    init()
    c = connect()
    d = config.DATA_DIR
    load = lambda f: json.load(open(os.path.join(d, f)))
    with tx(c):
        for t in ("vendors", "purchase_orders", "po_lines", "ledger"):
            c.execute(f"DELETE FROM {t}")
        if reset_runs:
            for t in ("runs", "run_events", "reviews", "learned"):
                c.execute(f"DELETE FROM {t}")
        for v in load("vendors.json"):
            c.execute("INSERT INTO vendors VALUES(?,?)", (v["vendor_id"], json.dumps(v)))
        for p in load("purchase_orders.json"):
            c.execute("INSERT INTO purchase_orders VALUES(?,?,?,?,?)",
                      (p["po_number"], p["vendor_id"], p["currency"], p["status"], p["issued"]))
            for l in p["lines"]:
                c.execute("INSERT INTO po_lines VALUES(?,?,?,?,?,?,?)",
                          (p["po_number"], l["line_no"], l["description"], l["uom"], l["qty"], l["unit_price"],
                           l["authorized_pretax"]))
        for e in load("ledger_seed.json"):
            c.execute("INSERT INTO ledger(kind,run_id,vendor_id,invoice_number,norm_number,invoice_date,po_number,line_no,"
                      "pretax,gross,file_sha256,created_at,note) VALUES('seed',NULL,?,?,?,?,?,?,?,?,?,?,?)",
                      (e["vendor_id"], e["invoice_number"], norm_number(e["invoice_number"]), e["invoice_date"],
                       e["po_number"], e["line_no"], e["pretax"], e["gross"], e.get("file_sha256"), time.time(),
                       "starting ledger"))
        c.execute("DELETE FROM settings")
    c.close()
    if reset_runs:
        for f in os.listdir(config.UPLOAD_DIR):
            try:
                os.remove(os.path.join(config.UPLOAD_DIR, f))
            except OSError:
                pass


# ---------------------------------------------------------------- reference reads (used by the policy engine)
class Ref:
    """Read-only view of reference data and ledger. Pass the connection used inside a transaction at commit time so
    the policy sees the freshest balances."""

    def __init__(self, conn):
        self.c = conn

    def vendors(self):
        return [json.loads(r["doc"]) for r in self.c.execute("SELECT doc FROM vendors ORDER BY vendor_id")]

    def vendor(self, vid):
        r = self.c.execute("SELECT doc FROM vendors WHERE vendor_id=?", (vid,)).fetchone()
        return json.loads(r["doc"]) if r else None

    def po(self, num):
        r = self.c.execute("SELECT * FROM purchase_orders WHERE po_number=?", (num,)).fetchone()
        if not r:
            return None
        po = dict(r)
        po["lines"] = [dict(l) for l in self.c.execute("SELECT * FROM po_lines WHERE po_number=? ORDER BY line_no", (num,))]
        return po

    def resolve_po(self, text):
        """Find a PO from how a vendor might print it: 'PO-104', 'PO104', 'PO 104', 'P.O. No. 104', '104'."""
        import re
        if not text:
            return None
        po = self.po(text)
        if po:
            return po
        key = re.sub(r"[^A-Z0-9]", "", str(text).upper())
        rows = [r["po_number"] for r in self.c.execute("SELECT po_number FROM purchase_orders")]
        hit = [n for n in rows if re.sub(r"[^A-Z0-9]", "", n.upper()) == key]
        if not hit and key.isdigit():                                  # bare number: unique suffix match only
            hit = [n for n in rows if re.sub(r"\D", "", n).lstrip("0") == key.lstrip("0")]
        return self.po(hit[0]) if len(hit) == 1 else None

    def pos_for_vendor(self, vid):
        return [self.po(r["po_number"]) for r in
                self.c.execute("SELECT po_number FROM purchase_orders WHERE vendor_id=? ORDER BY po_number", (vid,))]

    def cleared_on_line(self, po, line_no):
        r = self.c.execute("SELECT pretax FROM ledger WHERE po_number=? AND line_no=?", (po, line_no)).fetchall()
        return sum((D(x["pretax"]) for x in r), D(0))

    def ledger_for_invoice(self, vendor_id, norm):
        return [dict(r) for r in self.c.execute("SELECT * FROM ledger WHERE vendor_id=? AND norm_number=?", (vendor_id, norm))]

    def ledger_for_vendor(self, vendor_id):
        return [dict(r) for r in self.c.execute("SELECT * FROM ledger WHERE vendor_id=?", (vendor_id,))]

    def hash_seen(self, sha):
        r = self.c.execute("SELECT 1 FROM ledger WHERE file_sha256=? LIMIT 1", (sha,)).fetchone()
        if r:
            return True
        r = self.c.execute("SELECT id FROM runs WHERE sha256=? AND outcome IN ('cleared','duplicate') LIMIT 1", (sha,)).fetchone()
        return bool(r)

    def learned(self, kind, vendor_id=None):
        q, a = "SELECT * FROM learned WHERE active=1 AND kind=?", [kind]
        if vendor_id:
            q += " AND vendor_id=?"
            a.append(vendor_id)
        return [dict(r, value=json.loads(r["value"])) for r in self.c.execute(q, a)]

    def policy(self):
        pol = dict(config.DEFAULT_POLICY)
        for r in self.c.execute("SELECT key,value FROM settings"):
            pol[r["key"]] = r["value"]
        return pol


# ---------------------------------------------------------------- runs and events
def new_run(filename, sha, size, pdf_path):
    rid = uuid.uuid4().hex[:10]
    c = connect()
    c.execute("INSERT INTO runs(id,filename,sha256,size,pdf_path,status,created_at) VALUES(?,?,?,?,?,'queued',?)",
              (rid, filename, sha, size, pdf_path, time.time()))
    c.close()
    return rid


def add_event(run_id, stage, status, title, detail=None, seq=None):
    c = connect()
    c.execute("INSERT INTO run_events(run_id,ts,seq,stage,status,title,detail) VALUES(?,?,?,?,?,?,?)",
              (run_id, time.time(), seq, stage, status, title, json.dumps(detail or {}, default=str)))
    c.close()


def events_after(run_id, last_id=0):
    c = connect()
    rows = [dict(r) for r in c.execute("SELECT * FROM run_events WHERE run_id=? AND id>? ORDER BY id", (run_id, last_id))]
    c.close()
    for r in rows:
        r["detail"] = json.loads(r["detail"] or "{}")
    return rows


def get_run(run_id):
    c = connect()
    r = c.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    c.close()
    return _run_row(r) if r else None


def _run_row(r):
    d = dict(r)
    for k in ("extraction", "decision", "resolved", "versions"):
        d[k] = json.loads(d[k]) if d.get(k) else None
    return d


def list_runs(limit=200):
    c = connect()
    rows = [_run_row(r) for r in c.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,))]
    c.close()
    return rows


def update_run(run_id, **kw):
    if not kw:
        return
    for k in ("extraction", "decision", "resolved", "versions"):
        if k in kw and not isinstance(kw[k], str) and kw[k] is not None:
            kw[k] = json.dumps(kw[k], default=str)
    c = connect()
    c.execute(f"UPDATE runs SET {','.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), run_id))
    c.close()


def balances():
    """PO line balances: authorised, cleared, remaining."""
    c = connect()
    out = []
    for l in c.execute("SELECT p.po_number,p.vendor_id,p.currency,p.status,l.line_no,l.description,l.authorized_pretax "
                       "FROM purchase_orders p JOIN po_lines l USING(po_number) ORDER BY p.po_number,l.line_no"):
        rows = c.execute("SELECT pretax FROM ledger WHERE po_number=? AND line_no=?", (l["po_number"], l["line_no"])).fetchall()
        used = sum((D(x["pretax"]) for x in rows), D(0))
        auth = D(l["authorized_pretax"])
        out.append(dict(po_number=l["po_number"], vendor_id=l["vendor_id"], currency=l["currency"], status=l["status"],
                        line_no=l["line_no"], description=l["description"], authorized=f"{auth:.2f}", cleared=f"{used:.2f}",
                        remaining=f"{auth - used:.2f}"))
    c.close()
    return out


# ---------------------------------------------------------------- learning from reviewers
def learn(kind, vendor_id, key, value, source_run, label):
    """Remember one reviewer-confirmed mapping. Seeing the same mapping again raises its confirmation count."""
    c = connect()
    row = c.execute("SELECT id FROM learned WHERE kind=? AND vendor_id IS ? AND key=?", (kind, vendor_id, key)).fetchone()
    if row:
        c.execute("UPDATE learned SET confirmations=confirmations+1, value=?, active=1, source_run=? WHERE id=?", (json.dumps(value), source_run, row["id"]))
    else:
        c.execute("INSERT INTO learned(kind,vendor_id,key,value,source_run,created_at,label) VALUES(?,?,?,?,?,?,?)",
                  (kind, vendor_id, key, json.dumps(value), source_run, time.time(), label))
    c.close()


def list_learned():
    c = connect()
    rows = [dict(r, value=json.loads(r["value"])) for r in c.execute("SELECT * FROM learned ORDER BY created_at DESC")]
    c.close()
    return rows


def forget(lid):
    c = connect()
    c.execute("UPDATE learned SET active=0 WHERE id=?", (lid,))
    c.close()


def bump_learned(ids):
    c = connect()
    for i in ids:
        c.execute("UPDATE learned SET uses=uses+1 WHERE id=?", (i,))
    c.close()
