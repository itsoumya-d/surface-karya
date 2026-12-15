"""HTTP API bridge pairing surface-karya card verification with commerce-erp-sync."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from surface_karya.verify_repair import verify_output  # noqa: E402


class CommerceErpSyncError(RuntimeError):
    """Raised on invalid integer-cent prices, malformed inputs, or unreachable ERP endpoints."""


def resolve_commerce_url(commerce_url: str | None = None) -> str:
    """Resolve and validate the base URL of a running commerce-erp-sync server."""
    raw = (commerce_url if commerce_url is not None else os.environ.get("COMMERCE_ERP_URL", "")).strip()
    if not raw or not (raw.startswith("http://") or raw.startswith("https://")):
        raise CommerceErpSyncError(
            "Missing commerce-erp-sync URL. Run `uvicorn commerceerp.api:app --port 8000` "
            "and pass --commerce-url http://127.0.0.1:8000 or set COMMERCE_ERP_URL."
        )
    return raw.rstrip("/")


def _require_pos_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise CommerceErpSyncError(f"{name} must be a positive integer")
    return value


def _cents_str(cents: int) -> str:
    return f"{cents / 100:.2f}"


def _request_json(url: str, *, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=5) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return int(exc.code), json.loads(body) if body.strip().startswith("{") else {"detail": body.strip()}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        raise CommerceErpSyncError(f"commerce-erp-sync request failed ({url}): {exc}") from exc


def evaluate_commerce_surface_case(case: dict[str, Any], *, commerce_url: str | None = None) -> dict[str, Any]:
    """Sync catalog, ingest integer-cent orders, reconcile ERP stock, and verify approval UI card."""
    if not isinstance(case, dict) or not case or not isinstance(case.get("product"), dict):
        raise CommerceErpSyncError("Case fixture must be a JSON object containing 'product'")
    prod = case["product"]
    sku = str(prod.get("sku", "")).strip()
    if not sku:
        raise CommerceErpSyncError("product.sku must be non-empty")
    price_cents = _require_pos_int(prod.get("price_cents"), "product.price_cents")
    init_stock = _require_pos_int(prod.get("stock"), "product.stock")

    orders = list(case.get("orders") or [])
    for idx, order in enumerate(orders):
        _require_pos_int(order.get("qty"), f"orders[{idx}].qty")
        _require_pos_int(order.get("unit_price_cents"), f"orders[{idx}].unit_price_cents")

    base_url = resolve_commerce_url(commerce_url)
    h_status, h_body = _request_json(f"{base_url}/health")
    if h_status != 200 or h_body.get("status") != "ok":
        raise CommerceErpSyncError(f"commerce-erp-sync unhealthy at {base_url}/health (status={h_status})")

    _, sync_res = _request_json(
        f"{base_url}/products/sync",
        payload={"source_system": "shopify", "records": [{"sku": sku, "name": prod.get("name", sku), "price": _cents_str(price_cents), "stock": init_stock}]},
    )

    accepted_by_id: dict[str, int] = {}
    all_orders_ok = int(sync_res.get("rejected", 0)) == 0
    for order in orders:
        oid = str(order.get("order_id", "")).strip()
        line_cents = int(order["qty"]) * int(order["unit_price_cents"])
        status, res = _request_json(
            f"{base_url}/orders",
            payload={"source_system": "shopify", "order": {"order_id": oid, "items": [{"sku": sku, "qty": int(order["qty"]), "unit_price": _cents_str(int(order["unit_price_cents"]))}]}},
        )
        if status == 200 and res.get("order_id"):
            accepted_by_id.setdefault(oid, line_cents)
        else:
            all_orders_ok = False

    _, rec_res = _request_json(f"{base_url}/reconcile", payload={"erp": list(case.get("reconcile_erp") or [])})
    discrepancies = list(rec_res.get("discrepancies", []))
    total_cents = sum(accepted_by_id.values())

    card_payload = {
        "surface_id": f"order-{case.get('case_id', sku)}",
        "component_type": "card",
        "title": f"Order Approval {sku}",
        "confidence_score": 0.99,
        "status": "READY",
        "props": {"sku": sku, "unique_orders": len(accepted_by_id), "total_cents": total_cents, "requires_human_approval": True},
    }
    vr = verify_output(card_payload)
    combined_ok = bool(vr.passed and all_orders_ok and len(discrepancies) == 0)
    return {
        "case_id": str(case.get("case_id", sku)),
        "surface_passed": bool(vr.passed),
        "surface_score": int(vr.score),
        "all_orders_accepted": all_orders_ok,
        "total_cents": total_cents,
        "discrepancy_count": len(discrepancies),
        "combined_passed": combined_ok,
        "exit_code": 0 if combined_ok else 2,
    }
