"""Runnable end-to-end example connecting surface-karya to factory-monitor."""

from __future__ import annotations

import argparse
import json
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from importlib import import_module  # noqa: E402

adapter = import_module("integrations.factory-monitor.adapter")
DEFAULT_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "audit_corrections.json"


def start_fixture_server() -> tuple[ThreadingHTTPServer, str]:
    """Start an in-process HTTP server matching factory-monitor's REST contract."""

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: Dict[str, Any]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            if self.path == "/api/v1/audit/corrections":
                reported = int(payload["reported_count"])
                actual = int(payload["actual_count"])
                reward = -abs(actual - reported) / 100.0
                self._send(
                    200,
                    {
                        "correction_id": str(uuid.uuid4()),
                        "reward_computed": reward,
                        "retrain": bool(payload.get("wants_retrain", False)),
                    },
                )
            elif self.path.startswith("/api/v1/audit/corrections/") and self.path.endswith("/commit"):
                self._send(200, {"status": "committed"})
            else:
                self._send(404, {"error": "not found"})

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def main() -> int:
    ap = argparse.ArgumentParser(description="Run surface-karya + factory-monitor example.")
    ap.add_argument("--base-url", default=None, help="live factory-monitor API base URL")
    ap.add_argument("--fixture", default=str(DEFAULT_FIXTURE), help="fixture JSON path")
    ap.add_argument("--api-key", default=None, help="optional SHADO_API_KEY")
    args = ap.parse_args()

    server = None
    base_url = args.base_url
    try:
        if not base_url:
            server, base_url = start_fixture_server()
        report = adapter.build_verified_audit_surface(
            Path(args.fixture),
            base_url=base_url,
            api_key=args.api_key,
        )
        print(json.dumps(report, indent=2))
        return 0 if report["verification"]["passed"] and report["conservation_ok"] else 1
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
