"""Creative production quality gates, multi-API publishing telemetry, and cost-per-approved-post eval."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Callable, Sequence

VALID_CHANNELS = frozenset({"short_video", "carousel", "static_post"})
DEFAULT_SLOP_PHRASES = ("ai slop", "insert brand here", "lorem ipsum", "[placeholder]")


class CreativePublishError(ValueError):
    """Raised on malformed policy, asset records, or empty publishing batches."""


class PublishOutcome(str, Enum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    PUBLISH_FAILED = "PUBLISH_FAILED"


def _num(value: object, field: str, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise CreativePublishError(f"Malformed {field}: expected finite numeric value")
    num = float(value)
    if num < 0 or (not allow_zero and num == 0):
        raise CreativePublishError(f"Invalid {field}: must be {'>= 0' if allow_zero else '> 0'}")
    return num


def _int_pos(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise CreativePublishError(f"Malformed {field}: expected positive integer")
    return value


@dataclass(frozen=True)
class PublishPolicy:
    max_duration_sec: float = 60.0
    min_width_px: int = 1080
    max_cost_per_approved_usd: float = 15.0
    slop_phrases: tuple[str, ...] = DEFAULT_SLOP_PHRASES

    def __post_init__(self) -> None:
        _num(self.max_duration_sec, "max_duration_sec")
        _int_pos(self.min_width_px, "min_width_px")
        _num(self.max_cost_per_approved_usd, "max_cost_per_approved_usd")


@dataclass(frozen=True)
class CreativeAsset:
    asset_id: str
    channel: str
    hook: str
    duration_sec: float
    width_px: int
    height_px: int
    generation_cost_usd: float
    publish_cost_usd: float
    api_provider: str


@dataclass(frozen=True)
class AssetPublishDecision:
    asset_id: str
    status: PublishOutcome
    reason: str
    external_id: str | None
    spend_usd: float


@dataclass(frozen=True)
class BatchPublishReport:
    outcomes: tuple[AssetPublishDecision, ...]
    approved_count: int
    rejected_count: int
    failed_count: int
    total_spend_usd: float
    cost_per_approved_post_usd: float | None


@dataclass(frozen=True)
class CreativeEvalCase:
    case_id: str
    asset: CreativeAsset
    fail_api: bool
    expected: PublishOutcome


@dataclass(frozen=True)
class CreativeEvalSummary:
    total_cases: int
    baseline_correct: int
    evaluator_correct: int
    accuracy: float
    baseline_accuracy: float
    cost_per_approved_post_usd: float | None


class CreativePublishEvaluator:
    """Validate creative hooks/bounds/cost before dispatching publishing API calls."""

    def __init__(self, policy: PublishPolicy) -> None:
        if not isinstance(policy, PublishPolicy):
            raise CreativePublishError("Malformed policy: expected PublishPolicy")
        self.policy = policy

    def _validate_asset(self, asset: CreativeAsset) -> None:
        if not isinstance(asset, CreativeAsset) or not isinstance(asset.asset_id, str) or not asset.asset_id.strip():
            raise CreativePublishError("Malformed batch item: expected CreativeAsset with non-empty asset_id")
        if not isinstance(asset.channel, str) or asset.channel not in VALID_CHANNELS:
            raise CreativePublishError(f"Unsupported channel {asset.channel!r}; expected {sorted(VALID_CHANNELS)}")
        if not isinstance(asset.hook, str) or not isinstance(asset.api_provider, str) or not asset.api_provider.strip():
            raise CreativePublishError(f"Malformed metadata on asset {asset.asset_id}")
        _num(asset.duration_sec, "duration_sec", allow_zero=True)
        _int_pos(asset.width_px, "width_px")
        _int_pos(asset.height_px, "height_px")
        _num(asset.generation_cost_usd, "generation_cost_usd", allow_zero=True)
        _num(asset.publish_cost_usd, "publish_cost_usd", allow_zero=True)

    def evaluate_one(
        self, asset: CreativeAsset, publisher: Callable[[CreativeAsset], str]
    ) -> AssetPublishDecision:
        self._validate_asset(asset)
        spend = float(asset.generation_cost_usd) + float(asset.publish_cost_usd)
        hook_clean = asset.hook.strip()
        if not hook_clean:
            return AssetPublishDecision(asset.asset_id, PublishOutcome.REJECTED, "Empty creative hook", None, spend)
        lowered = hook_clean.lower()
        for bad in self.policy.slop_phrases:
            if bad.lower() in lowered:
                return AssetPublishDecision(asset.asset_id, PublishOutcome.REJECTED, f"Slop phrase detected: {bad}", None, spend)
        if asset.channel == "short_video" and asset.duration_sec > self.policy.max_duration_sec:
            return AssetPublishDecision(asset.asset_id, PublishOutcome.REJECTED, f"Duration {asset.duration_sec}s exceeds max {self.policy.max_duration_sec}s", None, spend)
        if asset.width_px < self.policy.min_width_px:
            return AssetPublishDecision(asset.asset_id, PublishOutcome.REJECTED, f"Width {asset.width_px}px under {self.policy.min_width_px}px", None, spend)
        if spend > self.policy.max_cost_per_approved_usd:
            return AssetPublishDecision(asset.asset_id, PublishOutcome.REJECTED, f"Cost ${spend:.2f} exceeds budget ${self.policy.max_cost_per_approved_usd:.2f}", None, spend)
        try:
            ext_id = publisher(asset)
        except Exception as exc:
            return AssetPublishDecision(asset.asset_id, PublishOutcome.PUBLISH_FAILED, f"{asset.api_provider} publish error: {exc}", None, spend)
        if not isinstance(ext_id, str) or not ext_id.strip():
            return AssetPublishDecision(asset.asset_id, PublishOutcome.PUBLISH_FAILED, f"{asset.api_provider} returned empty post ID", None, spend)
        return AssetPublishDecision(asset.asset_id, PublishOutcome.APPROVED, "ok", ext_id.strip(), spend)

    def evaluate_and_publish(
        self, assets: Sequence[CreativeAsset], publisher: Callable[[CreativeAsset], str]
    ) -> BatchPublishReport:
        if not isinstance(assets, Sequence) or isinstance(assets, (str, bytes)) or len(assets) == 0:
            raise CreativePublishError("Asset batch must be a non-empty sequence")
        outcomes = tuple(self.evaluate_one(a, publisher) for a in assets)
        approved = sum(1 for o in outcomes if o.status == PublishOutcome.APPROVED)
        rejected = sum(1 for o in outcomes if o.status == PublishOutcome.REJECTED)
        failed = sum(1 for o in outcomes if o.status == PublishOutcome.PUBLISH_FAILED)
        total_spend = sum(o.spend_usd for o in outcomes)
        cpa = (total_spend / approved) if approved else None
        return BatchPublishReport(outcomes, approved, rejected, failed, total_spend, cpa)


DEFAULT_CREATIVE_EVAL_CASES: tuple[CreativeEvalCase, ...] = (
    CreativeEvalCase("c01", CreativeAsset("a1", "short_video", "Stop losing carts in checkout", 28.0, 1080, 1920, 4.0, 0.5, "ig"), False, PublishOutcome.APPROVED),
    CreativeEvalCase("c02", CreativeAsset("a2", "carousel", "5 audit checks before launch", 0.0, 1080, 1350, 3.0, 0.3, "li"), False, PublishOutcome.APPROVED),
    CreativeEvalCase("c03", CreativeAsset("a3", "static_post", "Deterministic UI eval summary", 0.0, 1200, 1200, 2.5, 0.2, "x"), False, PublishOutcome.APPROVED),
    CreativeEvalCase("c04", CreativeAsset("a4", "short_video", "Pacing test exact 60s cut", 60.0, 1080, 1920, 5.0, 0.5, "tiktok"), False, PublishOutcome.APPROVED),
    CreativeEvalCase("c05", CreativeAsset("a5", "carousel", "Minimum 1080px grid export", 0.0, 1080, 1080, 3.2, 0.3, "ig"), False, PublishOutcome.APPROVED),
    CreativeEvalCase("c06", CreativeAsset("a6", "static_post", "Clear CTA before/after metric", 0.0, 1080, 1350, 4.5, 0.5, "meta"), False, PublishOutcome.APPROVED),
    CreativeEvalCase("c07", CreativeAsset("a7", "short_video", "   ", 20.0, 1080, 1920, 3.0, 0.5, "ig"), False, PublishOutcome.REJECTED),
    CreativeEvalCase("c08", CreativeAsset("a8", "carousel", "Try [placeholder] copy here", 0.0, 1080, 1080, 2.0, 0.2, "li"), False, PublishOutcome.REJECTED),
    CreativeEvalCase("c09", CreativeAsset("a9", "short_video", "Overlong reel cut", 75.0, 1080, 1920, 4.0, 0.5, "ig"), False, PublishOutcome.REJECTED),
    CreativeEvalCase("c10", CreativeAsset("a10", "static_post", "Low-res banner", 0.0, 720, 720, 2.0, 0.2, "x"), False, PublishOutcome.REJECTED),
    CreativeEvalCase("c11", CreativeAsset("a11", "short_video", "Over-budget render", 30.0, 1080, 1920, 18.0, 1.0, "ig"), False, PublishOutcome.REJECTED),
    CreativeEvalCase("c12", CreativeAsset("a12", "short_video", "API timeout case", 25.0, 1080, 1920, 3.5, 0.5, "tiktok"), True, PublishOutcome.PUBLISH_FAILED),
)


def run_creative_publish_eval() -> CreativeEvalSummary:
    """Measure naive auto-approve baseline vs. CreativePublishEvaluator on 12 fixed cases."""
    ev = CreativePublishEvaluator(PublishPolicy(max_duration_sec=60.0, min_width_px=1080, max_cost_per_approved_usd=15.0))
    matched, baseline = 0, 0
    approved, total_spend = 0, 0.0
    for case in DEFAULT_CREATIVE_EVAL_CASES:
        def _cb(asset: CreativeAsset, _fail: bool = case.fail_api) -> str:
            if _fail:
                raise TimeoutError("rate limit / upstream 504")
            return f"pub-{asset.asset_id}"

        dec = ev.evaluate_one(case.asset, _cb)
        if dec.status == case.expected:
            matched += 1
        if PublishOutcome.APPROVED == case.expected:
            baseline += 1
        if dec.status == PublishOutcome.APPROVED:
            approved += 1
        total_spend += dec.spend_usd
    n = len(DEFAULT_CREATIVE_EVAL_CASES)
    return CreativeEvalSummary(n, baseline, matched, matched / n, baseline / n, (total_spend / approved) if approved else None)


if __name__ == "__main__":
    print(run_creative_publish_eval())
