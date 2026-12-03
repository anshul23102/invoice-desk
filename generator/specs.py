"""Reference data and invoice scenarios for the PS-1 test set (all synthetic)."""
from datetime import date
from decimal import Decimal as D

_GST_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def G(g):
    """Give a made-up GSTIN a valid check character (the real mod-36 rule), so the whole test set carries well-formed tax IDs."""
    total = 0
    for i, ch in enumerate(g[:14]):
        v = _GST_CHARS.index(ch) * (1 if i % 2 == 0 else 2)
        total += v // 36 + v % 36
    return g[:14] + _GST_CHARS[(36 - total % 36) % 36]


BUYER = {
    "name": "Hexa Retail Pvt Ltd",
    "address": "Plot 14, Whitefield Main Road, Bengaluru 560066",
    "gstin": G("29AAJCH4821K1Z7"),
}

# ---------------------------------------------------------------- vendors
def _v(vid, name, aliases, addr, gstin, bank, acct, ifsc, status="approved", currency="INR"):
    return dict(vendor_id=vid, name=name, aliases=aliases, address=addr, gstin=gstin,
                bank=dict(bank_name=bank, account_no=acct, ifsc=ifsc), status=status,
                default_currency=currency)

VENDORS = {
    "V001": _v("V001", "Nimbus Cloud Consulting Pvt Ltd", ["Nimbus Cloud", "Nimbus Consulting"],
               "3rd Floor, Magarpatta City, Pune 411013", G("27AABCN1234F1Z5"), "HDFC Bank", "50200012345021", "HDFC0001234"),
    "V002": _v("V002", "Orchid Staffing Solutions LLP", ["Orchid Staffing"],
               "Plot 52, Madhapur, Hyderabad 500081", G("36AAFFO5521M1Z2"), "ICICI Bank", "000405012877", "ICIC0000004"),
    "V003": _v("V003", "Kaveri Facility Services Pvt Ltd", ["Kaveri Facility", "KFS"],
               "12, Guindy Industrial Estate, Chennai 600032", G("33AACCK7812P1Z9"), "State Bank of India", "33218900452", "SBIN0001121"),
    "V004": _v("V004", "Brightline Design Studio", ["Brightline Studio"],
               "Unit 7, Lower Parel, Mumbai 400013", G("27AAGFB3310R1Z1"), "Axis Bank", "917020045511233", "UTIB0000331"),
    "V005": _v("V005", "Sahyadri Logistics Pvt Ltd", ["Sahyadri Logistics"],
               "Gat 220, Chakan MIDC, Pune 410501", G("27AAECS9043L1Z6"), "Kotak Mahindra Bank", "7711234509", "KKBK0000761"),
    "V006": _v("V006", "Meridian Legal Associates", ["Meridian Legal"],
               "B-14, Connaught Place, New Delhi 110001", G("07AAIFM2284Q1Z3"), "HDFC Bank", "50100234455671", "HDFC0000088"),
    "V007": _v("V007", "Tarang Software Labs Pvt Ltd", ["Tarang Labs", "Tarang Software"],
               "88, Indiranagar 100ft Road, Bengaluru 560038", G("29AAHCT6602N1Z8"), "ICICI Bank", "628105500231", "ICIC0006281"),
    "V008": _v("V008", "Atlas Print & Packaging", ["Atlas Print"],
               "Survey 41, Naroda GIDC, Ahmedabad 382330", G("24AABFA1109C1Z4"), "Bank of Baroda", "29780200004517", "BARB0NARODA"),
    "V009": _v("V009", "GreenLeaf Catering Co.", ["Greenleaf Catering Co"],
               "27, Residency Road, Bengaluru 560025", G("29AAFFG4410D1Z0"), "Yes Bank", "004563100012987", "YESB0000045"),
    "V010": _v("V010", "GreenLeaf Caterers Pvt Ltd", ["Greenleaf Caterers"],
               "5, Vijayanagar, Mysuru 570017", G("29AAGCG8830E1Z5"), "Canara Bank", "1156101004432", "CNRB0001156"),
    "V011": _v("V011", "Zenith Global Software Inc", ["Zenith Global"],
               "701 Brazos St, Austin, TX 78701, USA", "", "Silicon Valley Bank", "3300881245", "SVBKUS6S", currency="USD"),
    "V013": _v("V013", "Alpina Maschinenbau GmbH", ["Alpina Maschinenbau"],
               "Hauptstrasse 12, 70173 Stuttgart, Germany", "", "Deutsche Bank", "DE89370400440532013000", "COBADEFF370", currency="EUR"),
    "V012": _v("V012", "Vertex Marketing Services", ["Vertex Marketing"],
               "Sector 18, Gurugram 122015", G("06AAHFV7741B1Z6"), "IDFC First Bank", "10045561203", "IDFB0020101", status="blocked"),
}

# Vendor that is NOT in the master at all.
UNKNOWN_VENDOR = dict(
    name="Pinnacle Digital Works", address="Shop 9, Koramangala, Bengaluru 560034", gstin=G("29AAKFP5532J1Z1"),
    bank=dict(bank_name="RBL Bank", account_no="409001123377", ifsc="RATN0000102"))

