"""Tests for creative production, multi-API publishing & cost-per-approved-post eval."""

from __future__ import annotations

import pytest

from surface_karya import (
    CreativeAsset,
    CreativePublishError,
    CreativePublishEvaluator,
    PublishOutcome,
    PublishPolicy,
    run_creative_publish_eval,
)


def _ok_publisher(asset: CreativeAsset) -> str:
    return f"post-{asset.channel}-{asset.asset_id}"


def test_normal_creative_publish_and_eval_suite() -> None:
    policy = PublishPolicy(max_duration_sec=60.0, min_width_px=1080, max_cost_per_approved_usd=15.0)
    ev = CreativePublishEvaluator(policy)
    res = ev.evaluate_and_publish(
        [
            CreativeAsset("a-1", "short_video", "Hook: 3 billing leaks fixed in 30s", 32.0, 1080, 1920, 4.5, 0.5, "ig"),
            CreativeAsset("a-2", "carousel", "How deterministic evals catch broken posts", 0.0, 1080, 1350, 3.0, 0.25, "li"),
        ],
        publisher=_ok_publisher,
    )
    assert res.approved_count == 2
    assert res.failed_count == 0
    assert res.cost_per_approved_post_usd == pytest.approx(4.125)

    summary = run_creative_publish_eval()
    assert summary.total_cases == 12
    assert summary.baseline_correct == 6
    assert summary.evaluator_correct == 12
    assert summary.accuracy == 1.0


def test_empty_inputs_raise_creative_publish_error() -> None:
    ev = CreativePublishEvaluator(PublishPolicy())
    with pytest.raises(CreativePublishError, match="non-empty"):
        ev.evaluate_and_publish([], publisher=_ok_publisher)

    rep = ev.evaluate_and_publish(
        [CreativeAsset("a-empty", "short_video", "   ", 15.0, 1080, 1920, 2.0, 0.2, "ig")],
        publisher=_ok_publisher,
    )
    assert rep.outcomes[0].status == PublishOutcome.REJECTED
    assert "hook" in rep.outcomes[0].reason.lower()


def test_malformed_inputs_and_bool_numbers_rejected() -> None:
    with pytest.raises(CreativePublishError, match="max_duration_sec"):
        PublishPolicy(max_duration_sec=True)  # type: ignore[arg-type]

    ev = CreativePublishEvaluator(PublishPolicy())
    with pytest.raises(CreativePublishError, match="CreativeAsset"):
        ev.evaluate_and_publish(["not-an-asset"], publisher=_ok_publisher)  # type: ignore[list-item]

    with pytest.raises(CreativePublishError, match="channel"):
        ev.evaluate_and_publish(
            [CreativeAsset("a-bad", "podcast", "Valid hook", 15.0, 1080, 1080, True, 0.2, "yt")],  # type: ignore[arg-type]
            publisher=_ok_publisher,
        )


def test_boundary_duration_resolution_and_cost_limits() -> None:
    policy = PublishPolicy(max_duration_sec=60.0, min_width_px=1080, max_cost_per_approved_usd=5.0)
    ev = CreativePublishEvaluator(policy)
    rep = ev.evaluate_and_publish(
        [
            CreativeAsset("ok-edge", "short_video", "Exact limit hook", 60.0, 1080, 1920, 4.5, 0.5, "ig"),
            CreativeAsset("bad-dur", "short_video", "One second over", 60.1, 1080, 1920, 2.0, 0.5, "ig"),
            CreativeAsset("bad-res", "static_post", "Just under 1080px", 0.0, 1079, 1080, 2.0, 0.5, "x"),
            CreativeAsset("bad-cost", "carousel", "One cent over cap", 0.0, 1080, 1350, 4.51, 0.5, "li"),
        ],
        publisher=_ok_publisher,
    )
    assert [o.status for o in rep.outcomes] == [
        PublishOutcome.APPROVED,
        PublishOutcome.REJECTED,
        PublishOutcome.REJECTED,
        PublishOutcome.REJECTED,
    ]


def test_dependency_publisher_failure_isolated_and_counted_in_cost() -> None:
    def flaky_api(asset: CreativeAsset) -> str:
        if asset.api_provider == "tiktok":
            raise TimeoutError("HTTP 504 gateway timeout")
        return f"ok-{asset.asset_id}"

    ev = CreativePublishEvaluator(PublishPolicy(max_cost_per_approved_usd=20.0))
    rep = ev.evaluate_and_publish(
        [
            CreativeAsset("p-fail", "short_video", "Strong hook", 20.0, 1080, 1920, 4.0, 0.5, "tiktok"),
            CreativeAsset("p-ok", "static_post", "Clean infographic", 0.0, 1080, 1080, 2.0, 0.5, "ig"),
        ],
        publisher=flaky_api,
    )
    assert rep.outcomes[0].status == PublishOutcome.PUBLISH_FAILED
    assert "timeout" in rep.outcomes[0].reason.lower()
    assert rep.outcomes[1].status == PublishOutcome.APPROVED
    assert rep.approved_count == 1
    assert rep.failed_count == 1
    assert rep.total_spend_usd == pytest.approx(7.0)
    assert rep.cost_per_approved_post_usd == pytest.approx(7.0)


def test_property_count_and_spend_conservation() -> None:
    assets = [
        CreativeAsset(f"item-{i}", "static_post", "" if i % 3 == 0 else f"Post {i}", 0.0, 1080, 1080, 1.5, 0.25, "x")
        for i in range(9)
    ]
    ev = CreativePublishEvaluator(PublishPolicy(max_cost_per_approved_usd=10.0))
    rep = ev.evaluate_and_publish(assets, publisher=_ok_publisher)
    assert rep.approved_count + rep.rejected_count + rep.failed_count == len(assets)
    assert rep.total_spend_usd >= 0.0
    assert rep.cost_per_approved_post_usd == pytest.approx(rep.total_spend_usd / rep.approved_count)
