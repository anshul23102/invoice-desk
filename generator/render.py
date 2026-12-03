"""Invoice renderer: 8 layout styles + document variants (digital, scan, degraded, photo, hybrid)."""
import io
import os
import random
import subprocess
import tempfile
from decimal import Decimal as D, ROUND_HALF_UP

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from specs import BUYER, UNKNOWN_VENDOR, VENDORS

W, H = A4
FD = "/System/Library/Fonts/Supplemental/"
_FONTS = {
    "Georgia": ("Georgia.ttf", "Georgia Bold.ttf"),
    "Arial": ("Arial.ttf", "Arial Bold.ttf"),
    "Verdana": ("Verdana.ttf", "Verdana Bold.ttf"),
    "Tahoma": ("Tahoma.ttf", "Tahoma Bold.ttf"),
    "Times": ("Times New Roman.ttf", "Times New Roman Bold.ttf"),
    "ArialNarrow": ("Arial Narrow.ttf", "Arial Narrow Bold.ttf"),
}
for fam, (reg, bold) in _FONTS.items():
    pdfmetrics.registerFont(TTFont(fam, FD + reg))
    pdfmetrics.registerFont(TTFont(fam + "-B", FD + bold))

q2 = lambda x: x.quantize(D("0.01"), ROUND_HALF_UP)

# ------------------------------------------------------------------ formatting
def indian(d):
    s = f"{abs(d):.2f}"
    ip, fp = s.split(".")
    if len(ip) > 3:
        head, tail = ip[:-3], ip[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        ip = ",".join(parts + [tail])
    return f"{'-' if d < 0 else ''}{ip}.{fp}"


def western(d):
    return f"{d:,.2f}"


def eu(d):
    return f"{d:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def indian0(d):
    return indian(D(int(d))).rsplit(".", 1)[0]


def money(d, st, cur="INR"):
    g = st["group"]
    if g == "eu":
        return f"{eu(d)} \u20ac"
    if cur == "USD":
        return f"${western(d)}" if st.get("usd_sym") == "$" else f"USD {western(d)}"
    if g == "indian0":
        return f"{st['sym']} {indian0(d)}/-"
    num = indian(d) if st["group"] == "indian" else western(d)
    sym = st["sym"]
    return f"{sym}{num}" if sym == "₹" else f"{sym} {num}"


_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "x x twenty thirty forty fifty sixty seventy eighty ninety".split()


def _below100(n):
    return _ONES[n] if n < 20 else _TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else "")


def words_inr(d):
    n = int(d)
    paise = int((d - n) * 100)
    out = []
    for div, name in ((10000000, "crore"), (100000, "lakh"), (1000, "thousand"), (100, "hundred")):
        if n >= div:
            out.append(f"{_below100(n // div)} {name}")
            n %= div
    if n:
        out.append(_below100(n))
    s = " ".join(out).title()
    return f"Rupees {s}" + (f" and {_below100(paise).title()} Paise" if paise else "") + " Only"


# ------------------------------------------------------------------ styles
def cols(*c):
    return list(c)