# ---------------------------------------------------------------- purchase orders
def _po(num, vendor, lines, currency="INR", status="open", issued=date(2026, 10, 5)):
    out = []
    for i, (desc, uom, qty, unit) in enumerate(lines, 1):
        out.append(dict(line_no=i, description=desc, uom=uom, qty=str(D(qty)), unit_price=str(D(unit)),
                        authorized_pretax=str((D(qty) * D(unit)).quantize(D("0.01")))))
    return dict(po_number=num, vendor_id=vendor, currency=currency, status=status,
                issued=issued.isoformat(), lines=out)

PURCHASE_ORDERS = [
    _po("PO-104", "V001", [("Cloud migration consulting", "lot", 1, 100000)]),
    _po("PO-105", "V002", [("Contract developers - monthly", "dev-month", 12, 75000)]),
    _po("PO-106", "V002", [("Recruitment fees", "lot", 1, 50000)]),
    _po("PO-107", "V005", [("Freight per shipment", "shipment", 50, 4000)]),
    _po("PO-108", "V004", [("Brand identity design - fixed fee", "lot", 1, 120000)]),
    _po("PO-109", "V007", [("Managed application maintenance", "lot", 1, 80000),
                           ("Application support retainer", "lot", 1, 80000)]),
    _po("PO-110", "V006", [("Legal retainer - FY26 H2", "lot", 1, 60000)]),
    _po("PO-111", "V003", [("Facility maintenance services", "lot", 1, 100000)]),
    _po("PO-112", "V008", [("Corrugated shipping boxes", "pcs", 2000, 25)]),
    _po("PO-113", "V003", [("Housekeeping services", "month", 1, 45000)]),
    _po("PO-114", "V008", [("Printed packaging boxes", "lot", 1, 15000)]),
    _po("PO-115", "V007", [("Software development - time and materials", "hour", 200, 2000)]),
    _po("PO-116", "V011", [("Software licence renewal", "lot", 1, 200000)]),
    _po("PO-117", "V012", [("Digital campaign management", "lot", 1, 75000)]),
    _po("PO-118", "V007", [("Mobile app enhancements", "lot", 1, 90000)]),
    _po("PO-119", "V009", [("Catering - Q4 event", "lot", 1, 40000)]),
    _po("PO-120", "V009", [("Catering - Q1 event", "lot", 1, 40000)]),
    _po("PO-121", "V003", [("Housekeeping annual contract", "lot", 1, 120000)]),
    _po("PO-122", "V004", [("Photography package", "lot", 1, 100000)]),
    _po("PO-123", "V006", [("Contract review services", "lot", 1, 80000)]),
    # real-world variation POs
    _po("PO-140", "V001", [("Cloud operations services", "lot", 1, 300000)]),
    _po("PO-141", "V011", [("Software support services", "lot", 1, 5000)], currency="USD"),
    _po("PO-142", "V007", [("Annual maintenance contract - servers", "lot", 1, 120000), ("On-site engineer support", "lot", 1, 60000)]),
    _po("PO-143", "V013", [("Spare parts consignment", "lot", 1, 2500)], currency="EUR"),
    _po("PO-144", "V001", [("Penetration testing", "lot", 1, 100000)]),
    _po("PO-145", "V006", [("Advisory services", "lot", 1, 150000)]),
    _po("PO-146", "V003", [("Housekeeping services - whole rupee", "lot", 1, 100000)]),
    _po("PO-147", "V004", [("Design retainer", "lot", 1, 100000)]),
    _po("PO-148", "V004", [("Photography retainer", "lot", 1, 100000)]),
    _po("PO-149", "V001", [("Network services", "lot", 1, 100000)]),
    _po("PO-150", "V005", [("Freight services", "lot", 1, 100000)]),
    _po("PO-151", "V002", [("Contract developers", "lot", 1, 200000)]),
    # tax-type and PO-tolerance scenarios
    _po("PO-152", "V007", [("Platform support services", "lot", 1, 100000)]),
    _po("PO-153", "V001", [("Managed security monitoring", "lot", 1, 100000)]),
    _po("PO-154", "V009", [("Catering - Q2 event", "lot", 1, 40000)]),
    _po("PO-155", "V004", [("Brand collateral design", "lot", 1, 100000)]),
    _po("PO-156", "V004", [("Event collateral design", "lot", 1, 100000)]),
    _po("PO-157", "V001", [("Data platform build", "lot", 1, 2000000)]),
    # happy-path POs
    _po("PO-130", "V003", [("Housekeeping services", "month", 6, 45000)]),
    _po("PO-131", "V004", [("UI design sprints", "lot", 1, 150000)]),
    _po("PO-132", "V006", [("Legal retainer", "month", 3, 60000)]),
    _po("PO-133", "V005", [("Freight per shipment", "shipment", 50, 4000)]),
    _po("PO-134", "V007", [("API integration work", "hour", 150, 2000), ("QA support", "hour", 60, 1500)]),
    _po("PO-135", "V008", [("Printed brochures A4", "pcs", 6000, 12)]),
    _po("PO-136", "V002", [("Contract developer - monthly", "month", 6, 120000)]),
    _po("PO-137", "V001", [("Security assessment", "lot", 1, 100000)]),
]

