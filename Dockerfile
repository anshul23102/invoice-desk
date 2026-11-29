# Invoice Desk: hosted image. Linux OCR is Tesseract (Apple Vision only exists on a Mac).
FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-osd fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
# Optional: legacy Word (.doc), PowerPoint and OpenOffice files need LibreOffice (adds ~400 MB). Build with --build-arg WITH_OFFICE=1.
ARG WITH_OFFICE=0
RUN if [ "$WITH_OFFICE" = "1" ]; then apt-get update && apt-get install -y --no-install-recommends libreoffice-writer libreoffice-calc libreoffice-impress \
    && rm -rf /var/lib/apt/lists/*; fi
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY data ./data
COPY invoices ./invoices
COPY ground_truth.json ./
ENV PS1_DB=/tmp/ps1.db PS1_UPLOADS=/tmp/uploads PS1_OCR=tesseract PS1_RATE_PER_MIN=15 PYTHONUNBUFFERED=1
# Free hosts give a fraction of one CPU; Tesseract's OpenMP threads would busy-wait on it and a page could take minutes.
ENV OMP_THREAD_LIMIT=1 OMP_WAIT_POLICY=PASSIVE
# A free host wakes with an empty disk: preload recorded example runs (rule reader only) so the dashboard is never blank.
ENV PS1_SEED_HISTORY=1
EXPOSE 8080
# Single worker on purpose: the PO ledger is one SQLite file and the commit step relies on its write lock.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