STYLES = {
    "L1": dict(font="Georgia", size=9.5, sym="₹", group="indian", datefmt="%d/%m/%Y", title="TAX INVOICE",
               band=colors.HexColor("#1f3a5f"), meta="right", grid=False, tax="auto", rh=17,
               lab=dict(no="Invoice No.", date="Invoice Date", due="Due Date", po="PO No.", sub="Sub Total",
                        tax_single="GST @{p}%", total="Total", adv="Less: Advance", due_amt="Balance Due",
                        billto="Bill To", bank="Bank Details"),
               cols=cols(("sno", "#", 40, 24, "l"), ("desc", "Description", 64, 226, "l"), ("hsn", "HSN/SAC", 290, 60, "l"),
                         ("qty", "Qty", 350, 50, "r"), ("rate", "Rate", 400, 70, "r"), ("amount", "Amount", 470, 85, "r"))),
    "L2": dict(font="Arial", size=9.5, sym="Rs.", group="indian", datefmt="%d-%b-%Y", title="INVOICE",
               band=None, meta="right", grid=False, tax="auto", rh=18,
               lab=dict(no="Bill Ref", date="Date", due="Payment due", po="Your Reference", sub="Net amount",
                        tax_single="GST {p}%", total="Total payable", adv="Advance received", due_amt="Balance payable",
                        billto="Invoiced to", bank="Remit to"),
               cols=cols(("desc", "Particulars", 40, 300, "l"), ("qty", "Qty", 340, 50, "r"),
                         ("rate", "Unit price", 390, 80, "r"), ("amount", "Amount", 470, 85, "r"))),
    "L3": dict(font="Verdana", size=8.5, sym="INR", group="western", datefmt="%d %B %Y", title="Tax Invoice",
               band=None, meta="strip", grid=False, tax="single", rh=17,
               lab=dict(no="Invoice #", date="Date", due="Due", po="PO", sub="Taxable value",
                        tax_single="GST @{p}%", total="Invoice total", adv="Advance received", due_amt="Net payable",
                        billto="Billed to", bank="Bank"),
               cols=cols(("sno", "No", 40, 26, "l"), ("desc", "Item", 66, 224, "l"), ("hsn", "SAC", 290, 56, "l"),
                         ("qty", "Qty", 346, 54, "r"), ("rate", "Rate", 400, 70, "r"), ("amount", "Amount", 470, 85, "r"))),
    "L4": dict(font="Tahoma", size=9, sym="Rs.", group="indian", datefmt="%d.%m.%Y", title="TAX INVOICE",
               band=colors.HexColor("#444444"), meta="box", grid=True, tax="auto", rh=19,
               lab=dict(no="Invoice #", date="Date", due="Due Date", po="PO / Work Order", sub="Total before tax",
                        tax_single="Tax {p}%", total="Grand Total", adv="Advance adjusted", due_amt="Net Amount Payable",
                        billto="Customer", bank="Our bank details"),
               cols=cols(("sno", "S.No", 40, 34, "c"), ("desc", "Description of services", 74, 216, "l"),
                         ("hsn", "SAC", 290, 56, "c"), ("qty", "Qty", 346, 44, "r"), ("rate", "Rate", 390, 80, "r"),
                         ("amount", "Amount", 470, 85, "r"))),
    "L5": dict(font="Georgia", size=10, sym="₹", group="indian", datefmt="%d %b %Y", title="Statement of Services",
               band=None, meta="right", grid=False, tax="single", rh=20,
               lab=dict(no="Invoice Number", date="Statement date", due="Terms", po="Purchase Order",
                        sub="Professional services this period", tax_single="Tax", total="Amount payable",
                        adv="Less: advance received", due_amt="Balance due", billto="Prepared for", bank="Payment details"),
               cols=cols(("desc", "Service", 40, 380, "l"), ("amount", "Value", 420, 135, "r"))),
    "L6": dict(font="Arial", size=9, sym="Rs.", group="indian", datefmt="%d-%b-%Y", title="TAX INVOICE",
               band=None, meta="strip", grid=True, tax="auto", rh=18, words=True,
               lab=dict(no="Inv. No :", date="Inv. Date :", due="Due on :", po="P.O. No :", sub="Sub-Total",
                        tax_single="GST {p}%", total="TOTAL", adv="Less: Advance", due_amt="NET DUE", billto="Buyer",
                        bank="Banker"),
               cols=cols(("sno", "Sl", 40, 26, "c"), ("desc", "Particulars", 66, 224, "l"), ("hsn", "HSN", 290, 56, "c"),
                         ("qty", "Qty", 346, 54, "r"), ("rate", "Rate", 400, 70, "r"), ("amount", "Amount (Rs.)", 470, 85, "r"))),
    "L7": dict(font="ArialNarrow", size=8.5, sym="INR", group="western", datefmt="%d/%m/%Y", title="INVOICE",
               band=None, meta="right", grid=True, tax="auto", rh=15, paginate=True, rows_first=9, rows_next=9,
               lab=dict(no="Invoice No", date="Invoice Date", due="Due Date", po="PO Reference", sub="Subtotal",
                        tax_single="GST {p}%", total="Invoice Total", adv="Advance", due_amt="Amount Due",
                        billto="Bill To", bank="Bank"),
               cols=cols(("sno", "Ln", 40, 26, "c"), ("desc", "Description", 66, 224, "l"), ("hsn", "SAC", 290, 50, "c"),
                         ("qty", "Hrs/Qty", 340, 50, "r"), ("rate", "Rate", 390, 75, "r"), ("amount", "Amount", 465, 90, "r"))),
    "L9": dict(font="Arial", size=9.5, sym="$", usd_sym="$", group="western", datefmt="%b %d, %Y", title="INVOICE",
               band=None, meta="right", grid=False, tax="single", rh=18,
               lab=dict(no="Invoice #", date="Invoice date", due="Due date", po="P.O. Number", sub="Subtotal", tax_single="Sales Tax",
                        total="Total", adv="Deposit received", due_amt="Balance due", billto="Bill to", bank="Wire instructions"),
               cols=cols(("desc", "Description", 40, 270, "l"), ("qty", "Qty", 310, 60, "r"), ("rate", "Unit price", 370, 90, "r"), ("amount", "Amount", 460, 95, "r"))),
    "L10": dict(font="Verdana", size=8.5, sym="Rs.", group="indian0", datefmt="%d.%m.%Y", title="TAX INVOICE",
                band=colors.HexColor("#2f5d50"), meta="box", grid=True, tax="auto", rh=19,
                lab=dict(no="Invoice No.", date="Dt.", due="Due Dt.", po="P.O. No.", sub="Taxable Value", tax_single="GST",
                         total="Grand Total", adv="Advance", due_amt="Net Payable", billto="Party", bank="Bank details"),
                cols=cols(("sno", "Sr", 40, 26, "c"), ("desc", "Particulars", 66, 224, "l"), ("hsn", "HSN", 290, 56, "c"),
                          ("qty", "Qty", 346, 44, "r"), ("rate", "Rate", 390, 80, "r"), ("amount", "Amount", 470, 85, "r"))),
    "L11": dict(font="Arial", size=9.5, sym="\u20ac", group="eu", datefmt="%d.%m.%Y", title="RECHNUNG / INVOICE",
                band=None, meta="right", grid=False, tax="single", rh=18,
                lab=dict(no="Invoice no.", date="Date", due="Payment due", po="Your order no.", sub="Net total", tax_single="VAT {p}%",
                         total="Total amount", adv="Anzahlung / Deposit", due_amt="Amount due", billto="Invoice address", bank="Bank"),
                cols=cols(("desc", "Description", 40, 290, "l"), ("qty", "Qty", 330, 50, "r"), ("rate", "Unit price", 380, 85, "r"), ("amount", "Amount", 465, 90, "r"))),
    "L8": dict(font="Times", size=10.5, sym="INR", group="indian", datefmt="%d %B %Y", title="",
               band=None, meta="subject", grid=False, tax="single", rh=18, listmode=True,
               lab=dict(no="Invoice", date="Date", due="Due", po="Ref", sub="Fees", tax_single="GST @ {p}%",
                        total="Total due", adv="Less advance", due_amt="Balance", billto="To", bank="Please remit to"),
               cols=cols(("desc", "", 60, 360, "l"), ("amount", "", 420, 135, "r"))),
}