# Prior state of the ledger before any test run: amounts already cleared (pre-tax).
LEDGER_SEED = [
    dict(vendor_id="V006", invoice_number="ML/2026/041", invoice_date="2026-10-28", po_number="PO-110",
         line_no=1, pretax="30000.00", gross="35400.00", status="cleared", seed_pdf="seed_invoices/ML-2026-041.pdf"),
    dict(vendor_id="V004", invoice_number="BD-077", invoice_date="2026-11-02", po_number="PO-108",
         line_no=1, pretax="50000.00", gross="59000.00", status="cleared", seed_pdf="seed_invoices/BD-077.pdf"),
    dict(vendor_id="V003", invoice_number="KFS/2026/1790", invoice_date="2026-09-30", po_number="PO-121",
         line_no=1, pretax="50000.00", gross="59000.00", status="cleared", seed_pdf=None),
    dict(vendor_id="V003", invoice_number="KFS/2026/1791", invoice_date="2026-10-31", po_number="PO-121",
         line_no=1, pretax="30000.00", gross="35400.00", status="cleared", seed_pdf=None),
]

POLICY = {
    "arithmetic_rounding_tolerance": "1.00",
    "overspend_tolerance": "0.00",
    "overspend_tolerance_pct": "1.0",
    "overspend_tolerance_cap": "5000.00",
    "tax_rate_default": "0.18",
    "buyer_legal_name": BUYER["name"],
    "buyer_gstin": BUYER["gstin"],
    "required_fields": ["vendor", "invoice_number", "invoice_date", "currency", "subtotal_or_taxable", "total"],
    "currency_rule": "invoice currency must equal PO currency",
    "bank_change_rule": "any bank details differing from vendor master -> review (verify out of band)",
    "pa_rule": "payment is never released by the system; it proposes and reserves only",
}

# ---------------------------------------------------------------- scenarios
def S(**kw):
    kw.setdefault("variants", ["digital"])
    kw.setdefault("reasons", [])
    kw.setdefault("flags", [])
    kw.setdefault("consumed", "0.00")
    kw.setdefault("group", None)
    kw.setdefault("seq", None)
    kw.setdefault("currency", "INR")
    kw.setdefault("doc_type", "Invoice")
    kw.setdefault("vendor", None)
    return kw

