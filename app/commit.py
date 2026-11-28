"""The only place that writes to the ledger. Re-runs the policy INSIDE a write transaction so two invoices that arrive
together cannot both spend the same PO balance."""
import time

from .db import Ref, bump_learned, connect, norm_number, tx
from .policy import evaluate


def commit_run(run_id, ex, sha=None, overrides=None):
    conn = connect()
    lids = None
    try:
        with tx(conn):                                   # BEGIN IMMEDIATE: takes the write lock before reading balances
            d = evaluate(ex, Ref(conn), sha=sha, overrides=overrides)
            if d["outcome"] == "cleared":
                for a in d["allocations"]:
                    conn.execute(
                        "INSERT INTO ledger(kind,run_id,vendor_id,invoice_number,norm_number,invoice_date,po_number,line_no,"
                        "pretax,gross,file_sha256,created_at,note) VALUES('run',?,?,?,?,?,?,?,?,?,?,?,?)",
                        (run_id, d["vendor_id"], ex["invoice_number"], norm_number(ex["invoice_number"]), ex["invoice_date"],
                         d["po_number"], a["line_no"], a["pretax"], ex.get("gross"), sha, time.time(),
                         "reviewer override" if "REVIEWER_OVERRIDE" in d["flags"] else "auto-cleared"))
            lids = d.get("learned_ids") if d["outcome"] == "cleared" else None
    finally:
        conn.close()
    if lids:
        bump_learned(lids)
    return d