# ------------------------------------------------------------------ calculation
def compute(s):
    rate = s.get("tax_rate", D("0.18"))
    lines = [dict(desc=a, hsn=h, qty=q, unit=u, amount=q2(q * u), _n=i) for i, (a, h, q, u) in enumerate(s["lines"], 1)]
    sub = sum((l["amount"] for l in lines), D(0))
    disc = s.get("discount", D(0))
    if s.get("discount_pct"):
        disc = q2(sub * s["discount_pct"])
    charges = [(lab, q2(amt)) for lab, amt in s.get("charges", [])]
    chg = sum((a for _, a in charges), D(0))
    adjustments, tds = [], D(0)
    if s.get("tax_inclusive"):
        gross = sub
        taxable = q2(gross / (1 + rate))
        tax = gross - taxable
        sub_printed = None
    else:
        taxable = sub - disc + chg
        tax = q2(taxable * rate)
        gross0 = taxable + tax
        ro = q2(gross0.quantize(D("1"), ROUND_HALF_UP) - gross0) if s.get("auto_round") else D(0)
        gross = gross0 + ro
        sub_printed = sub
        if disc:
            adjustments.append(("Less: Discount" + (f" ({s['discount_pct'] * 100:.0f}%)" if s.get("discount_pct") else ""), -disc, "discount"))
        for lab, amt in charges:
            adjustments.append((lab, amt, "charge"))
        if ro:
            adjustments.append(("Round off", ro, "roundoff"))
        if s.get("tds_pct"):
            tds = q2(taxable * s["tds_pct"])
            adjustments.append((f"Less: TDS @{s['tds_pct'] * 100:.0f}%", -tds, "deduction"))
    printed_total = s.get("total_override", gross)
    adv = s.get("advance", D(0))
    return dict(lines=lines, subtotal=sub_printed, discount=disc, taxable=taxable, tax=tax, gross=printed_total,
                computed_gross=gross, advance=adv, due=printed_total - adv - tds, rate=rate, adjustments=adjustments, tds=tds)


