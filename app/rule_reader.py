"""Rule-based invoice reader: label dictionary + layout-agnostic line parsing. Works on native text or OCR lines.

It stands in for (and is the baseline benchmark against) an LLM reader: same output schema, evidence for every critical
field (page + the source line). Fields it cannot read come back as None - it never invents a value.
"""
import re
from datetime import datetime
from decimal import Decimal as D

# An amount: grouped (1,00,000.00 / 45,000.00 / 45.000.00 from a blurry scan) or plain; always ends in two decimals.
AMT = r"(?<![\d.,/-])(?:\d{1,3}(?:[.,]\d{2,3})+|\d+)[.,]\d{2}(?![\d/]|[.,]\d)"
MONEY = re.compile(r"(-\s*)?[^\d\s,.\-]?\s?(" + AMT + ")")
GSTIN = re.compile(r"\b\d{2}[A-Z0-9]{5}[A-Z0-9]{4}[A-Z0-9][A-Z0-9][Z2][A-Z0-9]\b")

LABELS = [  # (field, regex)  order = priority (longest / most specific first)
    ("po", r"PO\s*/\s*Work\s*Order|Purchase\s*Order(?:\s*(?:No\.?|Number|#))?|PO\s*Reference|Your\s*(?:Reference|order\s*(?:no\.?|number))|Customer\s*PO|Order\s*(?:No\.?|Number|Ref)|P\.?O\.?\s*(?:No\.?|Number|#)|PO(?![-\w])"),
    ("due", r"Due\s*Date|Due\s*Dt\.?|Payment\s*due|Due\s*on|Due(?![a-z])|Payment\s*terms|Terms"),
    ("number", r"Invoice\s*Number|Invoice\s*No\.?|Invoice\s*#|Inv\.?\s*No\.?|Bill\s*Ref|Credit\s*Note\s*No\.?|Delivery\s*Challan\s*No\.?|Challan\s*No\.?"),
    ("date", r"Invoice\s*Date|Inv\.?\s*Date|Statement\s*date|Bill\s*Date|Dt\.?|Date(?![a-z])"),
]
LABEL_RES = [(f, re.compile(r"^\s*(?:" + p + r")\s*[:.#]?\s*", re.I)) for f, p in LABELS]
LABEL_ANY = re.compile(r"(?<![\w/-])(?:" + "|".join(p for _, p in LABELS) + r")(?=[:.#]*(?:\s|$))", re.I)

TOTAL_PATTERNS = [
    ("prepaid", re.compile(r"advance|prepaid|deposit", re.I)),
    ("deduction", re.compile(r"\btds\b|withholding|tax deducted", re.I)),
    ("discount", re.compile(r"discount|rebate|\bless\b(?!.*advance)", re.I)),
    ("roundoff", re.compile(r"round[\s-]*(?:ed)?[\s-]*off|rounding|roundoff", re.I)),
    ("charge", re.compile(r"freight|shipping|packing|packaging|handling|courier|insurance|loading|forwarding|service charge|other charges|surcharge|convenience fee|delivery charge|transport|postage|installation", re.I)),
    ("subtotal", re.compile(r"sub[\s-]?total|net amount(?! payable)|net total|taxable (?:value|amount)|total before tax|professional services this period|^fees\b", re.I)),
    ("total", re.compile(r"inclusive", re.I)),
    ("tax", re.compile(r"cgst|sgst|igst|^gst\b|\bgst\s*[@\d]|^tax\b|^tax\s*\d|\bvat\b|sales tax|\bcess\b", re.I)),
    ("total", re.compile(r"total|payable|due|balance|grand", re.I)),
]
def _tax_kind(label):
    """CGST, SGST (UTGST counts as SGST), IGST, or OTHER for a plain 'GST @18%', 'Tax', VAT or cess line."""
    t = label.lower()
    return "CGST" if re.search(r"\bcgst\b", t) else "SGST" if re.search(r"\b(?:s|ut)gst\b", t) else "IGST" if re.search(r"\bigst\b", t) else "OTHER"


DATE_FORMATS = ["%d/%m/%Y", "%d-%b-%Y", "%d.%m.%Y", "%d %B %Y", "%d %b %Y", "%d/%m/%y", "%d-%m-%Y", "%B %d, %Y", "%b %d, %Y", "%Y-%m-%d",
                "%Y/%m/%d", "%d-%b-%y", "%d %b %y", "%d.%m.%y", "%d-%m-%y", "%d %b, %Y", "%d %B, %Y"]
