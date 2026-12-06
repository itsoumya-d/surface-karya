"""Integration tests combining surface-karya with document-control-api."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
from typing import Any, Dict, Tuple

import pytest

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = ROOT / "integrations" / "document-control-api"
FIXTURE_PATH = INTEGRATION_DIR / "fixtures" / "controlled_clauses.json"


def _load_adapter():
    adapter_file = INTEGRATION_DIR / "adapter.py"
    assert adapter_file.is_file(), f"Missing adapter module: {adapter_file}"
    spec = importlib.util.spec_from_file_location("document_control_api_adapter", adapter_file)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _score_hits(documents: list[dict[str, Any]], query: str, top_k: int) -> list[dict[str, Any]]:
    q_tokens = set(re.findall(r"[a-z0-9]+", query.lower()))
    scored = []
    for doc in documents:
        hay = f"{doc.get('title', '')} {doc.get('text', '')}".lower()
        d_tokens = set(re.findall(r"[a-z0-9]+", hay))
        matched = sorted(q_tokens & d_tokens)
        if matched:
            lex = round(len(matched) / max(len(q_tokens), 1), 4)
            scored.append(
                {
                    "docId": doc["docId"],
                    "title": doc["title"],
                    "hybridScore": lex,
                    "lexicalScore": lex,
                    "semanticScore": 0.0,
                    "matchedTerms": matched,
                }
            )
    scored.sort(key=lambda h: (-h["hybridScore"], h["docId"]))
    return scored[:top_k]


def _start_stub_api_server(expected_key: str = "test-doc-key") -> Tuple[HTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/retrieval/search":
                self.send_response(404)
                self.end_headers()
                return
            if self.headers.get("x-api-key") != expected_key:
                body = json.dumps({"error": "missing or invalid API key"}).encode("utf-8")
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            hits = _score_hits(payload["documents"], payload["query"], int(payload.get("topK", 3)))
            body = json.dumps({"hits": hits}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}"


def _install_protocol_doc_api(tmp_path: Path, broken: bool = False) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    (tmp_path / "package.json").write_text(json.dumps({"name": "document-control-api"}), encoding="utf-8")
    cli = bin_dir / "doc_control_cli.py"
    if broken:
        cli.write_text("import sys; sys.exit(2)\n", encoding="utf-8")
    else:
        cli.write_text(
            """import json, re, sys
payload = json.load(sys.stdin)
q_tokens = set(re.findall(r"[a-z0-9]+", payload["query"].lower()))
scored = []
for d in payload["documents"]:
    d_tokens = set(re.findall(r"[a-z0-9]+", (d["title"] + " " + d["text"]).lower()))
    m = sorted(q_tokens & d_tokens)
    if m:
        s = round(len(m) / max(len(q_tokens), 1), 4)
        scored.append({"docId": d["docId"], "title": d["title"], "hybridScore": s, "lexicalScore": s, "semanticScore": 0.0, "matchedTerms": m})
scored.sort(key=lambda h: (-h["hybridScore"], h["docId"]))
print(json.dumps({"hits": scored[:int(payload.get("topK", 3))]}))
""",
            encoding="utf-8",
        )
    return tmp_path


def test_end_to_end_http_verified_surface() -> None:
    adapter = _load_adapter()
    server, base_url = _start_stub_api_server()
    try:
        res = adapter.build_verified_document_surface(FIXTURE_PATH, api_url=base_url, api_key="test-doc-key")
    finally:
        server.shutdown()
        server.server_close()
    assert res["verification"]["passed"] is True
    assert res["surface"]["component_type"] == "table"
    assert res["surface"]["status"] == "ready"
    hits = res["surface"]["props"]["hits"]
    assert hits[0]["docId"] == "POL-GDPR-BREACH-01"


def test_12_query_benchmark_before_vs_after() -> None:
    adapter = _load_adapter()
    server, base_url = _start_stub_api_server()
    try:
        raw_passed, verified_passed, recall_at_k, total = adapter.run_document_control_benchmark(
            FIXTURE_PATH, api_url=base_url, api_key="test-doc-key", top_k=3
        )
    finally:
        server.shutdown()
        server.server_close()
    assert total == 12
    assert raw_passed == 0
    assert verified_passed == 12
    assert recall_at_k == 1.0


def test_rejects_empty_inputs_and_malformed_fixture(tmp_path: Path) -> None:
    adapter = _load_adapter()
    sample_docs = [{"docId": "D-1", "title": "Spec", "text": "GDPR breach notice"}]
    with pytest.raises(ValueError, match="documents"):
        adapter.query_document_control_search([], "gdpr", api_url="http://127.0.0.1:9", api_key="k")
    with pytest.raises(ValueError, match="query"):
        adapter.query_document_control_search(sample_docs, "  ", api_url="http://127.0.0.1:9", api_key="k")
    with pytest.raises(ValueError, match="top_k"):
        adapter.query_document_control_search(sample_docs, "gdpr", api_url="http://127.0.0.1:9", api_key="k", top_k=0)
    with pytest.raises(adapter.DocumentControlAdapterError, match="endpoint or checkout"):
        adapter.query_document_control_search(sample_docs, "gdpr")
    bad = tmp_path / "bad.json"
    bad.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError, match="Malformed"):
        adapter.build_verified_document_surface(bad, api_url="http://127.0.0.1:9", api_key="k")


def test_http_auth_401_and_unreachable_endpoint_errors() -> None:
    adapter = _load_adapter()
    sample_docs = [{"docId": "D-1", "title": "Spec", "text": "GDPR breach notice"}]
    server, base_url = _start_stub_api_server(expected_key="secret-123")
    try:
        with pytest.raises(adapter.DocumentControlAdapterError, match="401"):
            adapter.query_document_control_search(sample_docs, "gdpr", api_url=base_url, api_key="wrong-key")
    finally:
        server.shutdown()
        server.server_close()
    with pytest.raises(adapter.DocumentControlAdapterError):
        adapter.query_document_control_search(
            sample_docs, "gdpr", api_url=base_url, api_key="secret-123", timeout_seconds=1.0
        )


def test_cli_boundary_mode_and_broken_subprocess(tmp_path: Path) -> None:
    adapter = _load_adapter()
    doc_dir = _install_protocol_doc_api(tmp_path / "ok")
    res = adapter.build_verified_document_surface(FIXTURE_PATH, doc_api_dir=doc_dir)
    assert res["verification"]["passed"] is True
    assert res["surface"]["props"]["hits"][0]["docId"] == "POL-GDPR-BREACH-01"

    broken_dir = _install_protocol_doc_api(tmp_path / "broken", broken=True)
    sample_docs = [{"docId": "D-1", "title": "Spec", "text": "GDPR breach notice"}]
    with pytest.raises(adapter.DocumentControlAdapterError, match="failed"):
        adapter.query_document_control_search(sample_docs, "gdpr", doc_api_dir=broken_dir)


def test_cli_run_example_end_to_end() -> None:
    server, base_url = _start_stub_api_server(expected_key="cli-key")
    try:
        proc = subprocess.run(
            [
                sys.executable,
                str(INTEGRATION_DIR / "run_example.py"),
                "--fixture",
                str(FIXTURE_PATH),
                "--api-url",
                base_url,
                "--api-key",
                "cli-key",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
    finally:
        server.shutdown()
        server.server_close()
    assert proc.returncode == 0, proc.stderr
    parsed = json.loads(proc.stdout)
    assert parsed["verification"]["passed"] is True
    assert parsed["surface"]["props"]["hits"][0]["docId"] == "POL-GDPR-BREACH-01"
