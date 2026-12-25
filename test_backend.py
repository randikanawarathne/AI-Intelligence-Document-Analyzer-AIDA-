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

from backend.main import app, CONFIG

CONFIG["ollama_host"] = "http://127.0.0.1:9"  # nothing listens here: tests must not depend on a local Ollama

client = TestClient(app)

class TestAIDA(unittest.TestCase):
    def test_01_health_and_stats(self):
        res = client.get("/health")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["status"], "online")
        self.assertIn("vectors", data)

        res_stats = client.get("/stats")
        self.assertEqual(res_stats.status_code, 200)
        stats = res_stats.json()
        self.assertIn("embedding_model", stats)
        print("[OK] Health & Stats verified.")

    def test_02_upload_and_chunk(self):
        sample_doc = b"""EXECUTIVE CYBER INTELLIGENCE REPORT
Threat Actor APT29 (Cozy Bear) exploited vulnerability CVE-2024-38812 on target server 194.26.29.112.
The organization Department of Defense reported unauthorized cryptocurrency transfers of $4,200,000 USD to Swiss Bank Zurich in Geneva, Switzerland.
Malicious domain auth-gateway-internal.com was observed communicating with C2 nodes."""

        file_obj = io.BytesIO(sample_doc)
        res = client.post(
            "/upload",
            files={"file": ("apt29_threat_report.txt", file_obj, "text/plain")}
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertGreater(data["chunks"], 0)
        print(f"[OK] Upload verified: Ingested {data['chunks']} chunks in {data['elapsed_s']}s.")

    def test_03_query_rag(self):
        res = client.post(
            "/query",
            json={"query": "What CVE was exploited by APT29 and how much money was transferred?"}
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("answer", data)
        self.assertGreater(len(data["citations"]), 0)
        print(f"[OK] Query verified: Retrieved {len(data['citations'])} citations in {data['latency_ms']}ms.")

    def test_04_intel_graph_and_entities(self):
        res_ent = client.get("/intel/entities")
        self.assertEqual(res_ent.status_code, 200)
        ents = res_ent.json()["entities"]
        self.assertIn("threat_actors", ents)
        self.assertIn("cves", ents)

        res_graph = client.get("/intel/graph")
        self.assertEqual(res_graph.status_code, 200)
        graph = res_graph.json()
        self.assertGreater(len(graph["nodes"]), 0)
        print(f"[OK] Knowledge graph & entities verified: {len(graph['nodes'])} nodes, {len(graph['edges'])} edges.")

    def test_05_export_dossier(self):
        res = client.post(
            "/export/dossier",
            json={"title": "Test Briefing", "classification": "SECRET"}
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("markdown", data)
        print("[OK] Dossier generation verified.")

    def test_06_fallback_is_labelled(self):
        data = client.post("/query", json={"query": "Which CVE did APT29 exploit?"}).json()
        self.assertIn("No LLM is connected", data["answer"])
        self.assertEqual(data["citations"][0]["method"], "sparse_tfidf")
        health = client.get("/health").json()
        self.assertEqual(health["vector_engine"], "TF-IDF keyword search")
        self.assertIn("no LLM", health["active_provider"])

    def test_07_reupload_replaces_chunks(self):
        for _ in range(2):
            client.post("/upload", files={"file": ("twice.txt", io.BytesIO(b"Invoice 77 was paid in May."), "text/plain")})
        names = [d["name"] for d in client.get("/documents").json()["documents"]]
        self.assertEqual(names.count("twice.txt"), 1)
        self.assertEqual(client.get("/documents/twice.txt/preview").json()["chunk_count"], 1)
        client.delete("/documents/twice.txt")

    def test_08_dense_retrieval_and_llm_answer(self):
        """Stubbed Ollama: checks the wiring, not model quality."""
        def fake_post(self, url, json=None, **kwargs):
            res = mock.Mock(status_code=200)
            if url.endswith("/api/embeddings"):
                res.json.return_value = {"embedding": [1.0, 0.0] if "budget" in json["prompt"].lower() else [0.0, 1.0]}
            else:
                assert "Budget rose" in json["prompt"]
                res.json.return_value = {"response": "The budget rose by 4%."}
            return res

        # TestClient is itself an httpx.Client, so call the functions directly
        import backend.main as m
        with mock.patch("httpx.Client.post", fake_post), mock.patch.object(m, "ollama_available", return_value=True):
            m.chunk_store.extend(m.chunk_text("Budget rose 4% this year.", "budget.txt"))
            m.rebuild_index()
            hits = m.search_similar_chunks("What happened to the budget?", top_k=1)
            answer = m.generate_intelligence_response("What happened to the budget?", hits[0]["chunk"]["text"], [])
        self.assertTrue(hits[0]["method"].startswith("dense_"))
        self.assertEqual(hits[0]["chunk"]["source"], "budget.txt")
        self.assertIn("The budget rose by 4%.", answer)
        m.chunk_store[:] = [c for c in m.chunk_store if c["source"] != "budget.txt"]
        m.rebuild_index()

    def test_09_delete_document(self):
        res = client.delete("/documents/apt29_threat_report.txt")
        self.assertEqual(res.status_code, 200)
        print("[OK] Document deletion verified.")

if __name__ == "__main__":
    unittest.main()
