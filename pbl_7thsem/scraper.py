import sys
import re
import time
import datetime
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin
import urllib3

from config import get_db_collection
from pdf_text import (
    HEADERS,
    is_placeholder_content,
    extract_text_from_pdf,
    generate_better_summary,
    refresh_document_text,
)

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# On normal startup, a document that already failed extraction is retried at most once a week.
# `python scraper.py --repair` ignores this and retries everything immediately.
RETRY_COOLDOWN_SECS = 7 * 24 * 3600

TARGET_PAGES = [
    {"url": "https://cpcb.nic.in/plastic-waste-rules/", "authority": "CPCB", "category": "Plastic"},
    {"url": "https://cpcb.nic.in/hazardous-waste-management-rules/", "authority": "CPCB", "category": "Hazardous"},
    {"url": "https://cpcb.nic.in/e-waste-management-rules/", "authority": "CPCB", "category": "E-Waste"},
    {"url": "https://cpcb.nic.in/battery-waste-management-rules/", "authority": "CPCB", "category": "Battery"},
    {"url": "https://cpcb.nic.in/solid-waste-management-rules/", "authority": "CPCB", "category": "Solid"},
    {"url": "https://moef.gov.in/en/rules-and-regulations/", "authority": "MoEFCC", "category": "General"},
    {"url": "https://moef.gov.in/guidelinesnotifications", "authority": "MoEFCC", "category": "Hazardous"},
    {"url": "https://kspcb.karnataka.gov.in/plastic-waste", "authority": "KSPCB", "category": "Plastic"},
    {"url": "https://kspcb.karnataka.gov.in/hazardous-waste", "authority": "KSPCB", "category": "Hazardous"}
]


def clean_to_english(text):
    if not text:
        return "Official Government Regulation Document"
    if re.search(r'[\u0900-\u097F]', text):
        return "Official Government Regulatory Notification & Compliance Guidelines"
    return text


def determine_metadata(title, href, current_category):
    combined = f"{title.lower()} {href.lower()}"

    if "amend" in combined: doc_type = "Amendment"
    elif "notif" in combined: doc_type = "Notification"
    elif "circular" in combined or "guideline" in combined or "sop" in combined: doc_type = "Circular"
    elif "rule" in combined: doc_type = "Rules"
    else: doc_type = "Document"

    category = current_category
    if "plastic" in combined: category = "Plastic"
    elif "hazard" in combined: category = "Hazardous"
    elif "e-waste" in combined or "electronic" in combined: category = "E-Waste"
    elif "battery" in combined: category = "Battery"
    elif "solid" in combined: category = "Solid"
    elif "bio-medical" in combined: category = "Bio-Medical"

    year_match = re.search(r'\b(19\d{2}|20\d{2})\b', combined)
    year = year_match.group(1) if year_match else str(datetime.date.today().year)

    return category, doc_type, year


def scrape_portal_page(target):
    collection = get_db_collection()
    new_docs_added = []
    try:
        response = requests.get(target["url"], headers=HEADERS, verify=False, timeout=12)
        if response.status_code != 200:
            return []

        soup = BeautifulSoup(response.text, 'html.parser')
        pdf_tags = soup.find_all('a', href=re.compile(r'\.pdf', re.IGNORECASE))

        for link in pdf_tags:
            href = link.get('href')
            if not href:
                continue

            raw_title = link.text.strip() or link.parent.text.strip() or "Official Regulation"
            title = clean_to_english(raw_title)
            if len(title) < 5:
                title = f"Official {target['authority']} Regulation Document"

            pdf_link = urljoin(target["url"], href)

            existing = collection.find_one({"pdf_url": pdf_link})
            if existing:
                # Already stored. If its text is empty/a placeholder, try to repair it.
                if is_placeholder_content(existing.get("content")):
                    print(f"🔧 Re-extracting text: {existing.get('title', pdf_link)[:50]}...")
                    refresh_document_text(collection, existing, cooldown=RETRY_COOLDOWN_SECS)
                continue

            category, doc_type, year = determine_metadata(title, href, target["category"])

            print(f"➕ New Document Found [{target['authority']} | {category}]: {title[:45]}...")
            content_text = extract_text_from_pdf(pdf_link)
            readable = not is_placeholder_content(content_text)

            new_doc = {
                "title": title,
                "authority": target["authority"],
                "category": category,
                "doc_type": doc_type,
                "publication_date": f"{year}-01-01",
                "summary": generate_better_summary(content_text) if readable
                           else f"{doc_type} on {category} waste published by {target['authority']}. "
                                f"Text could not be extracted automatically - open the PDF to read it.",
                "content": content_text if readable else "",   # never store fake filler text
                "content_status": "ok" if readable else "unreadable",
                "extract_attempted_at": time.time(),
                "pdf_url": pdf_link
            }

            collection.update_one({"pdf_url": pdf_link}, {"$set": new_doc}, upsert=True)
            new_docs_added.append(new_doc)

        return new_docs_added
    except Exception:
        return []


def repair_all():
    """Re-extract text for every stored document whose content is empty or a placeholder."""
    collection = get_db_collection()
    bad = [d for d in collection.find({}, {"_id": 0}) if is_placeholder_content(d.get("content"))]
    print(f"🔧 {len(bad)} document(s) have missing/placeholder text. Re-extracting...\n")

    fixed = 0
    for i, doc in enumerate(bad, 1):
        print(f"[{i}/{len(bad)}] {doc.get('authority', '')} | {doc.get('title', '')[:60]}")
        text = refresh_document_text(collection, doc, force=True)
        if text:
            fixed += 1
            print(f"    ✅ extracted {len(text):,} characters")
        else:
            print("    ❌ still unreadable (check Tesseract install / TESSERACT_CMD, or the PDF link)")

    print(f"\n✅ Repair complete: {fixed} fixed, {len(bad) - fixed} still unreadable.")


if __name__ == "__main__":
    if "--repair" in sys.argv:
        repair_all()
        sys.exit(0)

    print("🚀 Starting Incremental Official Portal Scraper (MoEFCC, CPCB, KSPCB)...")
    total_new = 0

    for page in TARGET_PAGES:
        added = scrape_portal_page(page)
        total_new += len(added)

    collection = get_db_collection()
    total_count = collection.count_documents({})
    print(f"\n✅ Scraper Sync Complete. {total_new} new documents added. Total indexed: {total_count} documents.")