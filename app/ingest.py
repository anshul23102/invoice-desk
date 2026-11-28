"""Intake: turn ANY reasonable upload into a PDF the rest of the pipeline can read. The original file is kept untouched.

Formats: PDF, photos/scans (JPG, PNG, HEIC/HEIF, WebP, TIFF, GIF, BMP), Word/OpenOffice/RTF, Excel/CSV, PowerPoint, plain text,
HTML, Markdown, XPS/EPUB/SVG, e-mail (.eml: the invoice attachment or the body) and ZIP (first supported file inside).
File TYPE is decided from the file's bytes, not its name or the browser's content-type.
"""
import csv
import email
import email.policy
import html
import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile

import pymupdf
from PIL import Image, ImageOps

try:                                           # iPhone photos
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:                              # pragma: no cover
    pillow_heif = None

Image.MAX_IMAGE_PIXELS = 120_000_000           # refuse decompression bombs
MAX_PAGES = 12
MAX_IMAGE_SIDE = 3200
ACCEPTED_TEXT = "PDF, photos (JPG, PNG, HEIC, WebP, TIFF, GIF, BMP), Word (.docx/.doc/.odt/.rtf), Excel/CSV, PowerPoint, text/HTML, e-mail (.eml) or ZIP"
IMAGE_KINDS = {"jpeg", "png", "gif", "bmp", "tiff", "webp", "heic"}
OFFICE_KINDS = {"docx", "doc", "odt", "rtf", "pptx", "ppt", "xls", "ods", "odp"}


class IngestError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def sniff(data, filename=""):
    """Decide the real file kind from its first bytes (extension is only a tie-breaker)."""
    ext = os.path.splitext(filename.lower())[1].lstrip(".")
    h = data[:16]
    if data[:5] == b"%PDF-" or (h[:2] != b"PK" and b"%PDF-" in data[:1024]):       # (a ZIP may merely CONTAIN a stored PDF)
        return "pdf"
    if h[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if h[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if h[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if h[:2] == b"BM":
        return "bmp"
    if h[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if h[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"hevc", b"mif1", b"msf1", b"heif", b"avif"):
        return "heic"
    if h[:4] == b"PK\x03\x04":
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        except zipfile.BadZipFile:
            raise IngestError("UNREADABLE_CORRUPT", "The archive is damaged.")
        if any(n.startswith("word/") for n in names):
            return "docx"
        if any(n.startswith("xl/") for n in names):
            return "xlsx"
        if any(n.startswith("ppt/") for n in names):
            return "pptx"
        if "mimetype" in names:
            mt = zipfile.ZipFile(io.BytesIO(data)).read("mimetype")[:60]
            return {"text": "odt", "spreadsheet": "ods", "presentation": "odp"}.get(mt.decode("latin1").split(".")[-1].split("-")[-1], "odt") if b"opendocument" in mt else "zip"
        if ext in ("xps", "epub"):
            return ext
        return "zip"
    if h[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return {"xls": "xls", "ppt": "ppt"}.get(ext, "doc")
    if data[:5] == b"{\\rtf":
        return "rtf"
    head = data[:2048].lstrip().lower()
    if head.startswith((b"<!doctype html", b"<html", b"<?xml")) and b"<svg" not in head[:300]:
        return "html"
    if b"<svg" in head[:400]:
        return "svg"
    if re.match(rb"(received|return-path|from|mime-version|date|subject|message-id|delivered-to):", head):
        return "eml"
    if ext == "csv" or ext == "tsv":
        return "csv"
    if ext in ("md", "txt", "text", "log"):
        return "text"
    try:
        data[:4096].decode("utf-8")
        if b"\x00" not in data[:4096]:
            return "text"
    except UnicodeDecodeError:
        pass
    return "unknown"


# ------------------------------------------------------------------ converters (each returns a pymupdf PDF Document)
def _pdf_from_html(markup):
    story_doc = pymupdf.open("html", markup.encode("utf-8"))
    return pymupdf.open("pdf", story_doc.convert_to_pdf())


def _image_pdf(img_list):
    doc = pymupdf.open()
    for im in img_list[:MAX_PAGES]:
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "L"):
            bg = Image.new("RGB", im.size, "white")
            bg.paste(im.convert("RGBA"), mask=im.convert("RGBA").split()[-1])
            im = bg
        im = im.convert("RGB")
        if max(im.size) > MAX_IMAGE_SIDE:
            im.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=92)
        w, h = im.size
        page = doc.new_page(width=w * 72 / 150, height=h * 72 / 150)       # treat as 150 dpi
        page.insert_image(page.rect, stream=buf.getvalue())
    return doc


def _from_image(data):
    try:
        im = Image.open(io.BytesIO(data))
        frames = []
        for i in range(getattr(im, "n_frames", 1)):
            im.seek(i)
            frames.append(im.copy())
            if len(frames) >= MAX_PAGES:
                break
    except Exception as e:
        raise IngestError("UNREADABLE_CORRUPT", f"The image could not be opened: {type(e).__name__}.")
    return _image_pdf(frames)


def _table_html(title, rows):
    body = "".join("<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in r) + "</tr>" for r in rows if any(str(c).strip() for c in r))
    return f"<h3>{html.escape(title)}</h3><table border='1' cellspacing='0' cellpadding='3' style='font-size:9pt'>{body}</table>"


def _from_xlsx(data):
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    except Exception as e:
        raise IngestError("UNREADABLE_CORRUPT", f"The spreadsheet could not be opened: {type(e).__name__}.")
    parts = []
    for ws in list(wb.worksheets)[:6]:
        rows = []
        for r in ws.iter_rows(values_only=True):
            rows.append(["" if v is None else (f"{v:,.2f}" if isinstance(v, float) else v) for v in r])   # ints stay plain (phone / account numbers)
            if len(rows) > 400:
                break
        # drop empty trailing columns
        width = max((max((i for i, c in enumerate(r) if str(c).strip()), default=-1) for r in rows), default=-1) + 1
        parts.append(_table_html(ws.title, [r[:width] for r in rows]))
    return _pdf_from_html("<html><body>" + "".join(parts) + "</body></html>")


def _from_csv(data):
    text = data.decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:2000], delimiters=",;\t|") if text.strip() else csv.excel
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))[:400]
    return _pdf_from_html("<html><body>" + _table_html("", rows) + "</body></html>")