def vendor_view(s):
    if s["vendor"] == "UNKNOWN":
        v = dict(UNKNOWN_VENDOR)
    else:
        v = dict(VENDORS[s["vendor"]])
    if s.get("name_override"):
        v["name"] = s["name_override"]
    if s.get("no_gstin"):
        v["gstin"] = ""
    v["bank"] = s.get("bank_override") or v["bank"]
    return v


# ------------------------------------------------------------------ drawing primitives
class R:
    def __init__(self, c, invisible=False):
        self.c, self.inv = c, invisible

    def t(self, x, y, s, font, size, align="l", color=colors.black):
        if s is None or s == "":
            return
        w = pdfmetrics.stringWidth(s, font, size)
        x = x - w if align == "r" else x - w / 2 if align == "c" else x
        if self.inv:
            o = self.c.beginText(x, y)
            o.setFont(font, size)
            o.setTextRenderMode(3)
            o.textOut(s)
            self.c.drawText(o)
        else:
            self.c.setFillColor(color)
            self.c.setFont(font, size)
            self.c.drawString(x, y, s)

    def line(self, x1, y1, x2, y2, w=0.5, color=colors.HexColor("#888888")):
        if self.inv:
            return
        self.c.setStrokeColor(color)
        self.c.setLineWidth(w)
        self.c.line(x1, y1, x2, y2)

    def rect(self, x, y, w, h, fill=None, stroke=True, color=colors.HexColor("#888888")):
        if self.inv:
            return
        self.c.setStrokeColor(color)
        self.c.setLineWidth(0.6)
        if fill is not None:
            self.c.setFillColor(fill)
        self.c.rect(x, y, w, h, stroke=1 if stroke else 0, fill=1 if fill is not None else 0)


def wrap(text, font, size, width):
    words, lines, cur = text.split(), [], ""
    for w_ in words:
        trial = (cur + " " + w_).strip()
        if pdfmetrics.stringWidth(trial, font, size) <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w_
    lines.append(cur)
    return lines


# ------------------------------------------------------------------ document drawing
def draw_document(c, s, invisible=False):
    r = R(c, invisible)
    st = STYLES[s["layout"]]
    v = vendor_view(s)
    buyer = s.get("buyer_override") or BUYER
    calc = compute(s)
    f, fb, sz = st["font"], st["font"] + "-B", st["size"]
    cur = s["currency"]
    is_note = s["doc_type"] == "Delivery Note"
    rows = calc["lines"]

    if st.get("paginate"):
        chunks, i = [rows[: st["rows_first"]]], st["rows_first"]
        while i < len(rows):
            chunks.append(rows[i: i + st["rows_next"]])
            i += st["rows_next"]
    else:
        chunks = [rows]

    title = {"Invoice": st["title"], "Credit Note": "CREDIT NOTE", "Delivery Note": "DELIVERY CHALLAN"}[s["doc_type"]]
    carry = D(0)
    for pi, chunk in enumerate(chunks):
        first, last = pi == 0, pi == len(chunks) - 1
        y = _header(r, s, st, v, buyer, title, first, pi + 1, len(chunks), f, fb, sz)
        y, carry = _table(r, s, st, chunk, y, carry, first, last, f, fb, sz, cur, is_note, len(chunks) > 1)
        if last:
            if not is_note:
                y = _totals(r, s, st, calc, v, y, f, fb, sz, cur)
            _footer(r, s, st, v, calc, y, f, fb, sz, cur, is_note)
        if st.get("paginate"):
            r.t(W / 2, 28, f"Page {pi + 1} of {len(chunks)}", f, 8, "c")
        c.showPage()


