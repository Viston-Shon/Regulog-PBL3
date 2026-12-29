"""
Shared PDF text helpers used by scraper.py (bulk scraping / repair) and
search.py (on-demand re-extraction when the RAG assistant meets a document
whose stored text is empty or a placeholder).
"""
import io
import os
import re
import time
import logging

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

log = logging.getLogger("pdf_text")

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.5'
}

# Anything shorter than this is treated as "no real text".
MIN_REAL_CHARS = 300

# Phrases that older scraper versions stored when extraction failed.
PLACEHOLDER_MARKERS = (
    "scanned pdf document",
    "scanned official regulatory pdf",
    "standard text extracted",
    "official government regulation document",
    "published guideline regarding",
    "no content available",
    "full text content not available",
)


def is_placeholder_content(text):
    """True when `text` is empty, very short, or one of the fake fallback strings."""
    t = re.sub(r"\s+", " ", text or "").strip().lower()
    if len(t) < MIN_REAL_CHARS:
        return True
    return len(t) < 600 and any(m in t for m in PLACEHOLDER_MARKERS)


def _ocr_page(page):
    import pymupdf
    import pytesseract
    from PIL import Image

    cmd = os.getenv("TESSERACT_CMD")  # e.g. C:\Program Files\Tesseract-OCR\tesseract.exe
    if cmd:
        pytesseract.pytesseract.tesseract_cmd = cmd

    pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2))  # ~144 dpi: better OCR accuracy
    img = Image.open(io.BytesIO(pix.tobytes("png")))
    return pytesseract.image_to_string(img)


def extract_text_from_pdf(pdf_url, max_ocr_pages=None):
    """
    Download a PDF and return its text. Pages without a text layer are OCR'd
    one by one (up to `max_ocr_pages`). Returns "" on failure - it never
    returns made-up placeholder text.
    """
    if max_ocr_pages is None:
        max_ocr_pages = int(os.getenv("OCR_MAX_PAGES", "30"))

    try:
        import pymupdf
        resp = requests.get(pdf_url, headers=HEADERS, verify=False, timeout=30)
        if resp.status_code != 200:
            log.warning("PDF download failed (%s): %s", resp.status_code, pdf_url)
            return ""
        pdf = pymupdf.open(stream=resp.content, filetype="pdf")
    except Exception as e:
        log.warning("Could not open PDF %s: %s", pdf_url, e)
        return ""

    parts, ocr_used, ocr_ok = [], 0, True
    for page in pdf:
        text = page.get_text() or ""
        if len(text.strip()) < 40 and ocr_ok and ocr_used < max_ocr_pages:
            ocr_used += 1
            try:
                text = _ocr_page(page)
            except Exception as e:
                ocr_ok = False
                log.warning("OCR unavailable (is Tesseract installed? set TESSERACT_CMD): %s", e)
                text = ""
        parts.append(text)

    return re.sub(r"[ \t]+", " ", "\n".join(parts)).strip()


def generate_better_summary(text):
    if not text:
        return "No content available."
    paragraphs = [p.strip() for p in text.split('\n') if len(p.strip()) > 60]
    if paragraphs:
        summary_text = " ".join(paragraphs[:2])
        return summary_text[:400] + "..." if len(summary_text) > 400 else summary_text
    return text[:400].replace('\n', ' ') + "..."


def refresh_document_text(collection, doc, force=False, cooldown=3600, max_ocr_pages=None):
    """
    Re-extract text for a document whose stored content is unusable and save it
    to MongoDB. Returns the new text, or "" if the PDF is still unreadable.
    A failed attempt is remembered for `cooldown` seconds so a slow OCR run is
    not repeated on every question (use force=True to ignore the cooldown).
    """
    pdf_url = doc.get("pdf_url")
    if not pdf_url:
        return ""

    last_attempt = doc.get("extract_attempted_at") or 0
    if not force and time.time() - last_attempt < cooldown:
        return ""

    text = extract_text_from_pdf(pdf_url, max_ocr_pages=max_ocr_pages)
    now = time.time()

    if is_placeholder_content(text):
        collection.update_one(
            {"pdf_url": pdf_url},
            {"$set": {"content_status": "unreadable", "extract_attempted_at": now}},
        )
        return ""

    collection.update_one(
        {"pdf_url": pdf_url},
        {"$set": {
            "content": text,
            "summary": generate_better_summary(text),
            "content_status": "ok",
            "extract_attempted_at": now,
        }},
    )
    return text
