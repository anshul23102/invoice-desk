"""Document triage, native text extraction and OCR. Produces 'pages': lists of text lines per page.

Routing is per PAGE (and verified per field later): a page can have a clean text layer, be an image, or - worst case - an
image with a stale text layer that disagrees with what is printed.
"""
import hashlib
import json
import os
import subprocess
import tempfile

import pymupdf

from . import config


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def triage(path):
    """Cheap checks before any reading. Returns dict(ok, code, message, pages, n_pages)."""
    raw = open(path, "rb").read()
    out = dict(ok=False, code=None, message=None, n_pages=0)
    if not raw.startswith(b"%PDF-"):
        return {**out, "code": "UNSUPPORTED_FILE", "message": "File is not a PDF (wrong file signature)."}
    try:
        doc = pymupdf.open(path)
    except Exception as e:
        return {**out, "code": "UNREADABLE_CORRUPT", "message": f"PDF could not be opened: {e}"}
    if doc.needs_pass:
        return {**out, "code": "UNREADABLE_ENCRYPTED", "message": "PDF is password protected."}
    tail = raw[-1100:]
    truncated = b"%%EOF" not in tail                 # a complete PDF ends with %%EOF; a cut-off download does not
    if doc.page_count == 0 or (doc.is_repaired and truncated):
        return {**out, "code": "UNREADABLE_CORRUPT",
                "message": "PDF structure is damaged or truncated; pages may be missing (for example the totals page)."}
    out.update(ok=True, n_pages=doc.page_count)
    return out


def _lines_from_words(words, y_tol=3.0, gap=11.0):
    """words: (x0,y0,x1,y1,text). Rebuild reading-order lines; wide gaps become 3 spaces so columns stay separable."""
    words = sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    rows, cur, cy = [], [], None
    for w in words:
        yc = (w[1] + w[3]) / 2
        if cy is None or abs(yc - cy) <= y_tol:
            cur.append(w)
            cy = yc if cy is None else (cy + yc) / 2
        else:
            rows.append(cur)
            cur, cy = [w], yc
    if cur:
        rows.append(cur)
    lines = []
    for r in rows:
        r.sort(key=lambda w: w[0])
        s, prev = "", None
        for w in r:
            s += (("   " if w[0] - prev > gap else " ") if prev is not None else "") + w[4]
            prev = w[2]
        lines.append(s)
    return lines


def _lines_from_boxes(words, gap=22.0):
    """OCR boxes (x0,y0,x1,y1,text): group by vertical OVERLAP (not centre distance), so a label and its value stay on
    one row even when the glyph for the rupee sign makes one box taller than the other."""
    rows = []
    for w in sorted(words, key=lambda w: (w[1] + w[3]) / 2):
        yc, h = (w[1] + w[3]) / 2, max(w[3] - w[1], 1e-6)
        for r in rows:
            if abs(yc - r["yc"]) <= 0.55 * min(h, r["h"]):   # same text row: centres nearly coincide
                r["w"].append(w)
                n = len(r["w"])
                r["yc"] = (r["yc"] * (n - 1) + yc) / n
                r["h"] = min(r["h"], h)
                break
        else:
            rows.append(dict(yc=yc, h=h, w=[w]))
    rows.sort(key=lambda r: r["yc"])
    out = []
    for r in rows:
        ws = sorted(r["w"], key=lambda w: w[0])
        s, prev = "", None
        for w in ws:
            s += (("   " if w[0] - prev > gap else " ") if prev is not None else "") + w[4]
            prev = w[2]
        out.append(s)
    return out


def native_pages(path):
    doc = pymupdf.open(path)
    pages = []
    for p in doc:
        words = [(w[0], w[1], w[2], w[3], w[4]) for w in p.get_text("words")]
        lines = _lines_from_words(words)
        img_area = 0.0
        for info in p.get_image_info():
            b = info["bbox"]
            img_area += max(0, b[2] - b[0]) * max(0, b[3] - b[1])
        cover = img_area / (p.rect.width * p.rect.height)
        pages.append(dict(page=p.number + 1, lines=lines, chars=sum(len(l) for l in lines),
                          image_coverage=round(cover, 2), source="native"))
    return pages


def render_png(path, page_no, dpi=200, rotate=0):
    doc = pymupdf.open(path)
    pg = doc[page_no - 1]
    if rotate:
        pg.set_rotation((pg.rotation + rotate) % 360)
    pix = pg.get_pixmap(dpi=dpi)
    f = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    pix.save(f.name)
    return f.name


# Cyrillic / Greek letters OCR emits for Latin ones inside codes like GSTIN or invoice numbers
_HOMOGLYPHS = str.maketrans({"А": "A", "В": "B", "С": "C", "Е": "E", "Н": "H", "К": "K", "М": "M", "О": "O", "Р": "P", "Т": "T", "Х": "X", "І": "I", "Ѕ": "S",
                             "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "Α": "A", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I", "Κ": "K",
                             "Μ": "M", "Ν": "N", "Ο": "O", "Ρ": "P", "Τ": "T", "Χ": "X"})