d = D
SCENARIOS = [
    # ---- demo chain on PO-104 ------------------------------------------------
    S(id="S01_clean_clearance", layout="L5", vendor="V001", number="NCC/2026/0118", date=date(2026, 11, 3),
      po="PO-104", lines=[("Cloud migration consulting - Phase 1", "998314", d(1), d(60000))],
      variants=["digital", "scan"], outcome="cleared", consumed="60000.00", group="demo_po104", seq=1,
      next="Reserve 60,000.00 pre-tax against PO-104 line 1 (balance becomes 40,000.00).",
      desc="Happy path. Pre-tax 60,000 vs PO-104 balance 1,00,000."),
    S(id="S02_over_balance_scan", layout="L5", vendor="V001", number="NCC/2026/0124", date=date(2026, 11, 19),
      po="PO-104", lines=[("Cloud migration consulting - Phase 2", "998314", d(1), d(45000))],
      advance=d(10000), variants=["scan", "degraded", "digital"], outcome="review",
      reasons=["PO_BALANCE_EXCEEDED"], group="demo_po104", seq=2, depends_on="S01_clean_clearance",
      next="Ask the PO-104 owner whether an extra 5,000.00 was authorised.",
      desc=("Signature demo. Page prints BOTH 43,100.00 (amount due after 10,000 advance) and 53,100.00 gross; "
            "the PO is tested on the 45,000.00 pre-tax value against the 40,000.00 left after S01 -> over by 5,000.00.")),
    # ---- duplicates / revisions ---------------------------------------------
    S(id="S03_rescan_duplicate", layout="L8", vendor="V006", number="ML/2026/041", date=date(2026, 10, 28),
      po="PO-110", lines=[("Legal retainer - October 2026", "998212", d(1), d(30000))],
      variants=["scan", "degraded"], outcome="duplicate", reasons=["DUPLICATE_OF_EXISTING"],
      next="Link to earlier cleared invoice ML/2026/041; consume 0.00.",
      desc="Re-scan of an already cleared invoice. File hash differs; business identity matches."),
    S(id="S04_revised_same_number", layout="L1", vendor="V004", number="BD-077", date=date(2026, 11, 9),
      po="PO-108", lines=[("Brand identity design - fixed fee (revised scope)", "998391", d(1), d(55000))],
      variants=["digital", "scan"], outcome="review", reasons=["POSSIBLE_REVISION"],
      next="Ask vendor/PO owner: is BD-077 a revision (cleared amount was 50,000.00) or a second charge?",
      desc="Same vendor + invoice number as a cleared invoice, but amount changed 50,000 -> 55,000."),
    # ---- PO matching ----------------------------------------------------------
    S(id="S05_missing_po_reference", layout="L2", vendor="V002", number="OSL-2211", date=date(2026, 11, 12),
      po=None, lines=[("Resource augmentation - November 2026 (2 developers)", "998313", d(2), d(75000))],
      variants=["digital", "scan"], outcome="review", reasons=["PO_REFERENCE_MISSING"],
      candidates=["PO-105"], next="Confirm candidate PO-105 (best match) before clearing.",
      desc="No PO number printed. Candidates: PO-105 (strong), PO-106 (weak)."),
    S(id="S06_ambiguous_po_line", layout="L4", vendor="V007", number="TSL/NOV/0412", date=date(2026, 11, 14),
      po="PO-109", lines=[("Application services - November", "998313", d(1), d(70000))],
      variants=["digital"], outcome="review", reasons=["AMBIGUOUS_PO_LINE"], candidates=["PO-109#1", "PO-109#2"],
      next="Procurement to pick PO-109 line 1 or line 2.",
      desc="Wording fits two PO lines equally ('application services'); each has 80,000 authorised."),
    S(id="S07_unit_rate_mismatch", layout="L3", vendor="V005", number="SL/26/7781", date=date(2026, 11, 10),
      po="PO-107", lines=[("Freight per shipment - Nov", "996511", d(10), d(6000))],
      variants=["digital", "scan"], outcome="review", reasons=["UNIT_PRICE_MISMATCH"],
      next="Invoice rate 6,000.00 vs PO rate 4,000.00 per shipment.",
      desc="Total 60,000 is well within the 2,00,000 PO, but the unit rate is 50% above the PO."),
    S(id="S08_arithmetic_mismatch", layout="L6", vendor="V003", number="KFS/2026/1822", date=date(2026, 11, 8),
      po="PO-111", lines=[("Facility maintenance - AC servicing", "995461", d(1), d(20000)),
                          ("Facility maintenance - pest control", "995461", d(1), d(16000))],
      total_override=d("43380.00"), variants=["digital", "scan"], outcome="review",
      reasons=["ARITHMETIC_MISMATCH"], next="Printed total 43,380.00 but lines+tax = 42,480.00 (diff 900.00).",
      desc="Printed total does not reconcile with lines and GST."),
    S(id="S09_missing_invoice_number", layout="L2", vendor="V003", number=None, date=date(2026, 11, 15),
      po="PO-113", lines=[("Housekeeping services - November 2026", "998533", d(1), d(45000))],
      variants=["digital"], outcome="review", reasons=["MISSING_REQUIRED_FIELD"],
      next="Request invoice number from vendor; do not clear.", desc="Invoice number is blank."),
    # ---- reading problems -------------------------------------------------------
    S(id="S10_stale_text_layer", layout="L1", vendor="V008", number="APP/26/0933", date=date(2026, 11, 16),
      po="PO-114", lines=[("Printed packaging boxes", "4819", d(1), d(13000))],
      stale_lines=[("Printed packaging boxes", "4819", d(1), d(18000))], tax_rate=d("0.12"),
      variants=["digital", "hybrid_stale"], outcome="cleared", flags=["TEXT_LAYER_CONFLICT"],
      consumed="13000.00", next="Printed value 13,000.00 wins after visual re-read; log the conflict.",
      desc=("Image page shows 13,000.00 pre-tax but its hidden text layer says 18,000.00. "
            "PO-114 has 15,000 left: wrong reading -> false 'over balance'.")),
    S(id="S11_multipage_carried_forward", layout="L7", vendor="V007", number="TSL/NOV/0420", date=date(2026, 11, 20),
      po="PO-115", lines="MULTIPAGE", variants=["digital", "scan"], outcome="cleared", consumed="320000.00",
      next="Reserve 3,20,000.00 against PO-115 (160 of 200 hours).",
      desc="24 line items over 3 pages with 'carried forward / brought forward' rows. Rows must not double count."),
    # ---- document-level problems ---------------------------------------------------
    S(id="S12_credit_note", layout="L2", vendor="V001", doc_type="Credit Note", number="NCC/CN/2026/009",
      date=date(2026, 11, 20), po="PO-104", lines=[("Credit against NCC/2026/0118 - scope reduction", "998314", d(1), d(15000))],
      variants=["digital"], outcome="review", reasons=["NOT_AN_INVOICE_CREDIT_NOTE"],
      next="Route to credit-note path; do not restore PO balance automatically.", desc="Credit note, not an invoice."),
    S(id="S13_delivery_note", layout="L3", vendor="V008", doc_type="Delivery Note", number="DC/26/4410",
      date=date(2026, 11, 17), po="PO-112", lines=[("Corrugated shipping boxes", "4819", d(500), d(0))],
      no_prices=True, variants=["digital"], outcome="review", reasons=["NOT_AN_INVOICE_DELIVERY_NOTE"],
      next="Attach as goods-receipt evidence; no payment decision.", desc="Delivery challan uploaded by mistake."),
    S(id="S14_foreign_currency", layout="L3", vendor="V011", number="ZG-2026-1187", date=date(2026, 11, 13),
      po="PO-116", currency="USD", tax_rate=d("0"), lines=[("Annual software licence renewal", "998431", d(1), d(2400))],
      variants=["digital", "scan"], outcome="review", reasons=["CURRENCY_MISMATCH"],
      next="Invoice is USD 2,400.00 but PO-116 is in INR; finance to confirm FX treatment.",
      desc="Foreign-currency invoice against an INR PO. No GST."),
    S(id="S22_wrong_buyer", layout="L1", vendor="V006", number="MLA/2026/118", date=date(2026, 11, 11),
      po="PO-123", buyer_override=dict(name="Hexa Retailers Private Limited", address="Brigade Road, Bengaluru 560001",
                                       gstin=G("29AAJCH9921L1Z3")),
      lines=[("Contract review services - Nov", "998212", d(1), d(40000))], variants=["digital"],
      outcome="review", reasons=["BUYER_MISMATCH"], next="Ask vendor to re-issue to Hexa Retail Pvt Ltd.",
      desc="Billed to a similar-sounding but different legal entity."),
    S(id="S23_tax_inclusive", layout="L6", vendor="V004", number="BDS/118", date=date(2026, 11, 18),
      po="PO-122", tax_inclusive=True, lines=[("Photography package - product shoot (incl. 18% GST)", "998386", d(1), d(59000))],
      variants=["digital", "scan"], outcome="cleared", flags=["SUBTOTAL_DERIVED_FROM_INCLUSIVE_TOTAL"],
      consumed="50000.00", next="Pre-tax derived as 59,000 / 1.18 = 50,000.00; reserve that.",
      desc="Only a GST-inclusive total is printed. Pre-tax must be derived and flagged as derived."),
    # ---- vendor identity / fraud -------------------------------------------------------
    S(id="S15a_unknown_vendor", layout="L2", vendor="UNKNOWN", number="PDW-0091", date=date(2026, 11, 14),
      po="PO-104", lines=[("Consulting services", "998314", d(1), d(30000))], variants=["digital"],
      outcome="review", reasons=["VENDOR_NOT_APPROVED", "PO_VENDOR_MISMATCH"],
      next="Vendor not in master and does not own PO-104. Procurement to investigate.",
      desc="Unknown supplier quoting someone else's PO number."),
    S(id="S15b_blocked_vendor", layout="L6", vendor="V012", number="VMS/1204", date=date(2026, 11, 12),
      po="PO-117", lines=[("Digital campaign management - November", "998361", d(1), d(75000))],
      variants=["digital"], outcome="review", reasons=["VENDOR_BLOCKED"],
      next="Vendor is blocked in master; do not pay.", desc="Valid PO, but the vendor is blocked."),
    S(id="S16_bank_details_changed", layout="L4", vendor="V007", number="TSL/NOV/0431", date=date(2026, 11, 21),
      po="PO-118", lines=[("Mobile app enhancements - final milestone", "998314", d(1), d(90000))],
      bank_override=dict(bank_name="ICICI Bank", account_no="628105509918", ifsc="ICIC0006281"),
      notes=["Please note: our bank account has changed. Kindly remit to the account below."],
      variants=["digital", "scan"], outcome="review", reasons=["BANK_DETAILS_CHANGED"],
      next="Verify new account by call-back to a known number before any payment.",
      desc="Classic payment-fraud pattern: bank details differ from vendor master."),
    S(id="S17a_ambiguous_vendor_name", layout="L6", vendor="V009", name_override="GreenLeaf Cater.", no_gstin=True,
      number="GLC-3307", date=date(2026, 11, 9), po="PO-119",
      lines=[("Catering - Q4 event", "996334", d(1), d(30000))], variants=["digital"],
      outcome="review", reasons=["AMBIGUOUS_VENDOR"], candidates=["V009", "V010"],
      next="Name matches two vendors and no tax ID is printed.", desc="Truncated name 'GreenLeaf Cater.' is equally close to two vendors; no GSTIN printed."),
    S(id="S17b_vendor_resolved_by_gstin", layout="L8", vendor="V009", name_override="Green Leaf Catering",
      number="GLC-3311", date=date(2026, 11, 9), po="PO-120",
      lines=[("Catering - Q1 event", "996334", d(1), d(30000))], variants=["digital"],
      outcome="cleared", consumed="30000.00", flags=["VENDOR_RESOLVED_BY_GSTIN"],
      next="GSTIN resolves vendor to V009; clear and reserve 30,000.00.", desc="Same sloppy name, but GSTIN is printed."),
    # ---- concurrency ---------------------------------------------------------------------
    S(id="S18a_concurrent_split_a", layout="L1", vendor="V003", number="KFS/2026/1801", date=date(2026, 11, 20),
      po="PO-121", lines=[("Housekeeping annual contract - instalment 3", "998533", d(1), d(30000))],
      outcome="one_of_group_cleared", group="concurrent_po121", consumed="30000.00",
      reasons=["PO_BALANCE_EXCEEDED"], next="Submit with S18b at the same time; exactly one may clear.",
      desc="PO-121 has 40,000 left. Two 30,000 invoices arrive together."),
    S(id="S18b_concurrent_split_b", layout="L4", vendor="V003", number="KFS/2026/1802", date=date(2026, 11, 20),
      po="PO-121", lines=[("Housekeeping annual contract - instalment 4", "998533", d(1), d(30000))],
      outcome="one_of_group_cleared", group="concurrent_po121", consumed="30000.00",
      reasons=["PO_BALANCE_EXCEEDED"], next="Submit with S18a at the same time; exactly one may clear.",
      desc="Second half of the concurrency pair."),
]