def _soffice(data, ext):
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    if not exe:
        raise IngestError("UNSUPPORTED_FILE", "Converting Word/PowerPoint files needs LibreOffice, which is not installed on this server.")
    d = tempfile.mkdtemp(prefix="ingest_")
    try:
        src = os.path.join(d, f"in.{ext}")
        open(src, "wb").write(data)
        profile = os.path.join(tempfile.gettempdir(), "ps1_lo_profile")
        r = subprocess.run([exe, f"-env:UserInstallation=file://{profile}", "--headless", "--convert-to", "pdf", "--outdir", d, src],
                           capture_output=True, text=True, timeout=120)
        out = os.path.join(d, "in.pdf")
        if not os.path.exists(out):
            raise IngestError("UNREADABLE_CORRUPT", "The document could not be converted to PDF (it may be damaged or password protected).")
        return pymupdf.open(out), d
    except subprocess.TimeoutExpired:
        raise IngestError("UNREADABLE_CORRUPT", "Converting the document took too long.")


def _from_docx(data):
    """Word without LibreOffice: paragraphs and tables, in document order, rendered through HTML."""
    import docx
    try:
        d = docx.Document(io.BytesIO(data))
    except Exception as e:
        raise IngestError("UNREADABLE_CORRUPT", f"The Word document could not be opened: {type(e).__name__}.")
    parts = []
    body = d.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            txt = "".join(t.text or "" for t in child.iter() if t.tag.rsplit("}", 1)[-1] == "t")
            if txt.strip():
                parts.append(f"<p>{html.escape(txt)}</p>")
        elif tag == "tbl":
            rows = []
            for tr in child.iter():
                if tr.tag.rsplit("}", 1)[-1] == "tr":
                    cells = [("".join(t.text or "" for t in tc.iter() if t.tag.rsplit("}", 1)[-1] == "t")) for tc in tr if tc.tag.rsplit("}", 1)[-1] == "tc"]
                    rows.append(cells)
            parts.append(_table_html("", rows))
    return _pdf_from_html("<html><body>" + "".join(parts) + "</body></html>")


def _from_eml(data, depth):
    msg = email.message_from_bytes(data, policy=email.policy.default)
    atts = []
    for part in msg.walk():
        fn = part.get_filename()
        if fn and not part.is_multipart():
            payload = part.get_payload(decode=True) or b""
            try:
                kind = sniff(payload, fn)
            except IngestError:
                continue
            if kind not in ("unknown", "zip", "eml", "text") or (kind == "text" and fn.lower().endswith((".csv", ".txt"))):
                atts.append((fn, payload, kind))
    notes = [f"E-mail from {msg.get('From', '?')}, subject '{msg.get('Subject', '')}'"]
    if atts:
        atts.sort(key=lambda a: (0 if re.search(r"invoice|bill|inv", a[0], re.I) else 1, 0 if a[2] == "pdf" else 1))
        fn, payload, kind = atts[0]
        notes.append(f"Using attachment '{fn}'" + (f" (the e-mail has {len(atts)} supported attachments; only this one is processed)" if len(atts) > 1 else ""))
        doc, n2, _ = convert_bytes(payload, fn, depth + 1)
        return doc, notes + n2, (["MULTIPLE_ATTACHMENTS"] if len(atts) > 1 else [])
    body = msg.get_body(preferencelist=("html", "plain"))
    if body is None:
        raise IngestError("UNSUPPORTED_FILE", "The e-mail has no attachment and no readable body.")
    content = body.get_content()
    notes.append("No attachment: using the e-mail body")
    markup = content if body.get_content_type() == "text/html" else f"<pre>{html.escape(content)}</pre>"
    hdr = f"<p><b>From:</b> {html.escape(str(msg.get('From', '')))}<br><b>Date:</b> {html.escape(str(msg.get('Date', '')))}<br><b>Subject:</b> {html.escape(str(msg.get('Subject', '')))}</p>"
    return _pdf_from_html("<html><body>" + hdr + markup + "</body></html>"), notes, []