BUYER_LABEL = re.compile(r"^(Bill(?:ed)?\s*To|Buyer(?:\s*\(Bill to\))?|Customer(?:\s*Name)?|Invoiced to|Prepared for|Party|Sold to|M/s\.?|Invoice address|Billing address|To,?)\s*:?\s*$", re.I)
TABLE_HEADER = re.compile(r"(?=.*\b(?:description|particulars|item|service|details|goods)\b)(?=.*\b(?:qty|quantity|rate|price|amount|value|hsn|sac|unit)\b)", re.I)
NUMBER_RE = re.compile(r"^[A-Z0-9][A-Z0-9/\-]*\d[A-Z0-9/\-]*$")


class _M:
    """Stands in for a regex match so whole-number amounts ('60000', '45,000/-') flow through the same row logic."""
    def __init__(self, start, tok):
        self._s, self._t = start, tok

    def start(self):
        return self._s

    def group(self, i):
        return "" if i == 1 else self._t


def _int_amounts(line):
    """Trailing whole-number amounts with no decimals, e.g. 'Sub Total   60000' or 'Amount payable  ₹45,000/-'."""
    toks = [(m.start(), m.group(0)) for m in re.finditer(r"\S+", line)]
    out, i = [], len(toks) - 1
    while i >= 0 and len(out) < 3:
        st, t = toks[i]
        c = re.sub(r"^(?:₹|\$|€|£|Rs\.?|INR)|/-$", "", t)
        if re.fullmatch(r"\d[\d,]*", c) and 1 <= len(c.replace(",", "")) <= 9:
            out.append(_M(st, c.replace(",", "") + ".00"))
            i -= 1
        else:
            break
    out.reverse()
    return out


def clean_amount(tok):
    """'45.000.00' / '1,00,300.00' / '45,000.00' -> '45000.00' (last separator is the decimal point)."""
    d = re.sub(r"[.,]", "", tok)
    return f"{d[:-2]}.{d[-2:]}"


MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]


def _fix_month(s):
    """OCR can garble a month name ('Dee' for 'Dec'); accept it only when exactly one month is a close match."""
    import difflib
    def sub(m):
        w = m.group(0)
        if len(w) < 3 or w.lower() in MONTHS or w.lower()[:3] in {x[:3] for x in MONTHS}:
            return w
        c = difflib.get_close_matches(w.lower(), MONTHS + [x[:3] for x in MONTHS], n=2, cutoff=0.6)
        return c[0].title() if len(c) == 1 or (c and c[0][:3] == c[-1][:3]) else w
    return re.sub(r"[A-Za-z]+", sub, s)


def parse_date(s):
    s = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", (s or ""))                       # 27th November
    s = _fix_month(re.sub(r"\s+", " ", s.strip().strip(".,")))
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(s, f).date().isoformat()
        except ValueError:
            pass
    return None


def segs(line):
    return [x.strip() for x in re.split(r"\s{3,}", line.strip()) if x.strip()]


def is_label(seg):
    return any(rx.match(seg) for _, rx in LABEL_RES)


def money_tokens(line):
    return [(bool(m.group(1)), clean_amount(m.group(2))) for m in MONEY.finditer(line)]


def to_dec(tok):
    return D(tok.replace(",", ""))


def repair_gstin(g):
    """Position-aware OCR repair: digits where letters belong and vice versa."""
    if not g or len(g) != 15:
        return g
    to_l = {"0": "O", "1": "I", "5": "S", "8": "B", "2": "Z"}
    to_d = {"O": "0", "I": "1", "S": "5", "B": "8", "Z": "2", "L": "1"}
    out = []
    for i, ch in enumerate(g):
        if i in (0, 1, 7, 8, 9, 10):
            out.append(to_d.get(ch, ch))
        elif i in (2, 3, 4, 5, 6, 11):
            out.append(to_l.get(ch, ch))
        elif i == 13:
            out.append("Z")
        else:
            out.append(ch)
    return "".join(out)


CANON = [("number", "invoice number"), ("number", "invoice no"), ("number", "invoice #"), ("number", "bill ref"),
         ("date", "invoice date"), ("date", "statement date"), ("po", "purchase order"), ("po", "po reference"),
         ("po", "your reference"), ("due", "payment terms"), ("due", "due date")]


