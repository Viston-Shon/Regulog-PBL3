import os
import re
import html
import difflib
import logging
import requests
import nltk
from nltk.stem import PorterStemmer
from rank_bm25 import BM25Okapi
from config import get_db_collection
from pdf_text import is_placeholder_content, refresh_document_text

log = logging.getLogger("rag")

try:
    nltk.data.find('tokenizers/punkt')
except (LookupError, OSError):
    nltk.download('punkt', quiet=True)

try:
    nltk.data.find('tokenizers/punkt_tab')
except (LookupError, OSError):
    nltk.download('punkt_tab', quiet=True)


def tokenize(text):
    return re.findall(r'\w+', str(text).lower())


def evaluate_boolean_condition(doc_text, query):
    query = query.strip()
    if not any(op in query for op in [" AND ", " OR ", " NOT "]):
        return True

    doc_text = doc_text.lower()

    if " NOT " in query:
        main_part, not_part = query.split(" NOT ", 1)
        not_terms = tokenize(not_part)
        if any(term in doc_text for term in not_terms):
            return False
        query = main_part

    if " OR " in query:
        or_clauses = query.split(" OR ")
        return any(evaluate_boolean_condition(doc_text, clause) for clause in or_clauses)

    if " AND " in query:
        and_terms = query.split(" AND ")
        return all(evaluate_boolean_condition(doc_text, term) for term in and_terms)

    terms = tokenize(query)
    return all(term in doc_text for term in terms)


def get_latest_regulations():
    collection = get_db_collection()
    return list(collection.find({}, {"_id": 0}).sort("publication_date", -1).limit(5))


def search_regulations(query="", authority="", category="", doc_type="", year=""):
    collection = get_db_collection()

    filter_query = {}
    if authority and authority != "All":
        filter_query["authority"] = authority
    if category and category != "All":
        filter_query["category"] = category
    if doc_type and doc_type != "All":
        filter_query["doc_type"] = doc_type
    if year and year != "All":
        filter_query["publication_date"] = {"$regex": f"^{year}"}

    documents = list(collection.find(filter_query, {"_id": 0}))
    if not documents:
        return []

    for idx, doc in enumerate(documents):
        if "id" not in doc:
            doc["id"] = f"#REG-10{idx+1}"

    if not query.strip():
        return sorted(documents, key=lambda x: x.get("publication_date", ""), reverse=True)

    boolean_filtered_docs = []
    for doc in documents:
        full_doc_text = (
            f"{doc.get('title','')} {doc.get('summary','')} "
            f"{doc.get('content','')} {doc.get('category','')} {doc.get('authority','')}"
        )
        if evaluate_boolean_condition(full_doc_text, query):
            boolean_filtered_docs.append(doc)

    if not boolean_filtered_docs:
        return []

    corpus = [
        tokenize(
            f"{doc.get('title','')} {doc.get('summary','')} "
            f"{doc.get('content','')} {doc.get('category','')} {doc.get('authority','')}"
        )
        for doc in boolean_filtered_docs
    ]

    bm25 = BM25Okapi(corpus)
    clean_query_tokens = [t for t in tokenize(query) if t.upper() not in ["AND", "OR", "NOT"]]

    if not clean_query_tokens:
        return boolean_filtered_docs

    doc_scores = bm25.get_scores(clean_query_tokens)

    scored_docs = []
    for doc, score in zip(boolean_filtered_docs, doc_scores):
        if score > 0:
            doc_copy = doc.copy()
            doc_copy["relevance_score"] = round(float(score), 2)
            scored_docs.append(doc_copy)

    scored_docs.sort(key=lambda x: x.get("relevance_score", 0), reverse=True)
    return scored_docs


# ---------------------------------------------------------------------------
# Local BM25 Fallback + n8n Webhook RAG Integration
# ---------------------------------------------------------------------------
_stemmer = PorterStemmer()

STOPWORDS = {
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "is", "are", "was", "were",
    "be", "been", "this", "that", "these", "those", "it", "its", "as", "at", "by", "from", "what",
    "which", "who", "whom", "how", "do", "does", "did", "can", "could", "should", "would", "will",
    "i", "me", "my", "we", "you", "your", "about", "tell", "please", "any", "there", "their",
    "document", "regulation", "regulations", "rules", "rule",
}

_RAW_SYNONYMS = {
    "penalty": ["fine", "punishment", "offence", "offense", "violation", "prosecution", "imprisonment", "liable", "compensation"],
    "violate": ["contravention", "breach", "non-compliance", "noncompliance", "offence"],
    "license": ["licence", "authorisation", "authorization", "permit", "consent", "registration"],
    "dispose": ["disposal", "treatment", "landfill", "incineration"],
    "store": ["storage", "stored", "packaging", "labelling", "labeling"],
    "deadline": ["date", "timeline", "within", "period"],
    "responsibility": ["obligation", "duty", "responsible", "producer", "generator"],
}
SYNONYMS = {
    _stemmer.stem(k): [_stemmer.stem(v) for v in vals] for k, vals in _RAW_SYNONYMS.items()
}


def _stems(text):
    return [_stemmer.stem(t) for t in tokenize(text) if t not in STOPWORDS and len(t) > 1]


def _make_chunks(words, size, overlap):
    if not words:
        return []
    if len(words) <= size:
        return [" ".join(words)]
    step = max(1, size - overlap)
    starts = list(range(0, len(words) - size + 1, step))
    chunks = [" ".join(words[i:i + size]) for i in starts]
    if starts[-1] + size < len(words):
        chunks.append(" ".join(words[-size:]))
    return chunks