def _header(r, s, st, v, buyer, title, first, page, pages, f, fb, sz):
    c = r.c
    name = v["name"]
    if not first:  # continuation page of a multi-page invoice
        r.t(40, H - 50, name, fb, 12)
        r.t(W - 40, H - 50, f"{title}  {s['number'] or ''}  (continued)", f, 9, "r")
        r.line(40, H - 58, W - 40, H - 58)
        return H - 80
    if st["band"] is not None:
        r.rect(0, H - 72, W, 72, fill=st["band"], stroke=False)
        r.t(40, H - 44, name, fb, 15, color=colors.white)
        r.t(W - 40, H - 44, title, fb, 13, "r", colors.white)
    elif st.get("meta") == "subject":
        r.t(60, H - 60, name.upper(), fb, 14)
        r.line(60, H - 68, W - 60, H - 68, 1, colors.black)
    else:
        r.t(40, H - 50, name, fb, 15)
        r.t(W - 40, H - 50, title, fb, 16, "r", colors.HexColor("#333333"))
        r.line(40, H - 62, W - 40, H - 62, 1)
    lab = st["lab"]
    ds = s["date"].strftime(st["datefmt"])
    due = (s["date"].replace(day=min(s["date"].day, 28))).strftime(st["datefmt"])
    # vendor block
    vy = H - 92
    lx = 60 if st.get("meta") == "subject" else 40
    for ln in [v["address"]] + ([f"GSTIN: {v['gstin']}"] if v.get("gstin") else []):
        r.t(lx, vy, ln, f, sz - 1)
        vy -= 12
    meta = [(lab["no"], s["number"] or ""), (lab["date"], ds), (lab["due"], _due(s, st)),
            (lab["po"], s["po"] or "")]
    if s["doc_type"] != "Invoice":
        meta[0] = (title.title() + " No", s["number"] or "")
    bottom = vy
    if st["meta"] == "right":
        my = H - 90
        for lbl, val in meta:
            if lbl == lab["po"] and not val:
                continue
            r.t(W - 250, my, lbl, f, sz - 0.5, color=colors.HexColor("#555555"))
            r.t(W - 40, my, val, fb, sz, "r")
            my -= 14
        bottom = min(bottom, my)
        by = min(vy, H - 150) - 14
    elif st["meta"] == "box":
        bx, bw, bh, byy = 40, W - 80, 44, vy - 62
        r.rect(bx, byy, bw, bh)
        r.line(bx + bw / 2, byy, bx + bw / 2, byy + bh)
        r.line(bx, byy + bh / 2, bx + bw, byy + bh / 2)
        slots = [(bx, byy + bh / 2), (bx + bw / 2, byy + bh / 2), (bx, byy), (bx + bw / 2, byy)]
        for (lbl, val), (sx, sy) in zip(meta, slots):
            r.t(sx + 6, sy + 7, lbl + ":", f, sz - 1, color=colors.HexColor("#555555"))
            r.t(sx + 100, sy + 7, val, fb, sz)
        by = byy - 20
    elif st["meta"] == "strip":
        parts = [f"{lbl} {val}" for lbl, val in meta if val or lbl == lab["no"]]
        r.t(40, vy - 6, "     ".join(parts), fb, sz - 0.5)
        by = vy - 34
    else:  # subject (letter style)
        r.t(W - 60, H - 90, ds, f, sz, "r")
        by = vy - 18
        r.t(60, by, f"{lab['billto']},", f, sz)
        by -= 13
        for ln in [buyer["name"], buyer["address"], f"GSTIN: {buyer['gstin']}"]:
            r.t(60, by, ln, f, sz)
            by -= 13
        by -= 6
        kind = "Credit Note" if s["doc_type"] == "Credit Note" else "Invoice"
        subj = f"Subject: {kind} {s['number'] or '(number to follow)'} dated {ds}" + (f" against Ref: {s['po']}" if s["po"] else "")
        r.t(60, by, subj, fb, sz)
        return by - 26
    # bill to
    r.t(lx, by, lab["billto"], fb, sz, color=colors.HexColor("#333333"))
    by -= 13
    for ln in [buyer["name"], buyer["address"], f"GSTIN: {buyer['gstin']}"]:
        r.t(lx, by, ln, f, sz)
        by -= 12
    return min(by, bottom) - 18