def _fuzzy_label(seg):
    """OCR garbles label words ('Invoics Number'). Match the start of a segment to the canonical label vocabulary."""
    import difflib
    best = None
    for field, canon in CANON:
        n = len(canon)
        for ln in (n - 1, n, n + 1):
            r = difflib.SequenceMatcher(None, seg[:ln].lower(), canon).ratio()
            if r >= 0.86 and (best is None or r > best[0]):
                best = (r, field, seg[ln:].strip(" :#."))
    return best


def _label_values(lines):
    """Yield (field, value, line) for header labels. Handles 'Label  Value' columns, 'Label Value Label Value' on one
    line, and a value that landed on the next line."""
    for li, line in enumerate(lines):
        for s in segs(line):
            marks = [m for m in LABEL_ANY.finditer(s)]
            if not marks:
                fz = _fuzzy_label(s)
                if fz:
                    _, field, value = fz
                    if not value:
                        value = next((c for c in (_next_seg(lines, li, s), _prev_seg(lines, li)) if c and _plausible(field, c)), value)
                    yield field, value, line
                continue
            for k, m in enumerate(marks):
                end = marks[k + 1].start() if k + 1 < len(marks) else len(s)
                value = s[m.end():end].strip(" :#")
                field = next(f for f, rx in LABEL_RES if rx.match(s[m.start():]))
                if not value:
                    value = next((c for c in (_next_seg(lines, li, s), _prev_seg(lines, li)) if c and _plausible(field, c)), value)
                yield field, value, line


def _prev_seg(lines, li):
    """OCR sometimes places a value on the row ABOVE its label; offer that row's last segment as a candidate."""
    if li == 0:
        return None
    p = segs(lines[li - 1])
    return p[-1] if p and not is_label(p[-1]) else None


def _next_seg(lines, li, seg):
    ss = segs(lines[li])
    idx = ss.index(seg) if seg in ss else -1
    if 0 <= idx < len(ss) - 1 and not is_label(ss[idx + 1]):
        return ss[idx + 1]
    if idx == len(ss) - 1 and li + 1 < len(lines):
        n = segs(lines[li + 1])
        if n and not is_label(n[0]):
            return n[0]
    return None


def _plausible(field, v):
    if field == "date":
        return parse_date(v) is not None
    if field == "number":
        return bool(NUMBER_RE.match(v))
    if field == "po":
        return bool(re.match(r"^PO-\d+$", v) or NUMBER_RE.match(v))
    return False


def _currency(text, indian_cues):
    """Explicit ISO code wins. Symbols: Euro AFTER the number (2.100,00 €) is euro; Euro BEFORE a number on an Indian document is
    almost always a rupee sign the OCR misread, so it is not trusted."""
    if re.search(r"\bUSD\b", text):
        return "USD"
    if re.search(r"\bEUR\b", text):
        return "EUR"
    if re.search(r"\bGBP\b", text):
        return "GBP"
    if re.search(r"\bINR\b|Rs\.|₹", text):
        return "INR"
    if re.search(r"\d\s?€", text):
        return "EUR"
    if re.search(r"\d[\d.]*,\d{2}\b", text) and not re.search(r"\d,\d{2},\d{3}", text) and not indian_cues:
        return "EUR"
    if re.search(r"\$\s?\d", text) and not indian_cues:          # OCR often turns the rupee sign into '$'
        return "USD"
    if re.search(r"£\s?\d", text) and not indian_cues:
        return "GBP"
    if re.search(r"€\s?\d", text) and not indian_cues:
        return "EUR"
    return "INR" if (indian_cues or money_tokens(text)) else None


_CANON_KIND = {"subtotal": ["sub total", "subtotal", "taxable value", "net total", "net amount", "total before tax"],
               "total": ["total", "grand total", "invoice total", "total payable", "amount payable", "net payable", "total amount", "total due", "balance due", "amount due"],
               "tax": ["igst", "cgst", "sgst", "gst", "vat", "sales tax", "tax"], "prepaid": ["advance", "less advance", "deposit", "advance received"]}


