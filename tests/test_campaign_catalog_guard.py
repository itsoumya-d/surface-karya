"""Tests for omnichannel campaign and catalog order dispatch guard."""

import pytest

from surface_karya.campaign_catalog_guard import (
    CampaignCatalogError,
    CampaignCatalogGuard,
    CampaignOrderRequest,
    CatalogSku,
    CustomerConsent,
    run_campaign_catalog_benchmark,
)


def _guard() -> tuple[CampaignCatalogGuard, CustomerConsent]:
    g = CampaignCatalogGuard()
    g.upsert_sku(CatalogSku("sku-hoodie", price_cents=4999, stock_on_hand=3, title="Core Hoodie"))
    consent = CustomerConsent("cust-1", opted_in_channels=("email", "sms"), local_hour=14)
    return g, consent


def test_normal_campaign_dispatch_decrements_stock_and_verifies_ui_card() -> None:
    g, consent = _guard()
    sent: list[str] = []
    verdict = g.reserve_and_dispatch(
        CampaignOrderRequest("disp-1", "cust-1", "sms", "sku-hoodie", 2, 4999),
        consent,
        send_fn=lambda req: sent.append(req.dispatch_id) or "msg-101",
    )
    assert verdict.accepted is True and verdict.deduplicated is False
    assert verdict.total_cents == 9998 and verdict.remaining_stock == 1
    assert verdict.surface_passed is True and verdict.surface_score == 100
    assert sent == ["disp-1"]


def test_empty_and_blank_inputs_raise_clear_errors() -> None:
    with pytest.raises(CampaignCatalogError, match="sku_id"):
        CatalogSku("  ", price_cents=100, stock_on_hand=1, title="Item")
    with pytest.raises(CampaignCatalogError, match="dispatch_id"):
        CampaignOrderRequest("", "cust-1", "email", "sku-hoodie", 1, 100)
    with pytest.raises(CampaignCatalogError, match="cases"):
        run_campaign_catalog_benchmark([])


def test_malformed_price_or_unknown_sku_rejected_without_stock_mutation() -> None:
    with pytest.raises(CampaignCatalogError, match="integer"):
        CatalogSku("sku-bad", price_cents=19.99, stock_on_hand=5, title="Float")  # type: ignore[arg-type]

    g, consent = _guard()
    with pytest.raises(CampaignCatalogError, match="unknown sku_id"):
        g.reserve_and_dispatch(CampaignOrderRequest("d-unk", "cust-1", "email", "missing-sku", 1, 100), consent)

    mismatch = g.reserve_and_dispatch(CampaignOrderRequest("d-price", "cust-1", "email", "sku-hoodie", 1, 1999), consent)
    assert mismatch.accepted is False and mismatch.block_reason == "price_mismatch" and mismatch.remaining_stock == 3


def test_boundary_exact_stock_drain_to_zero_and_quiet_hour_edges() -> None:
    g, _ = _guard()
    edge_ok = CustomerConsent("cust-1", ("email",), local_hour=8, quiet_start_hour=22, quiet_end_hour=8)
    quiet_block = CustomerConsent("cust-1", ("email",), local_hour=22, quiet_start_hour=22, quiet_end_hour=8)

    blocked = g.reserve_and_dispatch(CampaignOrderRequest("d-quiet", "cust-1", "email", "sku-hoodie", 1, 4999), quiet_block)
    assert blocked.accepted is False and blocked.block_reason == "quiet_hours"

    drained = g.reserve_and_dispatch(CampaignOrderRequest("d-drain", "cust-1", "email", "sku-hoodie", 3, 4999), edge_ok)
    assert drained.accepted is True and drained.remaining_stock == 0

    over = g.reserve_and_dispatch(CampaignOrderRequest("d-empty", "cust-1", "email", "sku-hoodie", 1, 4999), edge_ok)
    assert over.accepted is False and over.block_reason == "insufficient_stock" and over.remaining_stock == 0


def test_dependency_failure_sender_rolls_back_stock_and_raises_error() -> None:
    g, consent = _guard()

    def broken_sender(_req: CampaignOrderRequest) -> str:
        raise RuntimeError("SMTP relay 503 timeout")

    with pytest.raises(CampaignCatalogError, match="dispatch delivery failed"):
        g.reserve_and_dispatch(CampaignOrderRequest("d-fail", "cust-1", "email", "sku-hoodie", 2, 4999), consent, send_fn=broken_sender)

    check = g.reserve_and_dispatch(CampaignOrderRequest("d-after", "cust-1", "email", "sku-hoodie", 3, 4999), consent)
    assert check.accepted is True and check.remaining_stock == 0


def test_property_stock_never_negative_and_idempotent_duplicate_no_double_charge() -> None:
    g, consent = _guard()
    calls = 0

    def counting_sender(_req: CampaignOrderRequest) -> str:
        nonlocal calls
        calls += 1
        return "ok"

    first = g.reserve_and_dispatch(CampaignOrderRequest("d-idem", "cust-1", "email", "sku-hoodie", 2, 4999), consent, send_fn=counting_sender)
    second = g.reserve_and_dispatch(CampaignOrderRequest("d-idem", "cust-1", "email", "sku-hoodie", 2, 4999), consent, send_fn=counting_sender)
    excess = g.reserve_and_dispatch(CampaignOrderRequest("d-too-many", "cust-1", "email", "sku-hoodie", 5, 4999), consent, send_fn=counting_sender)

    assert first.remaining_stock == 1 and second.remaining_stock == 1
    assert second.deduplicated is True and calls == 1
    assert excess.accepted is False and excess.remaining_stock == 1


def test_benchmark_improves_over_naive_baseline() -> None:
    s = run_campaign_catalog_benchmark()
    assert s.total_cases == 12 and s.baseline_matched == 3 and s.gated_matched == 12
    assert s.baseline_accuracy < s.gated_accuracy == 1.0
