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
```

## Prerequisites

- **Python 3.10+** (with `venv`)
- **Node.js** (20.19 – 24.x) for running local **n8n**
- **MongoDB Atlas** cluster (`compliance_db` database, `regulations` collection)
- **Google Cloud Console** OAuth 2.0 credentials (Client ID & Client Secret)
- **Google AI Studio** Gemini API key (free tier supported)

## Setup Instructions

### 1. Clone the Repository & Install Python Dependencies

```powershell
git clone [https://github.com/Viston-Shon/Regulog-PBL3.git](https://github.com/Viston-Shon/Regulog-PBL3.git)
cd Regulog-PBL3
python -m venv .venv
.venv\Scripts\activate
pip install -r pbl_7thsem\requirements.txt
```

### 2. Configure Environment Variables

Copy `.env.example` to `pbl_7thsem/.env` and fill in your credentials (never commit `.env` to Git):

```env
MONGO_URI=mongodb+srv://<username>:<password>@<cluster-host>/?retryWrites=true&w=majority
DB_NAME=compliance_db
COLLECTION_NAME=regulations
GOOGLE_CLIENT_ID=your_google_client_id
GOOGLE_CLIENT_SECRET=your_google_client_secret
N8N_WEBHOOK_URL=http://localhost:5678/webhook/regulog-rag
```

### 3. Sync Regulations to MongoDB Atlas

```powershell
cd pbl_7thsem
python scraper.py
```

### 4. Configure & Start n8n (RAG Workflow)

Install n8n globally once so future startups are fast (instead of `npx n8n` every time):

```powershell
npm install -g n8n --legacy-peer-deps
```

Start n8n:

```powershell
n8n
```

Open `http://localhost:5678` and ensure your **Regulog RAG Assistant** workflow is built with:
1. **Webhook** (`POST`, path `regulog-rag`, Respond: `Using 'Respond to Webhook' Node`)
2. **MongoDB (`Find documents`)** with Query expression:
   ```javascript
   ={{ $json.body.doc_id ? JSON.stringify({ "pdf_url": $json.body.doc_id }) : "{}" }}
   ```
3. **Code in JavaScript** (*Run Once for All Items*) to format context and sources from the webhook query and retrieved MongoDB documents.
4. **AI Agent** connected to **Google Gemini Chat Model** (using an active Gemini Flash model).
5. **Respond to Webhook** (*Respond With*: `JSON`, *Expression* mode):
   ```javascript
   ={{
     {
       "answer": $json.output || "No answer generated.",
       "sources": $('Code in JavaScript').first().json.sources || []
     }
   }}
   ```

Save and toggle the workflow **Active** (Published).

## Running the Project

Keep **two terminals** open while using Regulog:

**Terminal 1 — n8n RAG Service**
```powershell
n8n
```
*(Runs on `http://localhost:5678`)*

**Terminal 2 — Flask Web App**
```powershell
cd Regulog-PBL3
.venv\Scripts\activate
cd pbl_7thsem
python app.py
```
*(Open `http://127.0.0.1:5000` in your browser)*

## Troubleshooting

- **Test the n8n webhook directly (PowerShell):**
  ```powershell
  Invoke-RestMethod -Uri "http://localhost:5678/webhook/regulog-rag" -Method Post -ContentType "application/json" -Body '{"query": "tell me about the rules", "doc_id": null}'
  ```
- **Empty response / fallback to local BM25:** Confirm the n8n workflow is **Active**, `N8N_WEBHOOK_URL` uses `/webhook/` (not `/webhook-test/`), the Webhook node is set to **Using 'Respond to Webhook' Node**, and check the **Executions** tab in n8n for any node errors.
