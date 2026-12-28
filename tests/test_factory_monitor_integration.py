"""Integration tests for surface-karya + factory-monitor public REST adapter."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from pathlib import Path
from typing import Any, Dict

import pytest

adapter = import_module("integrations.factory-monitor.adapter")
run_example = import_module("integrations.factory-monitor.run_example")
FIXTURE_PATH = Path(__file__).resolve().parents[1] / "integrations" / "factory-monitor" / "fixtures" / "audit_corrections.json"


def _load_cases() -> list[Dict[str, Any]]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["cases"]


def _start_error_server(status_code: int = 500) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            body = json.dumps({"error": "upstream unavailable"}).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_normal_flow_commits_and_verifies_surface() -> None:
    server, base_url = run_example.start_fixture_server()
    try:
        report = adapter.build_verified_audit_surface(FIXTURE_PATH, base_url=base_url)
        cases = _load_cases()
        for case, result in zip(cases, report["results"]):
            assert result["action"] == case["expected_action"]
        assert report["verification"]["passed"] is True
        assert report["verification"]["score"] == 100
        assert report["surface"]["component_type"] == "card"
    finally:
        server.shutdown()
        server.server_close()


def test_empty_cases_returns_zero_conservation() -> None:
    res = adapter.submit_corrections("http://127.0.0.1:9", [])
    assert res["total_count"] == 0
    assert res["committed_count"] == 0
    assert res["awaiting_confirmation_count"] == 0
    assert res["rejected_count"] == 0
    assert res["conservation_ok"] is True


def test_malformed_payload_rejected_without_http_call() -> None:
    bad_cases = [
        {"case_id": "bad-neg", "zone_id": "z1", "reported_count": -1, "actual_count": 5, "ts_from": "2026-12-28T00:00:00Z", "ts_to": "2026-12-28T01:00:00Z", "operator_id": "op-1"},
        {"case_id": "bad-op", "zone_id": "z1", "reported_count": 1, "actual_count": 2, "ts_from": "2026-12-28T00:00:00Z", "ts_to": "2026-12-28T01:00:00Z", "operator_id": "   "},
    ]
    res = adapter.submit_corrections("http://127.0.0.1:9", bad_cases)
    assert res["rejected_count"] == 2
    assert res["committed_count"] == 0
    assert all(r["action"] == "rejected" for r in res["results"])


def test_big_delta_boundary_requires_double_confirmation() -> None:
    server, base_url = run_example.start_fixture_server()
    try:
        cases = [c for c in _load_cases() if c["case_id"] in {"fm-03-boundary-delta-100-commit", "fm-04-big-delta-101-awaiting", "fm-05-big-delta-confirmed-commit"}]
        res = adapter.submit_corrections(base_url, cases)
        by_id = {r["case_id"]: r for r in res["results"]}
        assert by_id["fm-03-boundary-delta-100-commit"]["action"] == "committed"
        assert by_id["fm-04-big-delta-101-awaiting"]["action"] == "awaiting_confirmation"
        assert by_id["fm-05-big-delta-confirmed-commit"]["action"] == "committed"
    finally:
        server.shutdown()
        server.server_close()


def test_upstream_http_failure_raises_adapter_error() -> None:
    server, base_url = _start_error_server(500)
    try:
        with pytest.raises(adapter.FactoryMonitorAdapterError, match="HTTP 500"):
            adapter.submit_corrections(base_url, [_load_cases()[0]])
    finally:
        server.shutdown()
        server.server_close()

    with pytest.raises(adapter.FactoryMonitorAdapterError, match="request failed"):
        adapter.submit_corrections("http://127.0.0.1:9", [_load_cases()[0]], timeout=0.5)


def test_conservation_and_reward_sign_invariant() -> None:
    server, base_url = run_example.start_fixture_server()
    try:
        res = adapter.submit_corrections(base_url, _load_cases())
        assert res["committed_count"] + res["awaiting_confirmation_count"] + res["rejected_count"] == res["total_count"]
        assert res["conservation_ok"] is True
        for row in res["results"]:
            if "reward_computed" in row:
                assert row["reward_computed"] <= 0.0
                assert row["reward_computed"] == pytest.approx(-row["delta"] / 100.0)
    finally:
        server.shutdown()
        server.server_close()