def _due(s, st):
    from datetime import timedelta
    return (s["date"] + timedelta(days=30)).strftime(st["datefmt"])


def _table(r, s, st, chunk, y, carry, first, last, f, fb, sz, cur, is_note, multi):
    cl = [c for c in st["cols"] if not (is_note and c[0] in ("rate", "amount", "hsn"))]
    if st.get("listmode"):
        n0 = len(chunk) if first else 0
        for i, l in enumerate(chunk, 1):
            r.t(60, y, f"{i}.  {l['desc']}", f, sz)
            if not is_note:
                r.t(W - 60, y, money(l["amount"], st, cur), f, sz, "r")
            else:
                r.t(W - 60, y, f"{l['qty']} pcs", f, sz, "r")
            y -= st["rh"]
        return y - 6, carry
    rh = st["rh"]
    x0, x1 = cl[0][2], cl[-1][2] + cl[-1][3]
    # header row
    if st["grid"]:
        r.rect(x0, y - rh + 5, x1 - x0, rh, fill=colors.HexColor("#e9e9e9"))
    for key, label, cx, cw, al in cl:
        tx = cx + 4 if al == "l" else cx + cw - 4 if al == "r" else cx + cw / 2
        r.t(tx, y - 7, label if not (is_note and key == "qty") else "Qty", fb, sz - 0.5, al)
    if not st["grid"]:
        r.line(x0, y - rh + 5, x1, y - rh + 5, 0.8, colors.black)
    y -= rh
    def emit_row(texts, bold=False):
        nonlocal y
        desc_col = next(c for c in cl if c[0] == "desc")
        wrapped = wrap(texts.get("desc", ""), fb if bold else f, sz, desc_col[3] - 8)
        h = rh * max(1, len(wrapped)) - (2 if len(wrapped) > 1 else 0)
        if st["grid"]:
            r.rect(x0, y - h + 5, x1 - x0, h, stroke=True, color=colors.HexColor("#aaaaaa"))
            for key, label, cx, cw, al in cl[1:]:
                r.line(cx, y - h + 5, cx, y + 5, 0.4, colors.HexColor("#aaaaaa"))
        for key, label, cx, cw, al in cl:
            if key == "desc":
                for k, ln in enumerate(wrapped):
                    r.t(cx + 4, y - 7 - k * (sz + 2), ln, fb if bold else f, sz)
                continue
            val = texts.get(key, "")
            tx = cx + 4 if al == "l" else cx + cw - 4 if al == "r" else cx + cw / 2
            r.t(tx, y - 7, val, fb if bold else f, sz, al)
        y -= h
    if multi and not first:
        emit_row(dict(desc="Brought forward", amount=_num(carry, st, cur)), bold=True)
    for l in chunk:
        qty = f"{l['qty']:.0f}" if l["qty"] == l["qty"].to_integral() else f"{l['qty']:.2f}"
        row = dict(sno=str(l["_n"]), desc=l["desc"], hsn=l["hsn"], qty=qty,
                   rate=_num(l["unit"], st, cur), amount=_num(l["amount"], st, cur))
        if is_note:
            row.update(rate="", amount="")
        emit_row(row)
        carry += l["amount"]
    if multi and not last:
        emit_row(dict(desc="Carried forward", amount=_num(carry, st, cur)), bold=True)
    return y - 12, carry


def _num(d, st, cur):
    g = st["group"]
    return eu(d) if g == "eu" else indian0(d) if g == "indian0" else indian(d) if (g == "indian" and cur == "INR") else western(d)


def tax_split(s, calc, v, st):
    """The tax lines an invoice prints: [(label, amount, type)]. Layouts with tax='auto' split CGST+SGST inside a state and charge IGST across
    states (judged against the invoice's own buyer); the others print one 'GST @18%' line (type OTHER). `tax_force` makes a scenario get it wrong."""
    if s.get("tax_inclusive") or calc["rate"] <= 0:
        return []
    buyer = s.get("buyer_override") or BUYER
    p = f"{calc['rate'] * 100:.0f}"
    if st["tax"] != "auto":
        return [(st["lab"]["tax_single"].format(p=p), calc["tax"], "OTHER")]
    force = s.get("tax_force")
    same = bool(v.get("gstin")) and v["gstin"][:2] == buyer["gstin"][:2]
    if force == "UNEQUAL":
        c = q2(calc["taxable"] * D("0.10"))
        return [("CGST @10%", c, "CGST"), ("SGST @8%", calc["tax"] - c, "SGST")]
    if force == "IGST" or (same is False and force != "CGST_SGST"):
        return [(f"IGST @{p}%", calc["tax"], "IGST")]
    half = q2(calc["tax"] / 2)
    return [(f"CGST @{calc['rate'] * 50:.0f}%", half, "CGST"), (f"SGST @{calc['rate'] * 50:.0f}%", calc["tax"] - half, "SGST")]


