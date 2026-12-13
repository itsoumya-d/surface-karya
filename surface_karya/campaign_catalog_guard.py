"""Omnichannel campaign dispatch and catalog inventory guard with integer-cent pricing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional, Sequence

from .verify_repair import verify_output


class CampaignCatalogError(ValueError):
    """Raised on empty/malformed SKU, consent, order input, or failing dispatch sink."""


def _non_empty(name: str, val: str) -> str:
    if not isinstance(val, str) or not val.strip():
        raise CampaignCatalogError(f"{name} must be a non-empty string")
    return val.strip()


def _strict_int(name: str, val: int, min_val: int = 0) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val < min_val:
        raise CampaignCatalogError(f"{name} must be an integer >= {min_val}, got {val!r}")
    return val


@dataclass(frozen=True)
class CatalogSku:
    """Catalog SKU priced in minor integer units (cents) with non-negative stock."""

    sku_id: str
    price_cents: int
    stock_on_hand: int
    title: str

    def __post_init__(self) -> None:
        _non_empty("sku_id", self.sku_id)
        _non_empty("title", self.title)
        _strict_int("price_cents", self.price_cents, min_val=0)
        _strict_int("stock_on_hand", self.stock_on_hand, min_val=0)


@dataclass(frozen=True)
class CustomerConsent:
    """Recipient channel opt-ins and local quiet-hours window."""

    customer_id: str
    opted_in_channels: tuple[str, ...]
    local_hour: int
    quiet_start_hour: int = 22
    quiet_end_hour: int = 8

    def __post_init__(self) -> None:
        _non_empty("customer_id", self.customer_id)
        for h_name, h_val in (("local_hour", self.local_hour), ("quiet_start_hour", self.quiet_start_hour), ("quiet_end_hour", self.quiet_end_hour)):
            if isinstance(h_val, bool) or not isinstance(h_val, int) or not (0 <= h_val <= 23):
                raise CampaignCatalogError(f"{h_name} must be an integer in [0, 23]")

    def in_quiet_hours(self) -> bool:
        if self.quiet_start_hour > self.quiet_end_hour:
            return self.local_hour >= self.quiet_start_hour or self.local_hour < self.quiet_end_hour
        return self.quiet_start_hour <= self.local_hour < self.quiet_end_hour


@dataclass(frozen=True)
class CampaignOrderRequest:
    """Idempotent campaign-triggered order dispatch request."""

    dispatch_id: str
    customer_id: str
    channel: str
    sku_id: str
    quantity: int
    quoted_unit_cents: int

    def __post_init__(self) -> None:
        _non_empty("dispatch_id", self.dispatch_id)
        _non_empty("customer_id", self.customer_id)
        _non_empty("channel", self.channel)
        _non_empty("sku_id", self.sku_id)
        _strict_int("quantity", self.quantity, min_val=1)
        _strict_int("quoted_unit_cents", self.quoted_unit_cents, min_val=0)


@dataclass(frozen=True)
class DispatchVerdict:
    """Deterministic dispatch result, inventory delta, and UI verification score."""

    dispatch_id: str
    accepted: bool
    deduplicated: bool
    total_cents: int
    remaining_stock: int
    block_reason: str
    surface_score: int
    surface_passed: bool


@dataclass(frozen=True)
class CampaignBenchmarkSummary:
    """Measured accuracy comparison between stateless check and full guard."""

    total_cases: int
    baseline_matched: int
    gated_matched: int
    baseline_accuracy: float
    gated_accuracy: float


class CampaignCatalogGuard:
    """Enforces integer-cent price lock, non-negative stock, opt-in consent, and idempotency."""

    def __init__(self) -> None:
        self._skus: dict[str, CatalogSku] = {}
        self._dispatches: dict[str, DispatchVerdict] = {}

    def upsert_sku(self, sku: CatalogSku) -> None:
        if not isinstance(sku, CatalogSku):
            raise CampaignCatalogError("sku must be a CatalogSku")
        self._skus[sku.sku_id] = sku

    def _ui_score(self, req: CampaignOrderRequest, accepted: bool, total_cents: int, remaining: int, reason: str) -> tuple[int, bool]:
        res = verify_output({
            "surface_id": f"dispatch-{req.dispatch_id}",
            "component_type": "card",
            "title": f"Order Dispatch: {req.sku_id}",
            "status": "accepted" if accepted else f"blocked:{reason}",
            "confidence_score": 1.0 if accepted else 0.0,
            "props": {"sku_id": req.sku_id, "total_cents": total_cents, "remaining_stock": remaining},
        })
        return res.score, res.passed

    def reserve_and_dispatch(
        self,
        request: CampaignOrderRequest,
        consent: CustomerConsent,
        send_fn: Optional[Callable[[CampaignOrderRequest], str]] = None,
    ) -> DispatchVerdict:
        if not isinstance(request, CampaignOrderRequest) or not isinstance(consent, CustomerConsent):
            raise CampaignCatalogError("valid CampaignOrderRequest and CustomerConsent are required")
        if request.dispatch_id in self._dispatches:
            prior = self._dispatches[request.dispatch_id]
            return DispatchVerdict(prior.dispatch_id, prior.accepted, True, prior.total_cents, prior.remaining_stock, prior.block_reason, prior.surface_score, prior.surface_passed)
        if request.sku_id not in self._skus:
            raise CampaignCatalogError(f"unknown sku_id '{request.sku_id}'")

        sku = self._skus[request.sku_id]
        block = ""
        if request.channel not in consent.opted_in_channels:
            block = "channel_not_opted_in"
        elif consent.in_quiet_hours():
            block = "quiet_hours"
        elif request.quoted_unit_cents != sku.price_cents:
            block = "price_mismatch"
        elif sku.stock_on_hand < request.quantity:
            block = "insufficient_stock"

        if block:
            s_score, s_ok = self._ui_score(request, False, 0, sku.stock_on_hand, block)
            verdict = DispatchVerdict(request.dispatch_id, False, False, 0, sku.stock_on_hand, block, s_score, s_ok)
            self._dispatches[request.dispatch_id] = verdict
            return verdict

        new_stock = sku.stock_on_hand - request.quantity
        self._skus[sku.sku_id] = CatalogSku(sku.sku_id, sku.price_cents, new_stock, sku.title)
        if send_fn is not None:
            try:
                send_fn(request)
            except Exception as exc:
                self._skus[sku.sku_id] = sku
                raise CampaignCatalogError(f"dispatch delivery failed for '{request.dispatch_id}': {exc}") from exc

        total_cents = sku.price_cents * request.quantity
        s_score, s_ok = self._ui_score(request, True, total_cents, new_stock, "")
        verdict = DispatchVerdict(request.dispatch_id, True, False, total_cents, new_stock, "", s_score, s_ok)
        self._dispatches[request.dispatch_id] = verdict
        return verdict


def run_campaign_catalog_benchmark(cases: Optional[Sequence[tuple[CampaignOrderRequest, CustomerConsent, bool]]] = None) -> CampaignBenchmarkSummary:
    """Compare stateless stock check against full consent, price, and reservation guard."""
    g = CampaignCatalogGuard()
    g.upsert_sku(CatalogSku("sku-1", price_cents=2500, stock_on_hand=3, title="Tee"))
    ok = CustomerConsent("c1", ("email", "sms"), local_hour=12)
    no_opt = CustomerConsent("c2", ("email",), local_hour=12)
    quiet = CustomerConsent("c3", ("email", "sms"), local_hour=23)

    default_cases = (
        (CampaignOrderRequest("m01", "c1", "email", "sku-1", 1, 2500), ok, True),
        (CampaignOrderRequest("m02", "c1", "sms", "sku-1", 1, 2500), ok, True),
        (CampaignOrderRequest("m03", "c1", "email", "sku-1", 1, 2500), ok, True),
        (CampaignOrderRequest("m04", "c1", "email", "sku-1", 1, 2500), ok, False),
        (CampaignOrderRequest("m05", "c1", "sms", "sku-1", 1, 2500), ok, False),
        (CampaignOrderRequest("m06", "c2", "sms", "sku-1", 1, 2500), no_opt, False),
        (CampaignOrderRequest("m07", "c2", "push", "sku-1", 1, 2500), no_opt, False),
        (CampaignOrderRequest("m08", "c3", "email", "sku-1", 1, 2500), quiet, False),
        (CampaignOrderRequest("m09", "c3", "sms", "sku-1", 1, 2500), quiet, False),
        (CampaignOrderRequest("m10", "c1", "email", "sku-1", 1, 1900), ok, False),
        (CampaignOrderRequest("m11", "c1", "sms", "sku-1", 1, 9900), ok, False),
        (CampaignOrderRequest("m12", "c2", "sms", "sku-1", 2, 1000), no_opt, False),
    )
    eval_cases = default_cases if cases is None else tuple(cases)
    if not eval_cases:
        raise CampaignCatalogError("cases must contain at least one benchmark case")

    baseline_matched = sum(1 for req, _, exp in eval_cases if (3 >= req.quantity) == exp)
    gated_matched = sum(1 for req, cons, exp in eval_cases if g.reserve_and_dispatch(req, cons).accepted == exp)
    n = len(eval_cases)
    return CampaignBenchmarkSummary(n, baseline_matched, gated_matched, round(baseline_matched / n, 4), round(gated_matched / n, 4))


if __name__ == "__main__":
    s = run_campaign_catalog_benchmark()
    print(f"baseline={s.baseline_matched}/{s.total_cases} ({s.baseline_accuracy}) -> gated={s.gated_matched}/{s.total_cases} ({s.gated_accuracy})")