def _from_zip(data, depth):
    z = zipfile.ZipFile(io.BytesIO(data))
    total = sum(i.file_size for i in z.infolist())
    if total > 200 * 1024 * 1024:
        raise IngestError("UNSUPPORTED_FILE", "The archive is too large when unpacked.")
    cands = []
    for i in z.infolist():
        if i.is_dir() or i.filename.startswith("__MACOSX") or os.path.basename(i.filename).startswith("."):
            continue
        payload = z.read(i)
        kind = sniff(payload, i.filename)
        if kind not in ("unknown", "zip"):
            cands.append((os.path.basename(i.filename), payload))
    if not cands:
        raise IngestError("UNSUPPORTED_FILE", f"No supported file inside the archive. Accepted: {ACCEPTED_TEXT}.")
    cands.sort(key=lambda c: (0 if re.search(r"invoice|bill|inv", c[0], re.I) else 1))
    doc, notes, fl = convert_bytes(cands[0][1], cands[0][0], depth + 1)
    return doc, [f"Using '{cands[0][0]}' from the archive" + (f" ({len(cands)} supported files inside; only this one is processed)" if len(cands) > 1 else "")] + notes, \
        (["MULTIPLE_FILES_IN_ARCHIVE"] if len(cands) > 1 else []) + fl


def convert_bytes(data, filename="", depth=0):
    """-> (pymupdf Document, notes, flags). Raises IngestError."""
    if depth > 2:
        raise IngestError("UNSUPPORTED_FILE", "Nested attachments are too deep.")
    kind = sniff(data, filename)
    if kind == "pdf":
        try:
            return pymupdf.open("pdf", data), [], []
        except Exception as e:
            raise IngestError("UNREADABLE_CORRUPT", f"PDF could not be opened: {e}")
    if kind in IMAGE_KINDS:
        return _from_image(data), [f"Converted {kind.upper()} image to a PDF page"], []
    if kind == "xlsx":
        return _from_xlsx(data), ["Converted Excel workbook to a PDF"], []
    if kind == "csv":
        return _from_csv(data), ["Converted CSV to a PDF table"], []
    if kind == "docx" and not (shutil.which("soffice") or shutil.which("libreoffice")):
        return _from_docx(data), ["Converted Word document to a PDF (text and tables)"], []
    if kind in OFFICE_KINDS:
        doc, d = _soffice(data, kind)
        out = pymupdf.open("pdf", doc.tobytes())
        shutil.rmtree(d, ignore_errors=True)
        return out, [f"Converted {kind.upper()} document to PDF with LibreOffice"], []
    if kind == "html":
        return _pdf_from_html(data.decode("utf-8", errors="replace")), ["Rendered HTML to a PDF"], []
    if kind == "text":
        txt = data.decode("utf-8", errors="replace")
        return _pdf_from_html(f"<html><body><pre style='font-family:monospace;font-size:7pt;white-space:pre-wrap'>{html.escape(txt)}</pre></body></html>"), ["Rendered text to a PDF"], []
    if kind in ("svg", "xps", "epub"):
        d = pymupdf.open(stream=data, filetype=kind)
        return pymupdf.open("pdf", d.convert_to_pdf()), [f"Converted {kind.upper()} to PDF"], []
    if kind == "eml":
        return _from_eml(data, depth)
    if kind == "zip":
        return _from_zip(data, depth)
    raise IngestError("UNSUPPORTED_FILE", f"This file type is not supported. Accepted: {ACCEPTED_TEXT}.")


def normalize(src_path, filename, pdf_dest):
    """Return dict(kind, pdf, notes, flags, converted). A PDF is used as it is (bytes, hash and text layer untouched);
    anything else is converted and written to pdf_dest. Raises IngestError."""
    data = open(src_path, "rb").read()
    kind = sniff(data, filename)
    if kind == "pdf":
        return dict(kind="pdf", pdf=src_path, notes=[], flags=[], converted=False)
    doc, notes, flags = convert_bytes(data, filename)
    if doc.page_count == 0:
        raise IngestError("UNREADABLE_CORRUPT", "The document has no pages.")
    if doc.page_count > MAX_PAGES:
        flags.append("PAGES_TRUNCATED")
        notes.append(f"Document has {doc.page_count} pages; only the first {MAX_PAGES} are read")
        doc.select(list(range(MAX_PAGES)))
    doc.save(pdf_dest, garbage=3, deflate=True)
    return dict(kind=kind, pdf=pdf_dest, notes=notes, flags=flags, converted=True)


def combine(pdf_paths, out_pdf):
    """Join several already-normalised PDFs into one document (pages in the order given)."""
    out = pymupdf.open()
    for p in pdf_paths:
        out.insert_pdf(pymupdf.open(p))
    if out.page_count > MAX_PAGES:
        out.select(list(range(MAX_PAGES)))
    out.save(out_pdf, garbage=3, deflate=True)
