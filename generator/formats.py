"""The same invoice (S01) delivered in every file format a real inbox produces."""
import csv
import io
import os
import subprocess
import tempfile
import zipfile
from email.message import EmailMessage

from PIL import Image

import specs
from render import compute, indian, vendor_view

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pillow_heif = None


def facts(sc):
    c = compute(sc)
    v = vendor_view(sc)
    b = specs.BUYER
    igst = v["gstin"][:2] != b["gstin"][:2]
    return dict(c=c, v=v, b=b, igst=igst, sc=sc,
                rows=[("Sub Total", indian(c["subtotal"])), ("IGST @18%", indian(c["tax"])), ("Total", indian(c["gross"]))])


def page_png(pdf, dpi=150):
    d = tempfile.mkdtemp()
    subprocess.run(["pdftoppm", "-r", str(dpi), "-png", "-f", "1", "-l", "1", pdf, d + "/p"], check=True)
    return Image.open(os.path.join(d, sorted(os.listdir(d))[0])).convert("RGB")


def kv_lines(f):
    sc, v, b = f["sc"], f["v"], f["b"]
    L = [v["name"], v["address"], f"GSTIN: {v['gstin']}", "TAX INVOICE", f"Invoice No.: {sc['number']}", f"Invoice Date: {sc['date'].strftime('%d/%m/%Y')}",
         f"PO No.: {sc['po']}", "", "Bill To", b["name"], b["address"], f"GSTIN: {b['gstin']}", ""]
    return L