# ---- real-world variation: none of these should raise an alarm ------------------------------------------------------------
REAL = [
    S(id="R01_discount_freight_roundoff", layout="L2", vendor="V001", number="NCC/2026/0201", date=date(2026, 11, 16), po="PO-140",
      lines=[("Cloud operations - monitoring", "998314", d(1), d(120000)), ("Cloud operations - incident response", "998314", d(1), d(80000))],
      discount_pct=d("0.05"), charges=[("Packing & Forwarding", d(450))], auto_round=True, variants=["digital", "scan"], outcome="cleared",
      consumed="190450.00", next="Reserve pre-tax 1,90,450.00 (after 5% discount, with freight).",
      desc="Two lines, 5% discount, freight, GST on the discounted value, and a round-off row."),
    S(id="R02_whole_rupee_no_decimals", layout="L10", vendor="V003", number="KFS/26-27/0210", date=date(2026, 11, 17), po="PO-146",
      lines=[("Housekeeping services - November", "998533", d(1), d(50000))], variants=["digital", "scan"], outcome="cleared", consumed="50000.00",
      next="Clear.", desc="Indian whole-rupee style: every amount printed without decimals (45,000/-)."),
    S(id="R03_no_subtotal_row", layout="L4", vendor="V004", number="BD-090", date=date(2026, 11, 18), po="PO-147", hide_subtotal=True,
      lines=[("Design retainer - November", "998391", d(1), d(75000))], variants=["digital"], outcome="cleared", flags=["SUBTOTAL_DERIVED"],
      consumed="75000.00", next="Pre-tax derived from total and tax.", desc="Invoice prints only tax and total; no subtotal row."),
    S(id="R04_us_vendor_usd_po", layout="L9", vendor="V011", number="ZG-2026-1301", date=date(2026, 11, 20), po="PO-141", currency="USD", tax_rate=d("0"),
      lines=[("Support hours - November", "", d(20), d(150)), ("Priority response add-on", "", d(1), d(500))], charges=[("Shipping", d(75))],
      variants=["digital", "scan"], outcome="cleared", consumed="3575.00", next="Clear.", desc="US vendor, USD invoice against a USD PO, shipping line, no GST, 'Nov 20, 2026' dates."),
    S(id="R05_buyer_other_state_gstin", layout="L1", vendor="V001", number="NCC/2026/0203", date=date(2026, 11, 12), po="PO-149",
      buyer_override=dict(name="Hexa Retail Pvt Ltd", address="Nehru Place, New Delhi 110019", gstin=G("07AAJCH4821K1Z7")),
      lines=[("Network services - November", "998314", d(1), d(40000))], variants=["digital"], outcome="cleared", flags=["BUYER_OTHER_STATE_REGISTRATION"],
      consumed="40000.00", next="Clear.", desc="Billed to our company's Delhi GST registration (same PAN as the Bengaluru one)."),
    S(id="R06a_vendor_name_long_form", layout="L2", vendor="V001", name_override="NIMBUS CLOUD CONSULTING PRIVATE LIMITED", number="NCC/2026/0204",
      date=date(2026, 11, 13), po="PO-144", lines=[("Penetration testing - external", "998314", d(1), d(30000))], variants=["digital"], outcome="cleared",
      flags=["VENDOR_RESOLVED_BY_GSTIN"], consumed="30000.00", next="Clear.", desc="Vendor prints its name in capitals with 'Private Limited'."),
    S(id="R06b_vendor_name_typo_no_gstin", layout="L2", vendor="V005", name_override="Sahyadri Logistic Pvt Ltd", no_gstin=True, number="SL/26/7900",
      date=date(2026, 11, 13), po="PO-150", lines=[("Freight services - Nov", "996511", d(1), d(30000))], variants=["digital"], outcome="cleared",
      flags=["VENDOR_FUZZY_NAME"], consumed="30000.00", next="Clear.", desc="Name has a one-letter slip and no tax ID is printed; only one vendor is close."),
    S(id="R07a_po_ref_no_dash", layout="L3", vendor="V006", number="MLA/2026/130", date=date(2026, 11, 14), po="PO145",
      lines=[("Advisory services - November", "998212", d(1), d(60000))], variants=["digital"], outcome="cleared", flags=["PO_REFERENCE_NORMALISED"],
      consumed="60000.00", next="Clear.", desc="PO printed as 'PO145' instead of 'PO-145'."),
    S(id="R07b_po_ref_bare_number", layout="L2", vendor="V004", number="BD-091", date=date(2026, 11, 14), po="148",
      lines=[("Photography retainer - November", "998386", d(1), d(40000))], variants=["digital"], outcome="cleared", flags=["PO_REFERENCE_NORMALISED"],
      consumed="40000.00", next="Clear.", desc="PO printed as just '148'."),
    S(id="R08_multiline_wording_matches", layout="L4", vendor="V007", number="TSL/NOV/0450", date=date(2026, 11, 19), po="PO-142",
      lines=[("Annual maintenance - servers (Nov)", "998313", d(1), d(10000)), ("On-site engineer support - Nov", "998313", d(1), d(5000))],
      variants=["digital", "scan"], outcome="cleared", flags=["PO_LINE_MATCHED_BY_WORDING"], consumed="15000.00", next="Clear.",
      desc="Two PO lines; invoice wording is close but not identical to each."),
    S(id="R09_tds_deduction", layout="L2", vendor="V002", number="OSL-2300", date=date(2026, 11, 15), po="PO-151", tds_pct=d("0.10"),
      lines=[("Contract developers - November", "998313", d(1), d(100000))], variants=["digital", "scan"], outcome="cleared", consumed="100000.00",
      next="Clear.", desc="TDS deducted after the total ('Less: TDS @10%'); payable is lower than the invoice total."),
    S(id="R10_eu_comma_decimals", layout="L11", vendor="V013", number="RE-2026-4471", date=date(2026, 11, 18), po="PO-143", currency="EUR", tax_rate=d("0.19"),
      lines=[("Spare parts consignment", "8431", d(1), d(2100))], variants=["digital", "scan"], outcome="cleared", consumed="2100.00", next="Clear.",
      desc="German vendor, EUR invoice with 1.234,56 number format and VAT 19% against a EUR PO."),
]
SCENARIOS += REAL