def _fuzzy_kind(label):
    """OCR drops letters ('Sub-Tota'). Match a short label to the canonical vocabulary when no pattern fits."""
    import difflib
    lab = re.sub(r"[^a-z ]", " ", label.lower()).strip()
    lab = re.sub(r"\s+", " ", re.sub(r"\b(?:rs|inr|usd)\b|@.*$", "", lab)).strip()
    if len(lab) < 3 or len(lab) > 24:
        return None
    best = max(((difflib.SequenceMatcher(None, lab, c).ratio(), k) for k, cs in _CANON_KIND.items() for c in cs), default=(0, None))
    return best[1] if best[0] >= 0.82 else None


def parse_discount_terms(text):
    """'2/10 net 30' or '2% discount if paid within 10 days' -> dict(pct, days, net_days) or None. Informational: never changes a decision."""
    m = re.search(r"(\d+(?:\.\d+)?)\s*/\s*(\d{1,3})\s*,?\s*net\s*(\d{1,3})", text, re.I)
    if m:
        return dict(pct=m.group(1), days=int(m.group(2)), net_days=int(m.group(3)))
    m = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:cash\s+)?discount\s+(?:if|when|for)\s+paid\s+within\s+(\d{1,3})\s*days", text, re.I)
    return dict(pct=m.group(1), days=int(m.group(2)), net_days=None) if m else None


def _first_gstin(text):
    t = re.sub(r"GSTIN:?", " ", text)
    m = GSTIN.search(t) or re.search(r"\b\d{2}[A-Z0-9]{13}\b", t)
    if not m:
        return None
    g = m.group(0)
    r = repair_gstin(g)
    return r, r != g


VALUE_ONLY = re.compile(r"^\s*[^\w\d]{0,2}\s*(?:INR|Rs\.?|USD)?\s*-?\s*[^\w\d\s]?\s?" + AMT + r"\s*$")


def merge_orphans_next(lines):
    """Opposite pairing: on some blurry scans the OCR emits an amount BEFORE its label. Attach a value-only row to the
    label-only row that follows it. Tried only when the first pairing does not reconcile arithmetically."""
    out, pending = [], None
    for ln in lines:
        if VALUE_ONLY.match(ln):
            if pending is not None:
                out.append(pending)
            pending = ln
            continue
        if pending is not None:
            if not MONEY.search(ln) and re.search(r"[A-Za-z]", ln):
                out.append(ln.rstrip() + "   " + pending.strip())
                pending = None
                continue
            out.append(pending)
            pending = None
        out.append(ln)
    if pending is not None:
        out.append(pending)
    return out


def merge_orphans(lines):
    """OCR can put a label and its amount on neighbouring rows. Re-join a value-only row with the row above it when that
    row is a label with no amount, or a numbered table row that is missing its last column."""
    out = []
    for ln in lines:
        if out and VALUE_ONLY.match(ln):
            prev = out[-1]
            has_money = bool(MONEY.search(prev))
            if (not has_money and re.search(r"[A-Za-z]", prev)) or (has_money and re.match(r"^\s*\d+\s", prev) and not re.search(r"total|payable|due|balance", prev, re.I)):
                out[-1] = prev.rstrip() + "   " + ln.strip()
                continue
        out.append(ln)
    return out


def adj_sum(ex, kinds=None):
    """Signed sum of printed adjustment rows (discount negative, freight positive, round-off either way)."""
    return sum((D(a["amount"]) for a in ex.get("adjustments") or [] if a.get("amount") and (kinds is None or a.get("kind") in kinds)), D(0))


def reconciles(ex, tol=D("0.01")):
    """Do the printed amounts agree?  subtotal + adjustments + tax = total, and total - advance - deductions = amount due."""
    try:
        if ex.get("tax_inclusive_rate"):
            return bool(ex.get("gross"))
        ok = abs(D(ex["subtotal"]) + adj_sum(ex, ("discount", "charge", "roundoff", "tcs", "other")) + D(ex.get("tax") or 0) - D(ex["gross"])) <= tol
        if ex.get("prepaid") and ex.get("amount_due"):
            ok = ok and abs(D(ex["gross"]) - D(ex["prepaid"]) + adj_sum(ex, ("deduction",)) - D(ex["amount_due"])) <= tol
        return ok
    except Exception:
        return False


def _header_reconciles(ex):
    return reconciles(ex)


