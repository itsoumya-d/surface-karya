import importlib.util
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ADAPTER_PATH = ROOT / "integrations" / "certiflow-ai" / "adapter.py"
FIXTURE_PATH = ROOT / "integrations" / "certiflow-ai" / "fixtures" / "eval_cases.json"
EXAMPLE_PATH = ROOT / "integrations" / "certiflow-ai" / "run_example.py"
FIXTURE = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

_SPEC = importlib.util.spec_from_file_location("certiflow_ai_adapter_test", ADAPTER_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MOD
_SPEC.loader.exec_module(_MOD)

CertiFlowBridgeError = _MOD.CertiFlowBridgeError
CertiFlowClient = _MOD.CertiFlowClient
evaluate_certiflow_suite = _MOD.evaluate_certiflow_suite
evaluate_surface_compliance = _MOD.evaluate_surface_compliance


def _start_stub(mode: str = "healthy"):
    by_ctrl = {c["controlId"]: c for c in FIXTURE["cases"]}
    state = {"current": FIXTURE["cases"][0]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send(self, code: int, payload: dict):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if mode == "http_502":
                self._send(502, {"error": "bad gateway"})
                return
            if mode == "bad_json":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{broken-json")
                return
            if self.path == "/api/health":
                self._send(200, {"status": "ok"})
                return
            if self.path.startswith("/api/export"):
                self._send(200, dict(state["current"]["stubExport"]))
                return
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if mode == "http_502":
                self._send(502, {"error": "bad gateway"})
                return
            if self.path != "/api/verify":
                self._send(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            cid = body.get("controlId")
            case = by_ctrl.get(cid)
            if not case:
                self._send(400, {"error": "unknown controlId"})
                return
            state["current"] = case
            self._send(200, {"controlId": cid, **dict(case["stubVerify"])})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def test_compliant_ui_and_verified_control_pass():
    srv, url = _start_stub()
    try:
        case = FIXTURE["cases"][0]
        report = evaluate_surface_compliance(
            case["surfacePayload"],
            case["controlId"],
            case["controlName"],
            CertiFlowClient(url),
            workflow_type=case.get("workflowType"),
        )
        assert report.approved is True
        assert report.ui_score == 100
        assert report.control_status == "pass"
        assert report.export_score == 94
    finally:
        srv.shutdown()


def test_failed_control_blocked_despite_valid_ui():
    srv, url = _start_stub()
    try:
        case = FIXTURE["cases"][5]
        report = evaluate_surface_compliance(
            case["surfacePayload"], case["controlId"], case["controlName"], CertiFlowClient(url)
        )
        assert report.ui_passed is True
        assert report.approved is False
        assert "control_verification_failed:fail" in report.blocked_reasons
    finally:
        srv.shutdown()


def test_low_export_score_blocks_rollout():
    srv, url = _start_stub()
    try:
        case = FIXTURE["cases"][6]
        report = evaluate_surface_compliance(
            case["surfacePayload"], case["controlId"], case["controlName"], CertiFlowClient(url)
        )
        assert report.ui_passed is True
        assert report.approved is False
        assert any(r.startswith("export_score_below_threshold:") for r in report.blocked_reasons)
        assert any(r.startswith("open_failing_controls:") for r in report.blocked_reasons)
    finally:
        srv.shutdown()


def test_http_error_and_bad_json_raise_typed_errors():
    with pytest.raises(CertiFlowBridgeError) as bad_cfg:
        CertiFlowClient("ftp://invalid")
    assert bad_cfg.value.code == "INVALID_CONFIG"

    srv_502, url_502 = _start_stub("http_502")
    try:
        with pytest.raises(CertiFlowBridgeError) as api_err:
            CertiFlowClient(url_502).health()
        assert api_err.value.code == "API_ERROR"
    finally:
        srv_502.shutdown()

    srv_json, url_json = _start_stub("bad_json")
    try:
        with pytest.raises(CertiFlowBridgeError) as json_err:
            CertiFlowClient(url_json).health()
        assert json_err.value.code == "MALFORMED_RESPONSE"
    finally:
        srv_json.shutdown()


def test_ten_case_suite_before_after():
    srv, url = _start_stub()
    try:
        summary = evaluate_certiflow_suite(FIXTURE, CertiFlowClient(url))
        assert summary["total"] == 10
        assert summary["ui_only_correct"] == 5
        assert summary["combined_correct"] == 10
        assert summary["ui_only_accuracy"] == 0.5
        assert summary["combined_accuracy"] == 1.0
    finally:
        srv.shutdown()


def test_run_example_end_to_end():
    proc = subprocess.run(
        [sys.executable, str(EXAMPLE_PATH), "--eval"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    parsed = json.loads(proc.stdout)
    assert parsed["total"] == 10
    assert parsed["ui_only_correct"] == 5
    assert parsed["combined_correct"] == 10