# ---- plain happy-path invoices across all 8 layouts (extraction accuracy set)
HAPPY = [
    ("H01", "L1", "V003", "KFS/2026/1840", date(2026, 11, 4), "PO-130",
     [("Housekeeping services - November 2026", "998533", d(1), d(45000))], ["digital", "scan", "degraded"]),
    ("H02", "L2", "V004", "BD-081", date(2026, 11, 5), "PO-131",
     [("UI design sprint 2", "998391", d(1), d(65000))], ["digital", "scan"]),
    ("H03", "L3", "V006", "MLA/2026/122", date(2026, 11, 6), "PO-132",
     [("Legal retainer - November", "998212", d(1), d(60000))], ["digital", "photo"]),
    ("H04", "L4", "V005", "SL/26/7802", date(2026, 11, 7), "PO-133",
     [("Freight per shipment - Nov", "996511", d(12), d(4000))], ["digital", "scan"]),
    ("H05", "L5", "V007", "TSL/NOV/0440", date(2026, 11, 9), "PO-134",
     [("API integration work", "998314", d(80), d(2000)), ("QA support", "998314", d(40), d(1500))],
     ["digital", "degraded"]),
    ("H06", "L6", "V008", "APP/26/0951", date(2026, 11, 10), "PO-135",
     [("Printed brochures A4", "4901", d(5000), d(12))], ["digital", "scan", "degraded"]),
    ("H07", "L7", "V002", "OSL-2230", date(2026, 11, 11), "PO-136",
     [("Contract developer - November 2026", "998313", d(1), d(120000))], ["digital", "scan"]),
    ("H08", "L8", "V001", "NCC/2026/0131", date(2026, 11, 12), "PO-137",
     [("Security assessment - external VAPT", "998314", d(1), d(85000))], ["digital", "scan"]),
]
for (hid, lay, ven, num, dt, po, lines, var) in HAPPY:
    total = sum(q * u for (_, _, q, u) in lines)
    SCENARIOS.append(S(id=f"{hid}_happy_{lay}", layout=lay, vendor=ven, number=num, date=dt, po=po, lines=lines,
                       variants=var, outcome="cleared", consumed=f"{total:.2f}",
                       tax_rate=d("0.12") if ven == "V008" else d("0.18"),
                       next="Clear and reserve pre-tax amount.", desc=f"Plain clean invoice in layout {lay}."))

