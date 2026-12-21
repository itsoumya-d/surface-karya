#!/usr/bin/env python3
"""Runnable end-to-end fixture combining surface-karya with certiflow-ai REST routes."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_ADAPTER_PATH = Path(__file__).resolve().parent / "adapter.py"
_SPEC = importlib.util.spec_from_file_location("certiflow_ai_adapter", _ADAPTER_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MOD
_SPEC.loader.exec_module(_MOD)
CertiFlowClient = _MOD.CertiFlowClient
evaluate_certiflow_suite = _MOD.evaluate_certiflow_suite


def _start_contract_server(cases: list[dict[str, Any]]) -> tuple[ThreadingHTTPServer, str]:
    by_ctrl = {str(c["controlId"]): c for c in cases}
    state: dict[str, Any] = {"current": cases[0]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/api/health":
                self._send(200, {"status": "ok"})
                return
            if self.path.startswith("/api/export"):
                self._send(200, dict(state["current"]["stubExport"]))
                return
            self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            if self.path != "/api/verify":
                self._send(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            cid = str(body.get("controlId") or "")
            case = by_ctrl.get(cid)
            if case is None:
                self._send(400, {"error": "Unknown controlId"})
                return
            state["current"] = case
            verify_payload = {
                "controlId": cid,
                "controlName": body.get("controlName", ""),
                "verificationMethod": "contract",
                **dict(case["stubVerify"]),
            }
            self._send(200, verify_payload)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run end-to-end surface-karya + certiflow-ai compliance evaluation."
    )
    parser.add_argument(
        "--base-url",
        default="",
        help="Optional live certiflow-ai URL; uses local contract server if omitted.",
    )
    parser.add_argument(
        "--fixture",
        default=str(Path(__file__).resolve().parent / "fixtures" / "eval_cases.json"),
        help="Path to fixture JSON file.",
    )
    parser.add_argument("--eval", action="store_true", help="Print JSON summary metrics.")
    args = parser.parse_args(argv)

    fixture = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
    srv: ThreadingHTTPServer | None = None
    url = (args.base_url or "").strip()
    if not url:
        srv, url = _start_contract_server(list(fixture["cases"]))
    try:
        summary = evaluate_certiflow_suite(fixture, CertiFlowClient(url))
        print(json.dumps({k: v for k, v in summary.items() if k != "results"}, indent=2))
    finally:
        if srv is not None:
            srv.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