def _totals(r, s, st, calc, v, y, f, fb, sz, cur):
    lab = st["lab"]
    xl, xr = W - 270, W - 44
    rows = []
    inclusive = s.get("tax_inclusive")
    if not inclusive:
        if not s.get("hide_subtotal"):
            rows.append((lab["sub"], calc["subtotal"], False))
        for label, amt, kind in calc["adjustments"]:
            if kind in ("discount", "charge"):
                rows.append((label, amt, False))
        if calc["rate"] > 0:
            for label, amt, _t in tax_split(s, calc, v, st):
                rows.append((label, amt, False))
        for label, amt, kind in calc["adjustments"]:
            if kind == "roundoff":
                rows.append((label, amt, False))
    total_label = lab["total"] if not inclusive else f"{lab['total']} (inclusive of GST {calc['rate'] * 100:.0f}%)"
    rows.append((total_label, calc["gross"], True))
    if calc["advance"]:
        rows.append((lab["adv"], -calc["advance"], False))
    for label, amt, kind in calc["adjustments"]:
        if kind == "deduction":
            rows.append((label, amt, False))
    if calc["advance"] or calc["tds"]:
        rows.append((lab["due_amt"], calc["due"], True))
    r.line(xl, y + 10, xr, y + 10)
    for label, val, bold in rows:
        fnt = fb if bold else f
        r.t(xl, y - 4, label, fnt, sz)
        txt = money(val, st, s["currency"]) if val >= 0 else "- " + money(-val, st, s["currency"])
        r.t(xr, y - 4, txt, fnt, sz, "r")
        y -= 16
    return y - 10


def _footer(r, s, st, v, calc, y, f, fb, sz, cur, is_note):
    lab = st["lab"]
    y = min(y, 330) if False else y
    if st.get("words") and not is_note:
        r.t(40, y, "Amount in words: " + words_inr(calc["due"] if calc["advance"] else calc["gross"]), f, sz - 0.5)
        y -= 20
    if is_note:
        r.t(40, y, "Goods received in good condition:", f, sz)
        r.line(40, y - 40, 200, y - 40)
        r.t(40, y - 52, "Receiver signature / stamp", f, sz - 1)
        return
    notes = list(s.get("notes", []))
    if s["doc_type"] == "Credit Note":
        notes.append("This credit note reduces the amount payable to the supplier. Original invoice details are on file.")
    for n in notes:
        for ln in wrap(n, fb, sz, W - 80):
            r.t(40, y, ln, fb, sz)
            y -= 13
        y -= 4
    b = v["bank"]
    r.t(40, y, lab["bank"], fb, sz)
    y -= 13
    for ln in (f"Bank: {b['bank_name']}", f"A/c No.: {b['account_no']}", f"IFSC: {b['ifsc']}"):
        r.t(40, y, ln, f, sz - 0.5)
        y -= 12
    y -= 8
    r.t(40, y, "Payment terms: 30 days from invoice date. Subject to jurisdiction of the vendor's city courts.", f, sz - 1.5,
        color=colors.HexColor("#555555"))
    r.t(40, y - 11, "This is a computer generated document and does not require a signature.", f, sz - 1.5,
        color=colors.HexColor("#555555"))


# ------------------------------------------------------------------ number the rows
def _prepare(s):
    s = dict(s)
    s["lines"] = list(s["lines"])
    return s


def render_digital(s, path, encrypt=None):
    s = _prepare(s)
    c = canvas.Canvas(path, pagesize=A4, encrypt=encrypt)
    c.setTitle(f"{s['doc_type']} {s['number'] or ''}".strip())
    c.setAuthor(vendor_view(s)["name"])
    draw_document(c, s)
    c.save()


