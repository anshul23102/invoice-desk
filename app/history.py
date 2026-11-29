"""Recorded example runs, so the dashboard is not empty when a free host wakes with a fresh disk.
They are real pipeline runs of bundled sample invoices (rule reader only, so no AI quota is spent), chosen so they do not touch
the purchase orders used by the three starter examples or the edge-case demos."""
import json
import os
import shutil

from . import config, db, pipeline, reading

SAMPLES = ["H02_happy_L2__digital.pdf", "H04_happy_L4__digital.pdf", "H06_happy_L6__digital.pdf", "H07_happy_L7__digital.pdf",
           "H08_happy_L8__digital.pdf", "R02_whole_rupee_no_decimals__digital.pdf", "H02_happy_L2__digital.pdf",
           "S09_missing_invoice_number__digital.pdf", "S13_delivery_note__digital.pdf", "S14_foreign_currency__digital.pdf",
           "S22_wrong_buyer__digital.pdf", "U03_not_a_pdf__digital.pdf"]   # the second H02 is an exact resend: the duplicate example


def seed():
    ids = []
    for name in SAMPLES:
        src = os.path.join(config.ROOT, "invoices", name)
        if not os.path.isfile(src):
            continue
        raw = open(src, "rb").read()
        rid = db.new_run(name, reading.sha256_bytes(raw), len(raw), "")
        dst = os.path.join(config.UPLOAD_DIR, f"{rid}.src")
        shutil.copy(src, dst)
        db.update_run(rid, pdf_path=dst)
        pipeline.NO_SECOND_READER.add(rid)
        pipeline.process(rid, dst, name)
        ids.append(rid)
    c = db.connect()
    c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('demo_history',?)", (json.dumps(ids),))
    c.close()
    return ids


def count():
    c = db.connect()
    row = c.execute("SELECT value FROM settings WHERE key='demo_history'").fetchone()
    ids = json.loads(row[0]) if row else []
    n = sum(1 for i in ids if c.execute("SELECT 1 FROM runs WHERE id=?", (i,)).fetchone())
    c.close()
    return n
