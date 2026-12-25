"""
AIDA — AI Intelligence Document Analyzer
Next-Generation Multi-Provider RAG & Intelligence Analysis Backend
"""

import os
import io
import hashlib
import re
import time
import json
import logging
from collections import Counter
from typing import List, Dict, Any, Optional
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import numpy as np

# Load environment variables if .env exists
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("aida-core")

app = FastAPI(
    title="AIDA — AI Intelligence Document Analyzer API",
    description="Next-Gen Production RAG & Relational Intelligence Engine",
    version="2.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Optional ML & Vector Libraries with Graceful Fallbacks ───────────
try:
    import tiktoken
    ENC = tiktoken.get_encoding("cl100k_base")
except Exception:
    ENC = None

try:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
    HAS_SKLEARN = True
except Exception:
    HAS_SKLEARN = False

try:
    import pypdf
    HAS_PYPDF = True
except Exception:
    HAS_PYPDF = False

# ── Global State & Configuration ─────────────────────────────────────
CONFIG = {
    "provider": os.getenv("LLM_PROVIDER", "ollama"),  # ollama, openai, gemini, fallback
    "embedding_model": os.getenv("EMBEDDING_MODEL", "nomic-embed-text"),
    "embedding_dim": 1536,
    "chunk_size": int(os.getenv("CHUNK_SIZE", "450")),
    "chunk_overlap": int(os.getenv("CHUNK_OVERLAP", "50")),
    "top_k": int(os.getenv("TOP_K", "5")),
    "ollama_host": os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/"),
    "ollama_model": os.getenv("OLLAMA_MODEL", "llama3.2"),
    "ollama_embed_model": os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text"),
}

START_TIME = time.time()
embedding_cache: Dict[Any, np.ndarray] = {}  # keyed by text hash, so follow-up questions only embed the question

# ── Entity Extraction Regex Patterns (Cyber & Intelligence NER) ──────
PATTERNS = {
    "cve": re.compile(r"\bCVE-\d{4}-\d{4,7}\b", re.IGNORECASE),
    "ipv4": re.compile(r"\b(?:(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.){3}(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\b"),
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b"),
    "money": re.compile(r"(?:\$|€|£|¥)\s?\d+(?:,\d{3})*(?:\.\d{2})?(?:\s?(?:million|billion|trillion|k|m|b))?\b|\b\d+(?:,\d{3})*(?:\.\d{2})?\s?(?:USD|EUR|GBP|BTC|USDT)\b", re.IGNORECASE),
    "domain": re.compile(r"\b(?:[a-zA-Z0-9-]+\.)+(?:com|org|net|gov|mil|edu|io|ru|cn|ir|kp|cc|xyz)\b", re.IGNORECASE),
    "hash_sha256": re.compile(r"\b[a-fA-F0-9]{64}\b"),
    "threat_actor": re.compile(r"\b(?:APT[- ]?\d+|Lazarus|Fancy Bear|Cozy Bear|LockBit|BlackCat|Volt Typhoon|Sandworm|DarkSide|REvil|FIN\d+)\b", re.IGNORECASE),
    "org_keyword": re.compile(r"\b[A-Z][A-Za-z0-9&\-\.]{2,}(?:\s+[A-Z][A-Za-z0-9&\-\.]{2,})*\s+(?:Inc|Corp|Corporation|LLC|Ltd|Group|Holdings|Bank|Department|Agency|DoD|CISA|Interpol|FBI|NSA|CIA|Treasury|Minist(?:ry|ère))\b"),
    "location_keyword": re.compile(r"\b(?:United States|Russia|China|Iran|North Korea|Ukraine|Germany|United Kingdom|Japan|Taiwan|Switzerland|Geneva|London|Moscow|Beijing|Tehran|Pyongyang|Washington|New York|Dubai|Singapore)\b", re.IGNORECASE)
}


def extract_entities(text: str) -> Dict[str, List[str]]:
    """Extract named intelligence entities, cyber IOCs, and financial anomalies."""
    res: Dict[str, List[str]] = {
        "threat_actors": list(set(PATTERNS["threat_actor"].findall(text))),
        "cves": list(set(PATTERNS["cve"].findall(text))),
        "ips": list(set(PATTERNS["ipv4"].findall(text)))[:10],
        "domains": list(set(PATTERNS["domain"].findall(text)))[:10],
        "financials": list(set(PATTERNS["money"].findall(text)))[:10],
        "organizations": list(set(PATTERNS["org_keyword"].findall(text)))[:10],
        "locations": list(set(PATTERNS["location_keyword"].findall(text)))[:10],
        "hashes": list(set(PATTERNS["hash_sha256"].findall(text)))[:5],
    }
    return {k: v for k, v in res.items() if v}


def count_tokens(text: str) -> int:
    if ENC:
        try:
            return len(ENC.encode(text))
        except Exception:
            pass
    return max(1, len(text.split()) * 4 // 3)


def chunk_text(text: str, source: str) -> List[Dict[str, Any]]:
    chunk_size = CONFIG["chunk_size"]
    overlap = CONFIG["chunk_overlap"]
    chunks: List[Dict[str, Any]] = []

    clean = re.sub(r"\r\n", "\n", text)
    clean = re.sub(r"\n{3,}", "\n\n", clean)

    if ENC:
        tokens = ENC.encode(clean)
        start = 0
        while start < len(tokens):
            end = min(start + chunk_size, len(tokens))
            chunk_tokens = tokens[start:end]
            chunk_str = ENC.decode(chunk_tokens)
            cid = len(chunks)
            ents = extract_entities(chunk_str)
            chunks.append({
                "chunk_id": cid,
                "text": chunk_str.strip(),
                "source": source,
                "token_count": len(chunk_tokens),
                "entities": ents,
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
            start += max(1, chunk_size - overlap)
    else:
        words = clean.split()
        start = 0
        step = max(10, chunk_size - overlap)
        while start < len(words):
            end = min(start + chunk_size, len(words))
            chunk_str = " ".join(words[start:end])
            cid = len(chunks)
            ents = extract_entities(chunk_str)
            chunks.append({
                "chunk_id": cid,
                "text": chunk_str.strip(),
                "source": source,
                "token_count": len(words[start:end]),
                "entities": ents,
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
            start += step

    return [c for c in chunks if c["text"].strip()]


# ── Ollama Helper & Connection Inspector ──────────────────────────────
_ollama_retry_at = 0.0


def get_ollama_status(force: bool = False) -> Dict[str, Any]:
    """Check Ollama and list its models. After a failure, skip checks for 30 seconds unless forced."""
    global _ollama_retry_at
    host = CONFIG.get("ollama_host", "http://localhost:11434").rstrip("/")
    try:
        if not force and time.time() < _ollama_retry_at:
            raise ConnectionError("recently offline")
        import httpx
        with httpx.Client(timeout=1.5) as client:
            resp = client.get(f"{host}/api/tags")
            if resp.status_code == 200:
                _ollama_retry_at = 0.0
                data = resp.json()
                models = [m.get("name") for m in data.get("models", [])]
                return {
                    "online": True,
                    "host": host,
                    "active_model": CONFIG.get("ollama_model", "llama3.2"),
                    "active_embed_model": CONFIG.get("ollama_embed_model", "nomic-embed-text"),
                    "available_models": models,
                }
    except Exception as e:
        logger.debug(f"Ollama check offline at {host}: {e}")
        if time.time() >= _ollama_retry_at:
            _ollama_retry_at = time.time() + 30
    return {
        "online": False,
        "host": host,
        "active_model": CONFIG.get("ollama_model", "llama3.2"),
        "active_embed_model": CONFIG.get("ollama_embed_model", "nomic-embed-text"),
        "available_models": [],
    }


def ollama_available() -> bool:
    return get_ollama_status()["online"]


def compute_ollama_embeddings(texts: List[str]) -> Optional[np.ndarray]:
    """Generate dense embeddings using local Ollama model (e.g. nomic-embed-text or llama3.2)."""
    if not ollama_available():
        return None
    host = CONFIG.get("ollama_host", "http://localhost:11434").rstrip("/")
    model = CONFIG.get("ollama_embed_model") or CONFIG.get("ollama_model", "llama3.2")
    try:
        import httpx
        emb_list = []
        with httpx.Client(timeout=30.0) as client:
            for text in texts:
                resp = client.post(
                    f"{host}/api/embeddings",
                    json={"model": model, "prompt": text}
                )
                if resp.status_code == 200:
                    emb = resp.json().get("embedding")
                    if emb:
                        emb_list.append(emb)
                else:
                    return None
        if len(emb_list) == len(texts):
            vecs = np.array(emb_list, dtype="float32")
            norms = np.linalg.norm(vecs, axis=1, keepdims=True)
            return vecs / np.maximum(norms, 1e-9)
    except Exception as e:
        logger.debug(f"Ollama embedding computation skipped: {e}")
    return None


# ── Embedding & Vector Index Management ──────────────────────────────
def get_openai_client():
    key = os.getenv("OPENAI_API_KEY")
    if not key or "your-key" in key or key.strip() == "":
        return None
    try:
        from openai import OpenAI
        return OpenAI(api_key=key, timeout=3.0, max_retries=0)
    except Exception as e:
        logger.error(f"OpenAI init failed: {e}")
        return None


def get_gemini_client():
    key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not key or "your-key" in key or key.strip() == "":
        return None
    try:
        import google.generativeai as genai
        genai.configure(api_key=key)
        return genai
    except Exception as e:
        logger.error(f"Gemini init failed: {e}")
        return None


def compute_embeddings(texts: List[str]) -> Optional[np.ndarray]:
    """Generate normalized dense embeddings prioritizing Ollama, then OpenAI/Gemini/Fallback."""
    provider = CONFIG.get("provider", "ollama")

    # 1. Try Ollama (Default & User Preferred)
    if provider in ("ollama", "auto"):
        ollama_vecs = compute_ollama_embeddings(texts)
        if ollama_vecs is not None:
            return ollama_vecs

    # 2. Try OpenAI (if configured)
    if provider in ("openai", "auto"):
        cl = get_openai_client()
        if cl:
            try:
                model = CONFIG["embedding_model"]
                resp = cl.embeddings.create(model=model, input=texts)
                vecs = np.array([r.embedding for r in resp.data], dtype="float32")
                norms = np.linalg.norm(vecs, axis=1, keepdims=True)
                return vecs / np.maximum(norms, 1e-9)
            except Exception as e:
                logger.warning(f"OpenAI embedding call failed: {e}")

    # 3. Try Gemini (if configured)
    if provider in ("gemini", "auto"):
        gem = get_gemini_client()
        if gem:
            try:
                emb_list = []
                for t in texts:
                    res = gem.embed_content(model="models/text-embedding-004", content=t)
                    emb_list.append(res['embedding'])
                vecs = np.array(emb_list, dtype="float32")
                norms = np.linalg.norm(vecs, axis=1, keepdims=True)
                return vecs / np.maximum(norms, 1e-9)
            except Exception as e:
                logger.warning(f"Gemini embedding call failed: {e}")

    return None


def embed_with_cache(texts: List[str]) -> Optional[np.ndarray]:
    """Embed texts, reusing vectors already computed. Returns None when no embedding model is available."""
    models = (CONFIG["provider"], CONFIG["ollama_embed_model"], CONFIG["embedding_model"])
    keys = [(*models, hashlib.sha256(t.encode()).digest()) for t in texts]
    if len(embedding_cache) > 5000:
        embedding_cache.clear()
    missing = {k: t for k, t in zip(keys, texts) if k not in embedding_cache}
    if missing:
        vectors = compute_embeddings(list(missing.values()))
        if vectors is None:
            return None
        embedding_cache.update(zip(missing, vectors))
    return np.array([embedding_cache[k] for k in keys])


def search_similar_chunks(query: str, chunks: List[Dict[str, Any]], top_k: int = 5) -> List[Dict[str, Any]]:
    """Rank the given chunks by dense similarity, or by TF-IDF when no embedding model is available."""
    if not chunks:
        return []

    results = []
    texts = [c["text"] for c in chunks]

    # 1. Dense search
    try:
        vectors = embed_with_cache(texts + [query])
        if vectors is not None:
            sims = vectors[:-1] @ vectors[-1]
            for idx in np.argsort(sims)[::-1][:top_k]:
                results.append({"chunk": chunks[idx], "score": float(sims[idx]), "method": "dense_cosine"})
    except Exception as e:
        logger.warning(f"Dense vector search failed: {e}")

    # 2. TF-IDF search
    if not results and HAS_SKLEARN:
        try:
            vectorizer = TfidfVectorizer(ngram_range=(1, 2), stop_words="english", max_features=10000)
            matrix = vectorizer.fit_transform(texts)
            sims = cosine_similarity(vectorizer.transform([query]), matrix)[0]
            for idx in np.argsort(sims)[::-1][:top_k]:
                if sims[idx] > 0.01:
                    results.append({"chunk": chunks[idx], "score": float(sims[idx]), "method": "sparse_tfidf"})
        except ValueError as e:  # for example, only stop words
            logger.warning(f"TF-IDF search failed: {e}")

    # 3. Simple Keyword Match Fallback if all else fails
    if not results:
        q_words = set(re.findall(r"\w+", query.lower()))
        scored = []
        for c in chunks:
            c_words = set(re.findall(r"\w+", c["text"].lower()))
            overlap = len(q_words & c_words)
            if overlap > 0:
                scored.append((overlap / max(1, len(q_words)), c))
        scored.sort(key=lambda x: x[0], reverse=True)
        for sc, c in scored[:top_k]:
            results.append({
                "chunk": c,
                "score": float(sc),
                "method": "keyword_overlap"
            })

    return results


# ── Multi-Provider LLM Answer Generation ─────────────────────────────
def generate_intelligence_response(query: str, context_str: str, citations: List[Dict[str, Any]]) -> str:
    """Generate synthesized intelligence answer prioritizing Ollama Local LLM, then OpenAI/Gemini/Fallback."""
    system_prompt = """You are AIDA (AI Intelligence Document Analyzer) — a tier-1 intelligence analysis platform specializing in cybersecurity, threat intelligence, entity relationships, and financial forensics.
Analyze the retrieved context passages and answer the query with rigorous analytical clarity.
Structure your analysis when helpful:
- **Executive Summary / Findings**
- **Key Entities & Threat Indicators**
- **Evidence & Corroboration** (referencing retrieved sources)
- **Actionable Risk Assessment & Recommendations**
If the context lacks specific information, state the gap clearly and provide analytical deductions based on general intelligence standards."""

    provider = CONFIG.get("provider", "ollama")

    # 1. Try Ollama (Local & Preferred)
    if provider in ("ollama", "auto") and ollama_available():
        host = CONFIG.get("ollama_host", "http://localhost:11434").rstrip("/")
        model = CONFIG.get("ollama_model", "llama3.2")
        try:
            import httpx
            with httpx.Client(timeout=45.0) as client:
                prompt_content = f"{system_prompt}\n\nRETRIEVED CONTEXT:\n{context_str}\n\nUSER QUERY: {query}"
                resp = client.post(
                    f"{host}/api/generate",
                    json={
                        "model": model,
                        "prompt": prompt_content,
                        "stream": False,
                        "options": {"temperature": 0.2}
                    }
                )
                if resp.status_code == 200:
                    ans = resp.json().get("response", "").strip()
                    if ans:
                        return f"### 🦙 Ollama Local Intelligence ({model})\n\n{ans}"
        except Exception as e:
            logger.debug(f"Ollama generation skipped or offline: {e}")

    # 2. Try OpenAI (if explicitly selected or configured)
    if provider == "openai":
        cl = get_openai_client()
        if cl:
            try:
                resp = cl.chat.completions.create(
                    model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": f"RETRIEVED CONTEXT:\n{context_str}\n\nUSER QUERY: {query}"}
                    ],
                    temperature=0.2,
                    max_tokens=900,
                )
                return resp.choices[0].message.content or "No response generated."
            except Exception as e:
                logger.warning(f"OpenAI generation error: {e}")

    # 3. Try Gemini (if explicitly selected or configured)
    if provider == "gemini":
        gem = get_gemini_client()
        if gem:
            try:
                model = gem.GenerativeModel(os.getenv("GEMINI_MODEL", "gemini-1.5-flash"))
                prompt = f"{system_prompt}\n\nRETRIEVED CONTEXT:\n{context_str}\n\nUSER QUERY: {query}"
                resp = model.generate_content(prompt)
                return resp.text or "No response generated."
            except Exception as e:
                logger.warning(f"Gemini generation error: {e}")

    # 4. High-Performance Built-in Smart Synthesizer (Zero-Key Offline Fallback)
    if not citations:
        return f"**AIDA System Intelligence Analysis**\n\nNo uploaded document records matched the query `\"{query}\"`. Ingest intelligence files into the Knowledge Base or ensure Ollama is running (`ollama run {CONFIG.get('ollama_model', 'llama3.2')}`)."

    # Extract key sentences from top citations
    bullet_points = []
    for c in citations[:3]:
        text_snip = c.get("text", "")
        src = c.get("source", "Document")
        score = c.get("score", 0.0)
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text_snip) if len(s.strip()) > 15][:2]
        for s in sentences:
            bullet_points.append(f"- **[{src} | Match: {int(score*100)}%]** {s}")

    all_ents = []
    for c in citations:
        ents = c.get("entities", {})
        for cat, vals in ents.items():
            for v in vals:
                all_ents.append(f"`{v}` ({cat.replace('_', ' ').title()})")
    ent_summary = ", ".join(list(dict.fromkeys(all_ents))[:8]) if all_ents else "None extracted in top chunks"

    return f"""### Most relevant passages

*No LLM is connected, so these sentences are quoted from the best-matching passages.*

{chr(10).join(bullet_points)}

---

**Entities in these passages:**
{ent_summary}

---

**Retrieval:**
- **Top match score:** {int(citations[0]['score'] * 100)}%
- **Method:** {citations[0].get('method', 'unknown')}
- **Sources:** {", ".join(list(set(c['source'] for c in citations)))}
"""
    return response_text


def retrieval_engine(ollama_online: bool) -> str:
    """Name the retrieval method that the next query will try first."""
    provider = CONFIG["provider"]
    if (
        (provider in ("ollama", "auto") and ollama_online)
        or (provider in ("openai", "auto") and get_openai_client())
        or (provider in ("gemini", "auto") and get_gemini_client())
    ):
        return "Dense embeddings"
    return "TF-IDF keyword search"


# ── API Endpoints ────────────────────────────────────────────────────

@app.get("/health")
def health():
    """Health check endpoint with system telemetry."""
    ollama_stat = get_ollama_status()
    if ollama_stat["online"]:
        active_llm = f"🦙 Ollama Local ({ollama_stat['active_model']})"
    elif os.getenv("OPENAI_API_KEY") and CONFIG.get("provider") == "openai":
        active_llm = f"OpenAI ({os.getenv('OPENAI_MODEL', 'gpt-4o-mini')})"
    elif (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")) and CONFIG.get("provider") == "gemini":
        active_llm = f"Google Gemini ({os.getenv('GEMINI_MODEL', 'gemini-1.5-flash')})"
    else:
        active_llm = "Extracted sentences (no LLM connected)"

    return {
        "status": "online",
        "system": "AIDA Intelligence Platform",
        "version": "2.0.0",
        "uptime_seconds": round(time.time() - START_TIME, 1),
        "active_provider": active_llm,
        "ollama": ollama_stat,
        "vector_engine": retrieval_engine(ollama_stat["online"]),
        "timestamp": datetime.now(timezone.utc).isoformat()
    }


@app.get("/ollama/status")
def ollama_status():
    """Returns real-time status and available models from local Ollama instance."""
    return get_ollama_status(force=True)


class OllamaConfigReq(BaseModel):
    host: Optional[str] = None
    model: Optional[str] = None
    embed_model: Optional[str] = None


@app.post("/ollama/configure")
def configure_ollama(req: OllamaConfigReq):
    """Dynamically update Ollama host and model configuration."""
    global _ollama_retry_at
    _ollama_retry_at = 0.0
    if req.host:
        CONFIG["ollama_host"] = req.host.rstrip("/")
    if req.model:
        CONFIG["ollama_model"] = req.model
    if req.embed_model:
        CONFIG["ollama_embed_model"] = req.embed_model
    CONFIG["provider"] = "ollama"
    return {"message": "Ollama configuration updated", "config": get_ollama_status()}


@app.post("/upload")
async def upload_document(file: UploadFile = File(...)):
    """Extract text and return it as chunks. Nothing is stored: the browser keeps the chunks."""
    t0 = time.time()
    filename = file.filename or "unnamed_file.txt"
    raw = await file.read()

    text = ""
    # 1. PDF Parser
    if filename.lower().endswith(".pdf"):
        if not HAS_PYPDF:
            raise HTTPException(status_code=500, detail="pypdf library not available on server")
        try:
            reader = pypdf.PdfReader(io.BytesIO(raw))
            text = "\n\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"PDF extraction error: {e}")

    # 2. DOCX Parser
    elif filename.lower().endswith(".docx"):
        try:
            import zipfile
            import xml.etree.ElementTree as ET
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                xml_content = zf.read("word/document.xml")
                tree = ET.fromstring(xml_content)
                text = " ".join(node.text for node in tree.iter() if node.text)
        except Exception:
            text = raw.decode("utf-8", errors="replace")

    # 3. Plain text / CSV / JSON / MD
    else:
        try:
            text = raw.decode("utf-8", errors="replace")
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Text decoding error: {e}")

    if not text.strip():
        raise HTTPException(status_code=400, detail="Document contains no extractable text")

    # Chunk text
    new_chunks = chunk_text(text, filename)
    elapsed = round(time.time() - t0, 2)
    doc_meta = {
        "name": filename,
        "chunks": len(new_chunks),
        "tokens": sum(c["token_count"] for c in new_chunks),
        "size_bytes": len(raw),
        "ingested_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "status": "Indexed",
        "elapsed_s": elapsed,
        "preview": text[:300] + "..." if len(text) > 300 else text,
        "entity_counts": sum(len(v) for c in new_chunks for v in c.get("entities", {}).values()),
        "chunks_data": new_chunks,
    }

    logger.info(f"Ingested '{filename}' → {len(new_chunks)} chunks, {doc_meta['tokens']} tokens in {elapsed}s")
    return {
        "message": f"Successfully ingested '{filename}'",
        "chunks": len(new_chunks),
        "tokens": doc_meta["tokens"],
        "elapsed_s": elapsed,
        "document": doc_meta
    }


class Chunk(BaseModel):
    chunk_id: int
    source: str
    text: str
    entities: Dict[str, List[str]] = {}


class QueryRequest(BaseModel):
    query: str
    chunks: List[Chunk] = Field(default=[], max_length=2000)
    top_k: Optional[int] = 5
    filter_source: Optional[str] = None


@app.post("/query")
async def query_corpus(req: QueryRequest):
    """Semantic RAG query across ingested intelligence documents."""
    q = req.query.strip()
    if not q:
        raise HTTPException(status_code=400, detail="Query cannot be empty")

    top_k = req.top_k or CONFIG["top_k"]
    t0 = time.time()

    chunks = [c.model_dump() for c in req.chunks if not req.filter_source or c.source == req.filter_source]
    matched = search_similar_chunks(q, chunks, top_k=top_k)

    citations = []
    context_parts = []

    for item in matched:
        c = item["chunk"]
        sc = round(item["score"], 4)
        citations.append({
            "chunk_id": c["chunk_id"],
            "score": sc,
            "source": c["source"],
            "text": c["text"],
            "entities": c.get("entities", {}),
            "method": item.get("method", "vector")
        })
        context_parts.append(f"[Document: {c['source']} | Chunk: {c['chunk_id']}]\n{c['text']}")

    context_str = "\n\n---\n\n".join(context_parts)
    answer = generate_intelligence_response(q, context_str, citations)
    elapsed = round((time.time() - t0) * 1000, 1)

    return {
        "query": q,
        "answer": answer,
        "citations": citations,
        "latency_ms": elapsed,
        "context_count": len(citations),
        "timestamp": datetime.now(timezone.utc).isoformat()
    }


def extract_entity_summary(chunks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Count each entity across the given chunks, grouped by type."""
    entities_by_type: Dict[str, Dict[str, int]] = {
        "organizations": {},
        "threat_actors": {},
        "locations": {},
        "cves": {},
        "ips": {},
        "financials": {},
        "domains": {},
    }

    for c in chunks:
        ents = c.get("entities", {})
        for cat, items in ents.items():
            if cat in entities_by_type:
                for item in items:
                    entities_by_type[cat][item] = entities_by_type[cat].get(item, 0) + 1

    return {
        "entities": {
            k: sorted([{"name": name, "count": count} for name, count in v.items()], key=lambda x: x["count"], reverse=True)
            for k, v in entities_by_type.items()
        },
        "total_unique": sum(len(v) for v in entities_by_type.values())
    }


def build_knowledge_graph(chunks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Link each document to the entities found in it."""
    nodes = []
    edges = []
    node_id_map = {}

    # 1. Document Nodes
    for i, (name, count) in enumerate(Counter(c["source"] for c in chunks).items()):
        nid = f"doc_{i}"
        node_id_map[name] = nid
        nodes.append({
            "id": nid,
            "label": name,
            "type": "document",
            "size": 16,
            "color": "#4edea3",
            "chunks": count,
        })

    # 2. Entity Nodes & Edges to Documents
    entity_counts = {}
    entity_to_docs = {}
    for c in chunks:
        src = c["source"]
        for cat, items in c.get("entities", {}).items():
            for item in items:
                entity_counts[item] = entity_counts.get(item, 0) + 1
                if item not in entity_to_docs:
                    entity_to_docs[item] = {"category": cat, "docs": set()}
                entity_to_docs[item]["docs"].add(src)

    color_map = {
        "organizations": "#3b82f6",
        "threat_actors": "#f43f5e",
        "locations": "#a855f7",
        "cves": "#ef4444",
        "ips": "#10b981",
        "financials": "#f59e0b",
        "domains": "#06b6d4"
    }

    e_idx = 0
    for ent, data in entity_to_docs.items():
        if e_idx >= 60:  # Cap at top 60 entity nodes for graph clarity
            break
        cat = data["category"]
        count = entity_counts.get(ent, 1)
        nid = f"ent_{e_idx}"
        nodes.append({
            "id": nid,
            "label": ent,
            "type": cat,
            "size": min(22, 8 + count * 2),
            "color": color_map.get(cat, "#94a3b8"),
            "category": cat,
            "occurrences": count
        })
        for doc_name in data["docs"]:
            if doc_name in node_id_map:
                edges.append({
                    "source": node_id_map[doc_name],
                    "target": nid,
                    "strength": 0.8
                })
        e_idx += 1

    # Add sample seed nodes if no documents uploaded yet
    if not nodes:
        sample_nodes = [
            {"id": "s_aida", "label": "AIDA (example)", "type": "core", "size": 22, "color": "#4edea3"},
            {"id": "s_cisa", "label": "CISA Advisory", "type": "organizations", "size": 14, "color": "#3b82f6"},
            {"id": "s_apt29", "label": "APT29 (Cozy Bear)", "type": "threat_actors", "size": 16, "color": "#f43f5e"},
            {"id": "s_cve", "label": "CVE-2024-38812", "type": "cves", "size": 13, "color": "#ef4444"},
            {"id": "s_crypto", "label": "$4.2M Transferred", "type": "financials", "size": 12, "color": "#f59e0b"},
            {"id": "s_ip", "label": "194.26.29.112", "type": "ips", "size": 11, "color": "#10b981"},
            {"id": "s_loc", "label": "Frankfurt Hub", "type": "locations", "size": 12, "color": "#a855f7"},
        ]
        sample_edges = [
            {"source": "s_aida", "target": "s_cisa"},
            {"source": "s_aida", "target": "s_apt29"},
            {"source": "s_apt29", "target": "s_cve"},
            {"source": "s_apt29", "target": "s_ip"},
            {"source": "s_cisa", "target": "s_cve"},
            {"source": "s_ip", "target": "s_crypto"},
            {"source": "s_crypto", "target": "s_loc"},
        ]
        return {"nodes": sample_nodes, "edges": sample_edges, "is_sample": True}

    return {"nodes": nodes, "edges": edges, "is_sample": False}


class IntelRequest(BaseModel):
    chunks: List[Chunk] = Field(default=[], max_length=2000)


@app.post("/intel/corpus")
def analyze_corpus(req: IntelRequest):
    """Summarise the entities in the visitor's documents and link them in a graph."""
    chunks = [c.model_dump() for c in req.chunks]
    return {**extract_entity_summary(chunks), "graph": build_knowledge_graph(chunks)}


# ── Mount Static Frontend from web/ directory ────────────────────────
web_path = Path(__file__).resolve().parent.parent / "web"
if not web_path.exists():
    web_path.mkdir(parents=True, exist_ok=True)

app.mount("/", StaticFiles(directory=str(web_path), html=True), name="web")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