# ------------------------------------------------------------------ variants
def _rasterize(pdf, dpi):
    d = tempfile.mkdtemp()
    subprocess.run(["pdftoppm", "-r", str(dpi), "-png", pdf, os.path.join(d, "p")], check=True)
    files = sorted(f for f in os.listdir(d) if f.endswith(".png"))
    return [Image.open(os.path.join(d, f)).convert("RGB") for f in files]


def _jpeg(im, q):
    b = io.BytesIO()
    im.save(b, "JPEG", quality=q)
    b.seek(0)
    return Image.open(b).convert("RGB")


def _noise(im, sigma, rng):
    n = Image.effect_noise(im.size, sigma).convert("RGB")
    return ImageChops.add(im, n, 1.0, -128)


def _scan(im, rng, degraded):
    g = ImageOps.grayscale(im)
    if degraded:
        g = g.resize((int(g.width * 0.82), int(g.height * 0.82)), Image.BILINEAR)
    angle = rng.uniform(-2.8, 2.8) if degraded else rng.uniform(-1.1, 1.1)
    g = g.rotate(angle, expand=True, fillcolor=255, resample=Image.BICUBIC)
    im = ImageOps.colorize(g, black="#1c1c1c", white="#f3efe6")
    if degraded:
        im = ImageEnhance.Contrast(im).enhance(0.88)
        im = ImageEnhance.Brightness(im).enhance(0.94)
    im = im.filter(ImageFilter.GaussianBlur(0.65 if degraded else 0.4))
    im = _noise(im, 11 if degraded else 6, rng)
    if degraded:
        ov = Image.new("RGBA", im.size, (0, 0, 0, 0))
        dr = ImageDraw.Draw(ov)
        w, h = im.size
        dr.ellipse((-int(w * 0.05), int(h * 0.30), int(w * 0.03), int(h * 0.42)), fill=(120, 90, 40, 70))  # stain in left margin
        dr.line((0, int(h * 0.52), w, int(h * 0.52) + 3), fill=(60, 60, 60, 26), width=2)               # fold line
        ov = ov.filter(ImageFilter.GaussianBlur(2))
        im = Image.alpha_composite(im.convert("RGBA"), ov).convert("RGB")
    return _jpeg(im, 52 if degraded else 75)


def _photo(im, rng):
    w, h = im.size
    out = (w + 160, h + 160)
    quad = (-90, -40, -60, h + 70, w + 40, h + 20, w + 90, -70)  # NW, SW, SE, NE of source mapped to output rectangle
    im = im.transform(out, Image.QUAD, quad, resample=Image.BICUBIC, fillcolor=(96, 84, 70))
    im = im.rotate(rng.uniform(-2.5, 2.5), expand=False, resample=Image.BICUBIC, fillcolor=(96, 84, 70))
    vig = ImageOps.invert(Image.radial_gradient("L")).resize(out)
    vig = vig.point(lambda p: 150 + p * 105 // 255)
    im = ImageChops.multiply(im, Image.merge("RGB", [vig] * 3))
    im = ImageEnhance.Brightness(im).enhance(0.93).filter(ImageFilter.GaussianBlur(0.8))
    im = _noise(im, 10, rng)
    return _jpeg(im, 60)


def render_variant(s, variant, path, seed):
    rng = random.Random(seed)
    tmp = tempfile.mktemp(suffix=".pdf")
    if variant == "digital":
        render_digital(s, path)
        return
    render_digital(s, tmp)
    if variant == "hybrid_stale":
        s2 = dict(s, lines=s["stale_lines"])
        pages = _rasterize(tmp, 150)
        c = canvas.Canvas(path, pagesize=A4)
        pngp = tmp + ".png"
        pages[0].save(pngp)
        c.drawImage(pngp, 0, 0, W, H)
        draw_document(c, s2, invisible=True)   # wrong numbers hidden in the text layer
        c.save()
        return
    dpi = {"scan": 150, "degraded": 130, "photo": 130}[variant]
    pages = _rasterize(tmp, dpi)
    if variant == "photo":
        outp = [_photo(p, rng) for p in pages]
    else:
        outp = [_scan(p, rng, variant == "degraded") for p in pages]
    outp[0].save(path, "PDF", resolution=dpi if variant != "degraded" else 107, save_all=True, append_images=outp[1:])