def _expand_query(query, vocab):
    vocab_list = None
    fixed = []
    for t in tokenize(query):
        if t in STOPWORDS:
            continue
        if t in vocab or len(t) < 4 or t.isdigit():
            fixed.append(t)
            continue
        if vocab_list is None:
            vocab_list = list(vocab)
        match = difflib.get_close_matches(t, vocab_list, n=1, cutoff=0.8)
        fixed.append(match[0] if match else t)

    stems = [_stemmer.stem(t) for t in fixed]
    extra = [s for st in stems for s in SYNONYMS.get(st, [])]
    return stems + extra


def select_chunks(text, query, chunk_size=120, overlap=30, top_k=3):
    words = re.sub(r"\s+", " ", text or "").split()
    chunks = _make_chunks(words, chunk_size, overlap)
    if not chunks:
        return [], False

    tokenized = [_stems(c) for c in chunks]
    q_stems = _expand_query(query, set(tokenize(text)))

    picked, matched = [], False
    if q_stems and any(tokenized):
        scores = BM25Okapi(tokenized).get_scores(q_stems)
        ranked = sorted(range(len(chunks)), key=lambda i: scores[i], reverse=True)
        picked = [i for i in ranked if scores[i] > 0][:top_k]
        matched = bool(picked)

    if not picked:
        n = min(top_k, len(chunks))
        picked = sorted({round(i * (len(chunks) - 1) / max(1, n - 1)) for i in range(n)})

    return [chunks[i] for i in sorted(picked)], matched


def format_answer_html(text):
    safe = html.escape(text.strip())
    safe = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", safe)
    out, in_list = [], False
    for line in safe.split("\n"):
        m = re.match(r"^\s*(?:[-*\u2022]|\d+[.)])\s+(.*)", line)
        if m:
            if not in_list:
                out.append("<ul class='list-disc pl-4 mt-1 space-y-1'>")
                in_list = True
            out.append(f"<li>{m.group(1)}</li>")
        else:
            if in_list:
                out.append("</ul>")
                in_list = False
            if line.strip():
                out.append(f"<p class='mb-1'>{line}</p>")
    if in_list:
        out.append("</ul>")
    return "".join(out)


def _query_n8n_agent(user_query, doc_id=None):
    webhook_url = os.getenv("N8N_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return None
    try:
        resp = requests.post(
            webhook_url,
            json={"query": user_query, "doc_id": doc_id},
            timeout=45,
        )
        if resp.status_code == 200:
            data = resp.json()
            raw_answer = data.get("answer") or data.get("output")
            if raw_answer:
                return {
                    "answer": format_answer_html(raw_answer),
                    "sources": data.get("sources", []),
                }
    except Exception as e:
        log.warning("n8n webhook unreachable, falling back to local RAG: %s", e)
    return None


def generate_rag_response(user_query, doc_id=None):
    collection = get_db_collection()

    # Ensure scanned/empty docs get repaired in MongoDB before n8n or local search reads them
    doc = None
    if doc_id:
        doc = collection.find_one({"pdf_url": doc_id}, {"_id": 0})
        if doc and is_placeholder_content(doc.get("content", "")):
            repaired = refresh_document_text(collection, doc, cooldown=3600, max_ocr_pages=10)
            if repaired:
                doc["content"] = repaired

    # 1. Primary path: Delegate to n8n AI Agent workflow
    n8n_result = _query_n8n_agent(user_query, doc_id)
    if n8n_result:
        return n8n_result

    # 2. Fallback path: Local BM25 retrieval if n8n is offline
    if doc_id:
        if not doc:
            return {"answer": "No matching document found in the database.", "sources": []}

        title = doc.get("title", "Regulation Document")
        sources = [{
            "id": doc.get("id", "#REG"),
            "title": title,
            "authority": doc.get("authority", "Govt"),
            "pdf_url": doc.get("pdf_url", "#"),
        }]
        text = doc.get("content", "")
        if is_placeholder_content(text):
            return {
                "answer": "<p>Text could not be extracted from this scanned PDF. Please open the official PDF or run <code>python scraper.py --repair</code>.</p>",
                "sources": sources,
            }

        chunks, matched = select_chunks(text, user_query)
        if not matched:
            return {
                "answer": f"<p>No specific section in <b>{html.escape(title)}</b> matched your question.</p>",
                "sources": sources,
            }
        items = "".join(f"<li class='mb-2'>...{html.escape(c)}...</li>" for c in chunks)
        return {
            "answer": f"<p class='mb-1'>Relevant passages from <b>{html.escape(title)}</b>:</p><ul class='list-disc pl-4 mt-1'>{items}</ul>",
            "sources": sources,
        }

    retrieved_docs = search_regulations(query=user_query)[:3]
    if not retrieved_docs:
        retrieved_docs = list(collection.find({}, {"_id": 0}).limit(3))

    sources = []
    summary_bullets = []
    for d in retrieved_docs:
        sources.append({
            "id": d.get("id", "#REG"),
            "title": d.get("title", "Regulation Document"),
            "authority": d.get("authority", "Govt Portal"),
            "pdf_url": d.get("pdf_url", "#"),
        })
        summary_bullets.append(f"<li class='mb-2'><b>{d.get('authority')} ({d.get('title')})</b>: {d.get('summary')}</li>")

    return {
        "answer": f"Based on official regulatory documents for '<i>{html.escape(user_query)}</i>':<br><br><ul class='list-disc pl-4 text-xs'>{''.join(summary_bullets)}</ul>",
        "sources": sources,
    }