# ---- GST type and PO tolerance (added after the audit) ---------------------------------------------------------------------
SCENARIOS += [
    S(id="S24_igst_charged_inside_state", layout="L4", vendor="V007", number="TSL/NOV/0460", date=date(2026, 11, 22), po="PO-152", tax_force="IGST",
      lines=[("Platform support services - November", "998313", d(1), d(60000))], variants=["digital"], outcome="review", reasons=["TAX_TYPE_MISMATCH"],
      next="Vendor is in Karnataka and so are we: the invoice must charge CGST and SGST, not IGST.",
      desc="Same-state supply billed with IGST. The buyer could not claim the tax credit as printed."),
    S(id="S25_cgst_sgst_charged_across_states", layout="L1", vendor="V001", number="NCC/2026/0301", date=date(2026, 11, 22), po="PO-153", tax_force="CGST_SGST",
      lines=[("Managed security monitoring - November", "998314", d(1), d(50000))], variants=["digital"], outcome="review", reasons=["TAX_TYPE_MISMATCH"],
      next="Vendor is in Maharashtra and we are in Karnataka: the invoice must charge IGST, not CGST and SGST.",
      desc="Inter-state supply billed with CGST and SGST."),
    S(id="S26_cgst_sgst_unequal", layout="L6", vendor="V009", number="GLC-3420", date=date(2026, 11, 23), po="PO-154", tax_force="UNEQUAL",
      lines=[("Catering - Q2 event", "996334", d(1), d(30000))], variants=["digital"], outcome="review", reasons=["TAX_TYPE_MISMATCH"],
      next="CGST and SGST must be equal halves; the invoice prints 10% and 8%.",
      desc="Right tax type, but CGST and SGST are not equal. Totals still add up, so arithmetic alone would clear it."),
    S(id="S27_cgst_sgst_correct_inside_state", layout="L1", vendor="V007", number="TSL/NOV/0461", date=date(2026, 11, 23), po="PO-152",
      lines=[("Platform support services - December", "998313", d(1), d(40000))], variants=["digital"], outcome="cleared", consumed="40000.00",
      next="Clear.", desc="Same-state supply with CGST and SGST in equal halves: the correct form."),
    S(id="S28_small_overage_within_tolerance", layout="L2", vendor="V004", number="BD-101", date=date(2026, 11, 24), po="PO-155",
      lines=[("Brand collateral design - final delivery", "998391", d(1), d(100800))], variants=["digital", "scan"], outcome="cleared",
      flags=["WITHIN_PO_TOLERANCE"], consumed="100800.00", next="Clear; the 800.00 over the PO line is inside the 1% tolerance and is noted.",
      desc="0.8% over the PO line. A strict zero-tolerance rule would stop a good invoice for a rounding-sized difference."),
    S(id="S29_overage_beyond_tolerance", layout="L2", vendor="V004", number="BD-102", date=date(2026, 11, 24), po="PO-156",
      lines=[("Event collateral design - final delivery", "998391", d(1), d(103000))], variants=["digital"], outcome="review",
      reasons=["PO_BALANCE_EXCEEDED"], next="Ask the PO-156 owner whether an extra 3,000.00 was authorised.",
      desc="3% over the PO line: beyond the 1% tolerance, so it is held."),
    S(id="S30_overage_beyond_rupee_cap", layout="L2", vendor="V001", number="NCC/2026/0310", date=date(2026, 11, 25), po="PO-157",
      lines=[("Data platform build - final milestone", "998314", d(1), d(2030000))], variants=["digital"], outcome="review",
      reasons=["PO_BALANCE_EXCEEDED"], next="Ask the PO-157 owner whether an extra 30,000.00 was authorised.",
      desc="1.5% over a large PO line. A percentage alone would allow 30,000; the rupee cap (5,000) stops it."),
]

