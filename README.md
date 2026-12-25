# AIDA: AI Document Analyzer

Upload documents, ask questions in plain language, and get answers with the source passages they came from. AIDA is a retrieval-augmented generation (RAG) portfolio project with a FastAPI backend and a plain JavaScript frontend.

**Live demo:** https://ai-intelligence-document-analyzer-a.vercel.app (choose **Open the demo**, then **Load sample intel corpus**)

> The public demo has no LLM connected. It finds passages with TF-IDF keyword search and quotes the best-matching sentences. Run AIDA locally with Ollama for dense embeddings and LLM-written answers.
>
> Don't upload private files to the demo. It has no real access control, and documents are held in server memory that other visitors may share. They disappear when the server restarts.

## How it works

1. **Read:** extracts text from PDF, DOCX, TXT, CSV, JSON and Markdown files.
2. **Chunk:** splits text into overlapping windows of 450 tokens with a 50-token overlap.
3. **Index:** builds a TF-IDF index, plus dense embeddings when an embedding model is available.
4. **Retrieve:** ranks chunks by cosine similarity. It uses dense embeddings first and falls back to TF-IDF.
5. **Answer:** sends the retrieved passages to an LLM. Without one, it returns extracted sentences and says so.

| Setup | Retrieval | Answers |
|---|---|---|
| Public demo | TF-IDF | Extracted sentences |
| Local with Ollama | `nomic-embed-text` embeddings | `llama3.2` or another Ollama model |
| OpenAI or Gemini key | See `backend/main.py` | The selected provider |

AIDA also uses regular expressions to pick out entities such as CVEs, IP addresses, organisations and amounts, and shows them on an interactive graph.

## Run it locally

```bash
pip install -r requirements.txt
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Open http://localhost:8000.

To use a local LLM, install [Ollama](https://ollama.com) and download the models:

```bash
ollama pull llama3.2
ollama pull nomic-embed-text
```

AIDA connects to `http://localhost:11434` by default. Set `OLLAMA_HOST`, `OLLAMA_MODEL`, `OLLAMA_EMBED_MODEL` or `LLM_PROVIDER` to change this. FAISS is optional: run `pip install faiss-cpu` to use it instead of NumPy for dense search.

Firebase sign-in and cloud sync are off by default. To turn them on, add your own Firebase config in **Settings**.

## Tests

```bash
python test_backend.py
```

The tests cover upload, retrieval, the no-LLM fallback, entity extraction and export. The Ollama test uses a stub, so it checks the integration, not answer quality.

## Known limits

- Documents are kept in memory, not in a database.
- Entity extraction uses fixed patterns, so it misses names it has no pattern for.
- Retrieval and answer quality have not been benchmarked yet.

## Deploy

See [VERCEL_DEPLOYMENT.md](VERCEL_DEPLOYMENT.md).

## License

MIT
