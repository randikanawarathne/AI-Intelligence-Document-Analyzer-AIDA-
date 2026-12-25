"""
Automated End-to-End Test Suite for AIDA FastAPI Backend
"""

import os
import sys
import io
import time
import unittest
from unittest import mock
from fastapi.testclient import TestClient

# Add workspace to path
sys.path.insert(0, os.path.abspath("."))
sys.path.insert(0, os.path.abspath("./backend"))

import backend.main as backend
from backend.main import app, CONFIG

CONFIG["ollama_host"] = "http://127.0.0.1:9"  # nothing listens here: tests must not depend on a local Ollama

client = TestClient(app)

REPORT = b"""EXECUTIVE CYBER INTELLIGENCE REPORT
Threat Actor APT29 (Cozy Bear) exploited vulnerability CVE-2024-38812 on target server 194.26.29.112.
The organization Department of Defense reported unauthorized cryptocurrency transfers of $4,200,000 USD to Swiss Bank Zurich in Geneva, Switzerland."""


def upload(name, content):
    res = client.post("/upload", files={"file": (name, io.BytesIO(content), "text/plain")})
    assert res.status_code == 200, res.text
    return res.json()["document"]["chunks_data"]


class TestAIDA(unittest.TestCase):
    def test_health(self):
        data = client.get("/health").json()
        self.assertEqual(data["status"], "online")
        self.assertEqual(data["vector_engine"], "TF-IDF keyword search")
        self.assertIn("no LLM", data["active_provider"])

    def test_upload_returns_chunks_with_entities(self):
        chunks = upload("report.txt", REPORT)
        self.assertEqual(chunks[0]["source"], "report.txt")
        self.assertIn("CVE-2024-38812", chunks[0]["entities"]["cves"])

    def test_query_uses_only_the_chunks_sent(self):
        chunks = upload("report.txt", REPORT) + upload("lunch.txt", b"The canteen serves rice and curry on Friday.")
        data = client.post("/query", json={"query": "Which CVE did APT29 exploit?", "chunks": chunks}).json()
        self.assertEqual(data["citations"][0]["source"], "report.txt")
        self.assertEqual(data["citations"][0]["method"], "sparse_tfidf")
        self.assertIn("No LLM is connected", data["answer"])

    def test_server_keeps_nothing_between_requests(self):
        upload("report.txt", REPORT)
        data = client.post("/query", json={"query": "Which CVE did APT29 exploit?"}).json()
        self.assertEqual(data["citations"], [])

    def test_filter_source(self):
        chunks = upload("a.txt", b"Budget rose in May.") + upload("b.txt", b"Budget fell in June.")
        data = client.post("/query", json={"query": "budget", "chunks": chunks, "filter_source": "b.txt"}).json()
        self.assertEqual({c["source"] for c in data["citations"]}, {"b.txt"})

    def test_too_many_chunks_are_rejected(self):
        chunk = {"chunk_id": 0, "source": "a.txt", "text": "x"}
        self.assertEqual(client.post("/query", json={"query": "x", "chunks": [chunk] * 2001}).status_code, 422)

    def test_entities_and_graph(self):
        data = client.post("/intel/corpus", json={"chunks": upload("report.txt", REPORT)}).json()
        self.assertEqual(data["entities"]["cves"], [{"name": "CVE-2024-38812", "count": 1}])
        self.assertFalse(data["graph"]["is_sample"])
        self.assertEqual(data["graph"]["nodes"][0]["label"], "report.txt")
        self.assertTrue(client.post("/intel/corpus", json={"chunks": []}).json()["graph"]["is_sample"])

    def test_dense_retrieval_and_llm_answer(self):
        """Stubbed Ollama: checks the wiring, not model quality."""
        embedded = []

        def fake_post(self, url, json=None, **kwargs):
            res = mock.Mock(status_code=200)
            if url.endswith("/api/embeddings"):
                embedded.append(json["prompt"])
                res.json.return_value = {"embedding": [1.0, 0.0] if "budget" in json["prompt"].lower() else [0.0, 1.0]}
            else:
                assert "Budget rose" in json["prompt"]
                res.json.return_value = {"response": "The budget rose by 4%."}
            return res

        chunks = [
            {"chunk_id": 0, "source": "zoo.txt", "text": "The zoo opened."},
            {"chunk_id": 1, "source": "budget.txt", "text": "Budget rose 4% this year."},
        ]
        # TestClient is itself an httpx.Client, so call the functions directly
        with mock.patch("httpx.Client.post", fake_post), mock.patch.object(backend, "ollama_available", return_value=True):
            hits = backend.search_similar_chunks("What happened to the budget?", chunks, top_k=1)
            backend.search_similar_chunks("And the zoo?", chunks, top_k=1)
            answer = backend.generate_intelligence_response("What happened to the budget?", hits[0]["chunk"]["text"], [])
        self.assertEqual((hits[0]["method"], hits[0]["chunk"]["source"]), ("dense_cosine", "budget.txt"))
        self.assertEqual(len(embedded), 4)  # two chunks once, plus two questions
        self.assertIn("The budget rose by 4%.", answer)


if __name__ == "__main__":
    unittest.main()
