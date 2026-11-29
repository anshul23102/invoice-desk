"""One printable page per invoice: the decision, the reason and the evidence, for someone who will never open the JSON case file."""
import datetime
from decimal import Decimal
from html import escape as e

from . import policy

OUTCOME = {"cleared": "Cleared", "review": "Needs review", "duplicate": "Duplicate", "failed": "Couldn't read", "rejected": "Rejected"}


def _money(v, cur=""):
    if v in (None, ""):
        return "not found"
    try:
        return f"{cur} {policy.money(Decimal(str(v)))}".strip()
    except Exception:
        return str(v)


def _when(ts):
    return datetime.datetime.fromtimestamp(ts).strftime("%d %b %Y, %H:%M") if ts else ""


def render(run, reviews):
    d, ex = run.get("decision") or {}, run.get("extraction") or {}
    cur = ex.get("currency") or ""
    label = OUTCOME.get(run.get("outcome"), run.get("outcome") or "")
    facts = [("Vendor", ex.get("vendor_name")), ("Invoice number", ex.get("invoice_number")), ("Invoice date", ex.get("invoice_date")),
             ("PO reference", ex.get("po_reference")), ("Subtotal", _money(ex.get("subtotal"), cur)), ("Tax", _money(ex.get("tax"), cur)),
             ("Total", _money(ex.get("gross"), cur)), ("Pre-tax tested against the PO", _money(d.get("pretax"), cur))]
    facts_html = "".join(f"<tr><th>{e(k)}</th><td>{e(str(v)) if v not in (None, '') else 'not found'}</td></tr>" for k, v in facts)
    checks_html = "".join(f"<tr class=\"{'ok' if c.get('status') == 'ok' else 'flag'}\"><td>{e(c.get('check', ''))}</td><td>{'Passed' if c.get('status') == 'ok' else 'Attention'}</td><td>{e(c.get('detail', ''))}</td></tr>"
                          for c in d.get("checks", []))
    po = "".join(f"<li>{e(d.get('po_number') or '')} line {a.get('line_no')}: this invoice {_money(a.get('pretax'), cur)}, remaining before it {_money(a.get('remaining'), cur)} of {_money(a.get('authorized'), cur)} authorised</li>"
                 for a in d.get("allocations", []))
    trail = "".join(f"<li>{e(_when(r['ts']))}: {e(r['actor'] or 'reviewer')} {e(r['action'])}d. Reason given: {e(r['reason'] or '')}</li>" for r in reviews)
    draft = (d.get("draft") or {})
    draft_html = f"<h2>Draft message to {e(draft.get('audience', ''))}</h2><pre>{e(draft.get('text', ''))}</pre>" if draft.get("text") else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Decision memo {e(run['id'])} · Invoice Desk</title><link rel="icon" href="/favicon.svg" type="image/svg+xml">
<style>
@font-face{{font-family:"Geist";src:url(/fonts/Geist-Variable.woff2) format("woff2");font-weight:100 900}}
body{{font:15px/1.55 "Geist",system-ui,sans-serif;color:#171717;max-width:780px;margin:32px auto;padding:0 20px}}
h1{{font-size:28px;letter-spacing:-.02em;margin:4px 0 6px}} h2{{font-size:16px;margin:26px 0 8px}}
.meta{{color:#555;font-size:13px}} .verdict{{border:1px solid #d8d8d8;border-radius:10px;padding:14px 16px;margin:16px 0;background:#f7f7f5}}
.next{{margin-top:8px}} table{{width:100%;border-collapse:collapse;font-size:14px}} th,td{{text-align:left;padding:7px 10px;border-bottom:1px solid #e6e6e6;vertical-align:top}}
th{{width:34%;font-weight:500;color:#555}} .checks th{{width:auto}} tr.flag td{{background:#fff7e6}} pre{{white-space:pre-wrap;font:14px/1.5 inherit;background:#f7f7f5;padding:12px;border-radius:8px}}
button{{font:inherit;border:1px solid #171717;background:#171717;color:#fff;border-radius:999px;padding:8px 18px;cursor:pointer}} footer{{margin-top:30px;color:#555;font-size:12px}}
@media print{{button{{display:none}} body{{margin:0}}}}
</style></head><body>
<button id="print" type="button">Print or save as PDF</button><script src="/memo.js"></script>
<p class="meta">Invoice Desk · decision memo · run {e(run['id'])} · {e(_when(run.get('finished_at')))}</p>
<h1>{e(label)}</h1>
<div class="verdict">{e(d.get('explanation') or '')}<div class="next"><b>Next action:</b> {e(d.get('next_action') or '')}</div></div>
<h2>What was read from the invoice</h2><table>{facts_html}</table>
<h2>Every check, in order</h2><table class="checks"><tr><th>Check</th><th>Result</th><th>Detail</th></tr>{checks_html}</table>
{f'<h2>Effect on the purchase order</h2><ul>{po}</ul>' if po else ''}
{f'<h2>Reviewer trail</h2><ul>{trail}</ul>' if trail else ''}
{draft_html}
<footer>File {e(run.get('filename') or '')} · fingerprint {e((run.get('sha256') or '')[:16])} · the decision is made by fixed rules; AI only reads the document.</footer>
</body></html>"""