def make(sc, pdf_path, out_dir):
    f = facts(sc)
    out = {}
    img = page_png(pdf_path)
    w = lambda name, writer: (writer(os.path.join(out_dir, name)), out.__setitem__(name, True))
    w("F_png.png", lambda p: img.save(p, "PNG"))
    w("F_jpg.jpg", lambda p: img.save(p, "JPEG", quality=85))
    w("F_webp.webp", lambda p: img.save(p, "WEBP", quality=85))
    w("F_tiff.tiff", lambda p: img.save(p, "TIFF"))
    w("F_bmp.bmp", lambda p: img.save(p, "BMP"))
    w("F_gif.gif", lambda p: img.convert("P").save(p, "GIF"))
    if pillow_heif:
        w("F_heic.heic", lambda p: img.save(p, "HEIF"))
    w("F_sideways.jpg", lambda p: img.rotate(90, expand=True).save(p, "JPEG", quality=85))
    w("F_upside_down.jpg", lambda p: img.rotate(180, expand=True).save(p, "JPEG", quality=85))
    w("F_blank.jpg", lambda p: Image.new("RGB", (1240, 1754), (250, 250, 250)).save(p, "JPEG"))
    # --- Word
    import docx
    def mk_docx(p):
        d = docx.Document()
        for line in kv_lines(f):
            d.add_paragraph(line)
        t = d.add_table(rows=1, cols=4)
        for i, h in enumerate(("Description", "Qty", "Rate", "Amount")):
            t.rows[0].cells[i].text = h
        for l in f["c"]["lines"]:
            r = t.add_row().cells
            r[0].text, r[1].text, r[2].text, r[3].text = l["desc"], str(l["qty"]), indian(l["unit"]), indian(l["amount"])
        for lab, val in f["rows"]:
            r = t.add_row().cells
            r[0].text, r[3].text = lab, val
        d.add_paragraph(f"Bank: {f['v']['bank']['bank_name']}  A/c No.: {f['v']['bank']['account_no']}  IFSC: {f['v']['bank']['ifsc']}")
        d.save(p)
    w("F_word.docx", mk_docx)
    # --- Excel / CSV
    import openpyxl
    def mk_xlsx(p):
        wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Invoice"
        for line in kv_lines(f):
            if ": " in line:
                a, b_ = line.split(": ", 1); ws.append([a, b_])
            else:
                ws.append([line])
        ws.append(["Description", "Qty", "Rate", "Amount"])
        for l in f["c"]["lines"]:
            ws.append([l["desc"], float(l["qty"]), float(l["unit"]), float(l["amount"])])
        for lab, val in f["rows"]:
            ws.append([lab, "", "", float(val.replace(",", ""))])
        ws.append(["Bank", f["v"]["bank"]["bank_name"]]); ws.append(["A/c No.", f["v"]["bank"]["account_no"]]); ws.append(["IFSC", f["v"]["bank"]["ifsc"]])
        wb.save(p)
    w("F_excel.xlsx", mk_xlsx)
    def mk_csv(p):
        with open(p, "w", newline="") as fh:
            wr = csv.writer(fh)
            for line in kv_lines(f):
                wr.writerow(line.split(": ", 1) if ": " in line else [line])
            wr.writerow(["Description", "Qty", "Rate", "Amount"])
            for l in f["c"]["lines"]:
                wr.writerow([l["desc"], l["qty"], l["unit"], l["amount"]])
            for lab, val in f["rows"]:
                wr.writerow([lab, "", "", val.replace(",", "")])
            wr.writerow(["Bank", f["v"]["bank"]["bank_name"]]); wr.writerow(["A/c No.", f["v"]["bank"]["account_no"]]); wr.writerow(["IFSC", f["v"]["bank"]["ifsc"]])
    w("F_csv.csv", mk_csv)
    # --- HTML / text / e-mail / zip
    html_rows = "".join(f"<tr><td>{l['desc']}</td><td>{l['qty']}</td><td>{indian(l['unit'])}</td><td>{indian(l['amount'])}</td></tr>" for l in f["c"]["lines"])
    html_rows += "".join(f"<tr><td>{a}</td><td></td><td></td><td>{b_}</td></tr>" for a, b_ in f["rows"])
    page = ("<html><body>" + "".join(f"<p>{l}</p>" for l in kv_lines(f)) + f"<table border=1><tr><th>Description</th><th>Qty</th><th>Rate</th><th>Amount</th></tr>{html_rows}</table>"
            f"<p>Bank: {f['v']['bank']['bank_name']} A/c No.: {f['v']['bank']['account_no']} IFSC: {f['v']['bank']['ifsc']}</p></body></html>")
    w("F_html.html", lambda p: open(p, "w").write(page))
    def mk_txt(p):
        lines = kv_lines(f) + [f"{'Description':<44}{'Qty':>5}{'Rate':>14}{'Amount':>14}"]
        for l in f["c"]["lines"]:
            lines.append(f"{l['desc']:<44}{str(l['qty']):>5}{indian(l['unit']):>14}{indian(l['amount']):>14}")
        for a, b_ in f["rows"]:
            lines.append(f"{a:<63}{b_:>14}")
        lines.append(f"Bank: {f['v']['bank']['bank_name']}  A/c No.: {f['v']['bank']['account_no']}  IFSC: {f['v']['bank']['ifsc']}")
        open(p, "w").write("\n".join(lines))
    w("F_text.txt", mk_txt)
    def mk_eml(p, attach):
        m = EmailMessage(); m["From"] = f"{f['v']['name']} <billing@vendor.example>"; m["To"] = "ap@hexa.example"; m["Subject"] = f"Invoice {sc['number']}"
        if attach:
            m.set_content("Hello,\nPlease find our invoice attached.\nRegards")
            m.add_attachment(open(pdf_path, "rb").read(), maintype="application", subtype="pdf", filename=f"Invoice_{sc['number'].replace('/', '-')}.pdf")
            m.add_attachment(b"Terms and conditions ...", maintype="text", subtype="plain", filename="terms.txt")
        else:
            m.set_content("Invoice below"); m.add_alternative(page, subtype="html")
        open(p, "wb").write(bytes(m))
    w("F_email_with_attachment.eml", lambda p: mk_eml(p, True))
    w("F_email_body_only.eml", lambda p: mk_eml(p, False))
    def mk_zip(p):
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("readme.txt", "Invoice attached")
            z.write(pdf_path, f"Invoice_{sc['number'].replace('/', '-')}.pdf")
    w("F_zip.zip", mk_zip)
    return sorted(out)