def read_invoice(pages):
    """pages: [{'page': n, 'lines': [...], 'source': 'native'|'ocr'}] -> extraction dict."""
    ex = _read(pages, merge_orphans)
    if any(p.get("source") == "ocr" for p in pages) and not _repaired_reconciles(ex):
        alt = _read(pages, merge_orphans_next)
        if _repaired_reconciles(alt):
            alt["reader_flags"] = list(alt.get("reader_flags") or []) + ["OCR_ROW_ORDER_REPAIRED"]
            return alt
    return ex


def _repaired_reconciles(ex):
    """Would these amounts reconcile after the usual OCR-slip repair (rupee sign read as a digit)?"""
    import copy
    from . import verify
    e = copy.deepcopy(ex)
    try:
        verify.reconcile_amounts(e)
    except Exception:
        return False
    return _header_reconciles(e)


def _read(pages, merger):
    pages = [dict(p, lines=merger(p["lines"])) if p.get("source") == "ocr" else p for p in pages]
    ev, flags = {}, []
    allines = [(p["page"], l) for p in pages for l in p["lines"]]
    first = pages[0]["lines"]
    text_all = "\n".join(l for _, l in allines)

    def note(field, page, line):
        ev.setdefault(field, dict(page=page, quote=line.strip()[:160]))

    # ---- document type, segmentation ------------------------------------------------------------
    head = "\n".join(first[:16])
    doc_type = ("Credit Note" if re.search(r"CREDIT NOTE|Credit Note\s+\S+\s+dated", head, re.I) and not re.search(r"TAX INVOICE", head)
                else "Delivery Note" if re.search(r"DELIVERY CHALLAN", head, re.I) else "Invoice")
    cues = len(re.findall(r"order slip|token no|order no|change due|cash memo|receipt|thank you for|tender|upi|wallet|server:|table no", text_all, re.I))
    if doc_type == "Invoice" and cues >= 2 and not re.search(r"\binvoice\b|bill of supply", text_all, re.I):
        doc_type = "Receipt"                      # a till/order slip is not a vendor invoice
    starts = 0
    for p in pages:
        if re.search(r"continued", "\n".join(p["lines"][:14]), re.I):
            continue
        if any(f == "number" and v for f, v, _ in _label_values(p["lines"][:24])) or re.search(r"Subject:\s*Invoice\s+[A-Z0-9]", "\n".join(p["lines"][:30])):
            starts += 1
    # ---- parties -----------------------------------------------------------------------------------------
    vendor_name = None
    TITLE = re.compile(r"^(?:tax\s+invoice|invoice|statement of services|statement|bill of supply|credit note|delivery challan|receipt|original|duplicate|copy|rechnung.*|proforma.*|quotation)\b[\s\w/]*$", re.I)
    for ln in first[:8]:
        for sg in segs(ln):
            if TITLE.match(sg) or is_label(sg) or GSTIN.search(sg) or re.match(r"^[\d\W]+$", sg) or re.search(r"\b\d{5,6}\b", sg):
                continue
            vendor_name = sg
            note("vendor_name", 1, ln)
            break
        if vendor_name:
            break
    bi = next((i for i, l in enumerate(first) if segs(l) and BUYER_LABEL.match(segs(l)[0])), None)
    vend_lines = first[: bi if bi is not None else len(first)]
    buyer_lines = first[bi + 1: bi + 6] if bi is not None else []
    vg = _first_gstin(" ".join(vend_lines))
    bg = _first_gstin(" ".join(buyer_lines))
    if (vg and vg[1]) or (bg and bg[1]):
        flags.append("GSTIN_REPAIRED_FROM_OCR")
    buyer_name = segs(buyer_lines[0])[0] if buyer_lines and segs(buyer_lines[0]) else None
    # table starts after the buyer's tax-id line (robust to blurry headers)
    t_start = 0
    if bi is not None:
        t_start = next((i for i in range(bi + 1, min(len(first), bi + 7)) if GSTIN.search(first[i]) or re.search(r"\b\d{2}[A-Z0-9]{13}\b", first[i])), bi + 3) + 1
    # ---- header fields (only the header region: footer sentences like "invoice date." must not be mistaken for labels) ----
    vals = {}
    for field, v, line in _label_values(first[:t_start] if bi is not None else first[:20]):
        if v and field in ("number", "date", "po") and _plausible(field, v) and field not in vals:
            vals[field] = v
            note(field, 1, line)
    subj = re.search(r"Subject:\s*(?:Invoice|Credit Note)\s+(?P<no>\(number to follow\)|\S+)\s+dated\s+(?P<d>\d{1,2}\s+\w+\s+\d{4})(?:\s+against Ref:\s*(?P<po>\S+))?", text_all)
    if subj:
        if "(number" not in subj.group("no"):
            vals.setdefault("number", subj.group("no"))
        vals.setdefault("date", subj.group("d"))
        if subj.group("po"):
            vals.setdefault("po", subj.group("po"))
        note("number", 1, subj.group(0))
    number = vals.get("number")
    if number and not re.search(r"\d", number):
        number = None
    po = vals.get("po")
    if po and not re.search(r"\d", po):
        po = None
    if not po:
        m = re.search(r"\bPO-\d{2,}\b", text_all)
        po = m.group(0) if m else None
    bank_acc = re.search(r"A/c\s*No\.?:?\s*([\d ]{6,})", text_all)
    ifsc = re.search(r"IFSC:?\s*([A-Z]{4}0[A-Z0-9]{6})", text_all)
    currency = _currency(text_all, bool(vg))          # an Indian VENDOR tax ID is the cue (a US vendor billing an Indian buyer still prints a buyer GSTIN)
    # ---- money rows --------------------------------------------------------------------------------------------
    rows_items, rows_tot, raw_items = [], [], []
    seen_totals = seen_sub = table_started = False
    for gi, (pg, line) in enumerate(allines):
        if TABLE_HEADER.search(line) or re.match(r"^\s*Subject:", line):
            table_started = True
        in_first = pg == 1
        idx_on_page = pages[pg - 1]["lines"].index(line) if line in pages[pg - 1]["lines"] else 0
        if in_first and idx_on_page < t_start:
            continue
        if not in_first and re.search(r"continued|^\s*(Description|Particulars|Ln)\b", line, re.I) and not money_tokens(line):
            continue
        if re.search(r"^\s*Page \d+ of \d+|Amount in words|^Bank|Payment details|Remit to|Banker|Our bank|Please remit|Payment terms|computer generated", line):
            continue
        ms = list(MONEY.finditer(line))
        if not ms:                                                       # whole-number amounts ("60000", "45,000/-")
            ints = _int_amounts(line)
            if ints:
                lab = line[: ints[0].start()].strip(" -₹:₴·")
                is_tot = any(rx.search(lab) for _, rx in TOTAL_PATTERNS)
                if (is_tot or (table_started and not seen_totals and re.search(r"[A-Za-z]{3,}", lab))) and not re.search(r"A/c|IFSC|GSTIN|Phone|Tel|Mob|Call|Pin|PIN", line):
                    ms = ints
        if not ms and not seen_totals and line.strip() and not re.search(r"GSTIN|Hexa|Plot|IFSC|A/c|Subject:|Description|Particulars|HSN|^Page ", line):
            raw_items.append((line.strip(), []))                       # a printed text row, kept in order (for re-pairing amounts to labels)
        if not ms:
            if rows_items and line.strip() and not re.search(r"GSTIN|Hexa|Plot|IFSC|A/c|Subject:|Description|Particulars|HSN", line) and not re.match(r"^\s*(Qty|Rate|Amount|Value|Service)\b", line):
                rows_items[-1]["description"] += " " + line.strip()      # wrapped description line
            continue
        label = line[: ms[0].start()].strip(" -₹:₴·")
        kind = next((k for k, rx in TOTAL_PATTERNS if rx.search(label)), None) or (_fuzzy_kind(label) if len(ms) == 1 and not re.match(r"^\s*\d", line) else None)
        numbered = bool(re.match(r"^\s*\d+[\.\)]?\s", line))
        if kind in ("discount", "charge", "roundoff", "deduction"):
            # words like 'freight' also appear in item descriptions: only a lone-amount row printed after the subtotal counts
            strong = kind in ("roundoff",) or re.match(r"^\s*less\b", label, re.I) or re.search(r"discount", label, re.I)
            if len(ms) != 1 or not (seen_sub or (strong and table_started)):
                kind = next((k for k, rx in TOTAL_PATTERNS if k not in ("discount", "charge", "roundoff", "deduction") and rx.search(label)), None)
        last = ms[-1]
        if kind and not numbered:
            seen_totals = True
            seen_sub = seen_sub or kind == "subtotal"
            neg = bool(last.group(1)) or label.lower().startswith("less") or bool(re.search(r"\(\s*[^\d)]{0,6}$", line[: last.start()]))
            rows_tot.append(dict(kind=kind, label=label, tok=clean_amount(last.group(2)), neg=neg, page=pg, line=line))
        else:
            if re.match(r"^\s*(Carried|Brought) forward", line, re.I):
                continue
            rows_items.append(_item_row(line, pg, ms))
            raw_items.append((rows_items[-1]["description"], [rows_items[-1]["amount"]]))
    rows_all = list(rows_items)
    rows_items = [r for r in rows_items if r["amount"] and (r["description"] or r["qty"])]
    # ---- assemble totals -------------------------------------------------------------------------------------------
    adjustments = []
    for r in rows_tot:
        if r["kind"] in ("discount", "charge", "roundoff", "deduction"):
            v = D(r["tok"])
            v = -abs(v) if r["kind"] == "discount" else (-v if r["neg"] and r["kind"] in ("roundoff", "deduction") else v)
            adjustments.append(dict(label=r["label"][:60], amount=f"{v:.2f}", kind="roundoff" if r["kind"] == "roundoff" else r["kind"]))
            note("adjustments", r["page"], r["line"])
    sub = next((r for r in rows_tot if r["kind"] == "subtotal"), None)
    taxes = [r for r in rows_tot if r["kind"] == "tax"]
    pre = next((r for r in rows_tot if r["kind"] == "prepaid"), None)
    totals = [r for r in rows_tot if r["kind"] == "total"]
    incl = next((r for r in totals if re.search(r"inclusive", r["label"], re.I)), None)
    gross = due = None
    if pre:
        before = [r for r in totals if rows_tot.index(r) < rows_tot.index(pre)]
        after = [r for r in totals if rows_tot.index(r) > rows_tot.index(pre)]
        gross, due = (before[-1] if before else None), (after[0] if after else None)
    else:
        gross = totals[0] if totals else None
        if len(totals) > 1:
            due = totals[1]                      # e.g. 'Net payable' printed after 'Less: TDS'
    inclusive_rate = None
    if incl:
        m = re.search(r"(\d+(?:\.\d+)?)\s*%", incl["label"])
        inclusive_rate = str(D(m.group(1)) / 100) if m else None
    for key, r in (("subtotal", sub), ("gross", gross), ("prepaid", pre), ("amount_due", due)):
        if r:
            note(key, r["page"], r["line"])
    if taxes:
        note("tax", taxes[0]["page"], taxes[0]["line"])
    rows_items, line_flags = _fix_item_rows(rows_all, raw_items, sub["tok"] if (sub and not incl) else None)
    flags += line_flags
    ex = dict(
        document_type=doc_type, vendor_name=vendor_name, vendor_gstin=vg[0] if vg else None,
        buyer_name=buyer_name, buyer_gstin=bg[0] if bg else None, invoice_number=number,
        invoice_date=parse_date(vals.get("date")), currency=currency, po_reference=po,
        subtotal=None if (incl or not sub) else sub["tok"],
        tax=None if (incl or not taxes) else f"{sum((D(t['tok']) for t in taxes), D(0)):.2f}",
        tax_rows=[t["tok"] for t in taxes],
        tax_parts=[dict(type=_tax_kind(t["label"]), amount=t["tok"]) for t in taxes],
        gross=gross["tok"] if gross else None,
        prepaid=pre["tok"] if pre else None,
        amount_due=due["tok"] if due else None,
        tax_inclusive_rate=inclusive_rate, adjustments=adjustments,
        lines=[dict(description=r["description"], qty=r["qty"], unit_price=r["unit"], amount=r["amount"]) for r in rows_items]
        if doc_type != "Delivery Note" else [],
        bank_account=re.sub(r"\D", "", bank_acc.group(1)) if bank_acc else None, bank_ifsc=ifsc.group(1) if ifsc else None,
        bank_change_notice=bool(re.search(r"bank account has changed|account details have changed|new bank account", text_all.lower())),
        early_payment=parse_discount_terms(text_all),
        multiple_documents=starts if starts > 1 else None, reader_flags=flags, evidence=ev, source_pages=[p["source"] for p in pages],
    )
    if doc_type == "Delivery Note":
        ex.update(subtotal=None, tax=None, gross=None, currency=ex["currency"] or "INR")
    if not ex["currency"] and (ex["vendor_gstin"] or ex["buyer_gstin"]) and doc_type == "Invoice":
        ex["currency"] = "INR"                    # an Indian tax ID with no currency printed: assume INR, but say so
        ex["reader_flags"] = list(ex["reader_flags"]) + ["CURRENCY_INFERRED_FROM_TAX_ID"]
    return ex