def ocr_engine():
    """'apple-vision' on a Mac with the compiled helper, otherwise 'tesseract' (Linux hosting), otherwise None. PS1_OCR forces one."""
    import platform
    import shutil
    want = os.environ.get("PS1_OCR")
    if want == "tesseract":
        return "tesseract" if shutil.which("tesseract") else None
    if want == "apple-vision" or (not want and platform.system() == "Darwin" and os.path.exists(config.OCR_BIN)):
        return "apple-vision" if os.path.exists(config.OCR_BIN) else None
    return "tesseract" if shutil.which("tesseract") else None


def _tesseract(png):
    """Tesseract (open source, runs anywhere). TSV output gives every word with its box; rebuild lines exactly as for Apple Vision."""
    from PIL import Image
    w, h = Image.open(png).size
    r = subprocess.run(["tesseract", png, "stdout", "-l", "eng", "--psm", os.environ.get("PS1_TESS_PSM", "4"), "tsv"], capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        raise RuntimeError(f"Tesseract failed: {r.stderr.strip()[:200]}")
    words, confs = [], []
    for ln in r.stdout.splitlines()[1:]:
        c = ln.split("\t")
        if len(c) < 12 or c[0] != "5" or not c[11].strip():
            continue
        conf = float(c[10])
        if conf < 0:
            continue
        x, y, bw, bh = (int(c[6]), int(c[7]), int(c[8]), int(c[9]))
        words.append((x / w * 1000, y / h * 1000, (x + bw) / w * 1000, (y + bh) / h * 1000, c[11].translate(_HOMOGLYPHS)))
        confs.append(conf / 100)
    lines = _lines_from_boxes(words, gap=18.0)
    return lines, round(min(confs or [1.0]), 2), len(words)


def ocr_png(png):
    """OCR one page image. Returns (lines, min_confidence, n_boxes). Apple Vision on a Mac, Tesseract elsewhere."""
    eng = ocr_engine()
    if eng == "tesseract":
        return _tesseract(png)
    if eng is None:
        raise RuntimeError("No OCR engine available: install Tesseract (apt-get install tesseract-ocr) or build app/ocr/vision_ocr.swift on a Mac")
    import time
    r = None
    for attempt, env_cpu in enumerate((False, False, True, True)):        # the on-device engine can fault transiently: retry, then CPU-only
        env = dict(os.environ, VISION_CPU="1") if env_cpu else os.environ
        r = subprocess.run([config.OCR_BIN, png], capture_output=True, text=True, timeout=120, env=env)
        if r.returncode == 0:
            break
        time.sleep(1.0 * (attempt + 1))
    if r.returncode != 0:
        raise RuntimeError(f"OCR failed: {r.stderr.strip()[:200]}")
    obs = json.loads(r.stdout or "[]")
    for o in obs:
        o["text"] = o["text"].translate(_HOMOGLYPHS)
    words = []
    for o in obs:   # normalised coords, y origin bottom -> convert to top-origin in 0..1000 units
        words.append((o["x"] * 1000, (1 - o["y"] - o["h"]) * 1000, (o["x"] + o["w"]) * 1000, (1 - o["y"]) * 1000, o["text"]))
    lines = _lines_from_boxes(words, gap=22.0)
    conf = min([o["conf"] for o in obs] or [1.0])
    return lines, round(float(conf), 2), len(obs)


def ocr_page(path, page_no, rotate=0):
    png = render_png(path, page_no, rotate=rotate, dpi=int(os.environ.get("PS1_TESS_DPI", "300")) if ocr_engine() == "tesseract" else 200)
    try:
        lines, conf, n = ocr_png(png)
    finally:
        try:
            os.remove(png)
        except OSError:
            pass
    return dict(page=page_no, lines=lines, chars=sum(len(l) for l in lines), source="ocr", min_confidence=conf)


def layer_agreement(native_lines, ocr_lines):
    """Share of the words OCR sees on the page that the embedded text layer also contains. A clean digital PDF scores ~1.0;
    the junk text layer that scanner apps embed scores far lower, and must not be trusted over the pixels."""
    import re as _re
    tok = lambda ls: set(_re.findall(r"[a-z0-9]{3,}", " ".join(ls).lower()))
    o = tok(ocr_lines)
    return round(len(tok(native_lines) & o) / len(o), 2) if o else 1.0


def rotated_copy(path, rotations, out_path):
    """Copy of the PDF with the given pages turned upright, so every later stage (OCR, model, viewer) sees them correctly."""
    doc = pymupdf.open(path)
    for pg, deg in rotations.items():
        p = doc[pg - 1]
        p.set_rotation((p.rotation + deg) % 360)
    doc.save(out_path, garbage=3, deflate=True)
    return out_path


def osd_rotation(path, page_no):
    """Tesseract's own orientation detection: degrees (clockwise) to turn the page so the text is upright, or 0."""
    import re
    png = render_png(path, page_no, dpi=150)
    try:
        r = subprocess.run(["tesseract", png, "stdout", "--psm", "0"], capture_output=True, text=True, timeout=120)
    finally:
        try:
            os.remove(png)
        except OSError:
            pass
    m = re.search(r"Rotate:\s*(\d+)", r.stdout or "")
    conf = re.search(r"Orientation confidence:\s*([\d.]+)", r.stdout or "")
    return int(m.group(1)) if m and conf and float(conf.group(1)) >= 1.5 else 0
