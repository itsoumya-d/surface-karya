"""Integration tests combining surface-karya with commerce-erp-sync HTTP APIs."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = ROOT / "integrations" / "commerce-erp-sync"
FIXTURE_PATH = INTEGRATION_DIR / "fixtures" / "order_cases.json"
RUN_EXAMPLE_PATH = INTEGRATION_DIR / "run_example.py"


def _load_adapter():
    path = INTEGRATION_DIR / "adapter.py"
    if not path.is_file():
        raise ImportError(f"Missing adapter module: {path}")
    spec = importlib.util.spec_from_file_location("sk_commerce_erp_adapter", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _start_stub_commerce_server():
    lock = threading.Lock()
    stock: dict[str, int] = {}
    seen_orders: dict[str, dict[str, Any]] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return None

        def _send(self, code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"status": "ok"})
            else:
                self._send(404, {"detail": "not found"})

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8") or "{}")
            with lock:
                if self.path == "/products/sync":
                    created = 0
                    for r in body.get("records", []):
                        sku = str(r.get("sku", "")).strip()
                        stock[sku] = int(r.get("stock", 0))
                        created += 1
                    self._send(200, {"source_system": body.get("source_system", ""), "received": created, "created": created, "rejected": 0, "dead_letters": []})
                elif self.path == "/orders":
                    order = body.get("order", {})
                    oid = str(order.get("order_id", "")).strip()
                    if oid in seen_orders:
                        self._send(200, seen_orders[oid])
                        return
                    items = order.get("items", [])
                    if not oid or not items or any(int(i["qty"]) > stock.get(i["sku"], 0) or int(i["qty"]) <= 0 for i in items):
                        self._send(422, {"detail": {"errors": ["insufficient stock"]}})
                        return
                    total_cents = 0
                    for i in items:
                        stock[i["sku"]] -= int(i["qty"])
                        total_cents += int(i["qty"]) * round(float(i["unit_price"]) * 100)
                    res = {"order_id": oid, "status": "reserved", "total": f"{total_cents / 100:.2f}"}
                    seen_orders[oid] = res
                    self._send(200, res)
                elif self.path == "/reconcile":
                    diffs = [{"sku": row["sku"], "commerce_stock": stock.get(row["sku"]), "erp_stock": row.get("stock")} for row in body.get("erp", []) if stock.get(row["sku"]) != row.get("stock")]
                    self._send(200, {"discrepancies": diffs})
                else:
                    self._send(404, {"detail": "not found"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, stock


def test_valid_order_and_duplicate_replay_idempotent() -> None:
    mod = _load_adapter()
    cases = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["cases"]
    srv, stock = _start_stub_commerce_server()
    try:
        res = mod.evaluate_commerce_surface_case(cases[0], commerce_url=f"http://127.0.0.1:{srv.server_address[1]}")
        assert res["surface_passed"] is True and res["surface_score"] == 100
        assert res["all_orders_accepted"] is True and res["total_cents"] == 5000
        assert stock["SKU-OP-1"] == 3 and res["discrepancy_count"] == 0 and res["exit_code"] == 0
    finally:
        srv.shutdown()


def test_concurrent_orders_never_drop_stock_below_zero() -> None:
    mod = _load_adapter()
    srv, stock = _start_stub_commerce_server()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        mod._request_json(f"{url}/products/sync", payload={"source_system": "shopify", "records": [{"sku": "SKU-R", "name": "Race", "price": "10.00", "stock": 3}]})
        def place(idx: int):
            return mod._request_json(f"{url}/orders", payload={"source_system": "shopify", "order": {"order_id": f"R-{idx}", "items": [{"sku": "SKU-R", "qty": 1, "unit_price": "10.00"}]}})
        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(place, range(8)))
        accepted = [code for code, _ in outcomes if code == 200]
        assert len(accepted) == 3 and stock["SKU-R"] == 0
    finally:
        srv.shutdown()


def test_clean_card_blocked_on_erp_reconcile_discrepancy() -> None:
    mod = _load_adapter()
    cases = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["cases"]
    srv, _ = _start_stub_commerce_server()
    try:
        res = mod.evaluate_commerce_surface_case(cases[2], commerce_url=f"http://127.0.0.1:{srv.server_address[1]}")
        assert res["surface_passed"] is True and res["discrepancy_count"] == 1 and res["combined_passed"] is False and res["exit_code"] == 2
    finally:
        srv.shutdown()


def test_empty_malformed_float_price_and_unreachable_server_rejected() -> None:
    mod = _load_adapter()
    with pytest.raises(mod.CommerceErpSyncError):
        mod.evaluate_commerce_surface_case({}, commerce_url="http://127.0.0.1:9")
    with pytest.raises(mod.CommerceErpSyncError, match="price_cents"):
        mod.evaluate_commerce_surface_case({"case_id": "bad-price", "product": {"sku": "A", "price_cents": 19.99, "stock": 1}, "orders": []}, commerce_url="http://127.0.0.1:9")
    with pytest.raises(mod.CommerceErpSyncError, match="uvicorn commerceerp.api:app"):
        mod.resolve_commerce_url("")


def test_oversold_case_blocked_cleanly() -> None:
    mod = _load_adapter()
    cases = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["cases"]
    srv, stock = _start_stub_commerce_server()
    try:
        res = mod.evaluate_commerce_surface_case(cases[1], commerce_url=f"http://127.0.0.1:{srv.server_address[1]}")
        assert res["all_orders_accepted"] is False and stock["SKU-OP-2"] == 0 and res["exit_code"] == 2
    finally:
        srv.shutdown()


def test_run_example_cli_exit_and_summary() -> None:
    _load_adapter()
    srv, _ = _start_stub_commerce_server()
    try:
        proc = subprocess.run([sys.executable, str(RUN_EXAMPLE_PATH), "--commerce-url", f"http://127.0.0.1:{srv.server_address[1]}"], cwd=str(ROOT), capture_output=True, text=True, check=False)
        assert proc.returncode == 0
        summary = json.loads(proc.stdout)
        assert summary["ui_only_matched"] == 1 and summary["combined_matched"] == 3 and summary["cases_evaluated"] == 3
    finally:
        srv.shutdown()