HEADER_WORDS = {"service", "services", "description", "particulars", "item", "items", "value", "amount", "qty", "quantity", "rate", "details", "goods",
                "sac", "hsn", "hsn/sac", "unit price", "price", "s.no", "sr", "sl", "ln", "no", "hrs/qty"}


def _fix_item_rows(rows_all, raw_items, sub_val):
    """Line items are secondary evidence, but they feed PO-line matching and the 'items add up' check. Scans mangle them in three
    typical ways; each repair is accepted ONLY if the repaired rows then add up to the printed subtotal.
      1. a column-header word ('Service') became a row;
      2. a tax code (SAC/HSN) was read as a quantity or an amount;
      3. amounts sit one row away from their labels."""
    flags = []
    rows = [dict(r) for r in rows_all if r["description"].strip().strip(":").lower() not in HEADER_WORDS]
    counts = {}
    for r in rows:
        if r.get("qty") and re.fullmatch(r"\d{4,8}", r["qty"]):
            counts[r["qty"]] = counts.get(r["qty"], 0) + 1
    codes = {c for c, n in counts.items() if n >= 2}
    for r in rows:
        if r.get("qty") in codes:
            r["qty"] = None
        if r.get("amount") and re.fullmatch(r"\d{4,8}\.00", r["amount"]) and r["amount"][:-3] in codes:
            r["amount"] = None
    if sub_val is None:
        return [r for r in rows if r["amount"]], flags
    sub = D(sub_val)
    have = [r for r in rows if r["amount"]]
    total = sum((D(r["amount"]) for r in have), D(0))
    if abs(total - sub) > D("0.01"):
        missing = [r for r in rows if not r["amount"] and r["description"]]
        if len(missing) == 1 and total < sub:
            missing[0]["amount"] = f"{sub - total:.2f}"          # one row lost its amount: the subtotal says what it must be
            flags.append("LINE_AMOUNT_INFERRED_FROM_SUBTOTAL")
            have = [r for r in rows if r["amount"]]
        else:
            texts = [t for t, a in raw_items if t and t.strip().strip(":").lower() not in HEADER_WORDS and not re.match(r"^(carried|brought) forward", t, re.I)]
            amts = [a[0] for t, a in raw_items if a and not re.match(r"^(carried|brought) forward", t or "", re.I)]
            if len(texts) == len(amts) >= 1 and abs(sum((D(a) for a in amts), D(0)) - sub) <= D("0.01"):
                have = [dict(description=t, qty=None, unit=None, amount=a, page=1) for t, a in zip(texts, amts)]
                flags.append("LINE_ITEMS_REPAIRED_FROM_ROW_ORDER")
    return have, flags


def _item_row(line, page, ms):
    """Parse a table row from the right: amount, [rate, qty], then optional HSN/SAC and serial number; rest = description."""
    amount = clean_amount(ms[-1].group(2))
    rate = clean_amount(ms[-2].group(2)) if len(ms) >= 2 else None
    left = line[: ms[-2].start() if len(ms) >= 2 else ms[-1].start()].strip()
    left = re.sub(r"(?:₹|Rs\.?|INR|USD)\s*$", "", left).strip()
    toks = left.split()
    qty = None
    if rate and toks and re.match(r"^\d+(\.\d+)?$", toks[-1].replace(",", "")):
        qty = toks.pop().replace(",", "")
    elif rate:
        rate = None                                   # two amounts but no quantity: not a unit-rate row
    if toks and re.match(r"^\d{4,8}$", toks[-1]):
        toks.pop()                                    # HSN / SAC
    if toks and re.match(r"^\d+[\.\)]?$", toks[0]):
        toks.pop(0)                                   # serial number
    return dict(description=" ".join(toks), qty=qty, unit=rate, amount=amount, page=page)