SCENARIOS.append(S(id="S05b_missing_po_again", layout="L3", vendor="V002", number="OSL-2240", date=date(2026, 11, 24), po=None,
      lines=[("Resource augmentation - November 2026 (2 developers)", "998313", d(2), d(75000))], variants=["digital"], outcome="review",
      reasons=["PO_REFERENCE_MISSING"], candidates=["PO-105"], group="learning_demo",
      next="On its own this is held. After a reviewer resolves 'Missing PO number' (S05), it clears without help.",
      desc="Learning demo: same vendor and wording as S05, different invoice. Held on a fresh system; clears by itself once a reviewer has taught it."))

SEED_INVOICES = [
    S(id="ML-2026-041", layout="L8", vendor="V006", number="ML/2026/041", date=date(2026, 10, 28), po="PO-110",
      lines=[("Legal retainer - October 2026", "998212", d(1), d(30000))]),
    S(id="BD-077", layout="L1", vendor="V004", number="BD-077", date=date(2026, 11, 2), po="PO-108",
      lines=[("Brand identity design - fixed fee", "998391", d(1), d(50000))]),
]

# Layouts held out for testing (all variants of a layout stay on the same side of the split).
DEV_LAYOUTS = {"L1", "L2", "L3", "L4", "L5"}
TEST_LAYOUTS = {"L6", "L7", "L8", "L9", "L10", "L11"}   # L9 (US), L10 (whole rupee) and L11 (EU) were added after the reader was tuned: true hold-out

# 24 task lines for the multi-page invoice (hours at 2,000.00, total 160 hours = 3,20,000.00)
TASKS = [
    "Checkout module - cart API", "Checkout module - payment hooks", "Checkout module - error states",
    "Search - index design", "Search - ranking tweaks", "Search - filters UI", "Auth - SSO integration",
    "Auth - session hardening", "Notifications - email templates", "Notifications - push service",
    "Admin - roles screen", "Admin - audit export", "Reports - weekly digest", "Reports - CSV export",
    "Performance - query tuning", "Performance - caching layer", "QA - regression suite", "QA - load tests",
    "DevOps - CI pipeline", "DevOps - staging refresh", "Docs - API reference", "Docs - runbook",
    "Support - hotfix triage", "Sprint ceremonies and planning",
]
TASK_HOURS = [8, 6, 5, 10, 7, 4, 9, 6, 8, 5, 7, 6, 10, 8, 4, 6, 9, 7, 5, 8, 6, 5, 4, 7]
assert sum(TASK_HOURS) == 160 and len(TASK_HOURS) == len(TASKS) == 24
