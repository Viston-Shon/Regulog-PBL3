# Regulog – Regulation Search

Regulog is a compliance and regulation search platform that aggregates scattered industrial waste management notifications (MoEFCC, CPCB, KSPCB) from government portals and scanned PDFs into a searchable knowledge base. It combines **MongoDB Atlas**, **BM25 keyword ranking**, **Google OAuth**, and an **n8n-orchestrated RAG AI assistant** powered by Gemini to deliver document-grounded answers, summaries, and source links.

## Features

- **Automated Scraping & OCR Pipeline (`scraper.py`):** Scrapes regulatory portals, extracts text from digital and scanned PDFs (via OCR), and indexes documents in MongoDB Atlas (`compliance_db` / `regulations`).
- **Hybrid Search & RAG AI Assistant (`search.py`):**
  - Sends user queries (global or document-specific) to an active **n8n webhook** (`Webhook` → `MongoDB Atlas` → `Code` context formatter → `Gemini AI Agent` → `Respond to Webhook`).
  - Automatically falls back to local **BM25 search** if the n8n service is unreachable.
- **Bilingual PDF Support:** Gemini natively interprets mixed Hindi/English Gazette notifications alongside English queries.
- **Google OAuth Authentication (`app.py`):** Session-based user login and gated AI assistant access via Flask + Authlib.

## Project Structure

```text
Regulog-PBL3/
├── .gitignore              # Blocks .env, .venv/, __pycache__/, and OS/editor files
├── .env.example            # Safe placeholder environment variables
├── README.md
└── pbl_7thsem/
    ├── .env                # Local secrets (ignored by Git)
    ├── app.py              # Flask routes, Google OAuth, sessions, REST API endpoints
    ├── config.py           # Loads environment variables and DB/webhook config
    ├── scraper.py          # Web scraper, PDF/OCR extraction, MongoDB Atlas sync
    ├── search.py           # n8n webhook client with local BM25 fallback
    ├── requirements.txt    # Python dependencies
    ├── templates/          # Jinja2 HTML views
    └── static/             # CSS, JS, and static assets
