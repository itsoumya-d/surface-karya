"""Self-service service catalog, golden-path provisioning guardrails, and adoption telemetry."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Callable, Optional


_SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{1,48}[a-z0-9]$")


class CatalogValidationError(ValueError):
    """Raised when a service template, provisioning request, or hook fails validation."""


@dataclass(frozen=True)
class ServiceTemplate:
    """Golden-path service template encoding runtime, required CI/SLO checks, and replica caps."""

    template_id: str
    runtime: str
    required_checks: tuple[str, ...]
    min_slo_percent: float = 99.9
    max_replicas: int = 10


@dataclass(frozen=True)
class ProvisionRequest:
    """Idempotent request from an engineering team to provision a service from a golden template."""

    service_name: str
    owner_team: str
    template_id: str
    target_slo_percent: float
    replicas: int
    telemetry_enabled: bool = True


@dataclass(frozen=True)
class ProvisioningPlan:
    """Validated service provisioning plan with deterministic audit digest."""

    service_name: str
    owner_team: str
    template_id: str
    runtime: str
    replicas: int
    target_slo_percent: float
    telemetry_enabled: bool
    applied_checks: tuple[str, ...]
    golden_path_compliant: bool
    audit_digest: str


@dataclass(frozen=True)
class AdoptionMetrics:
    """Aggregate platform adoption and golden-path compliance summary."""

    total_services: int
    golden_path_count: int
    golden_path_rate: float


class SelfServiceCatalog:
    """Registry of golden-path service templates, provisioned services, and adoption metrics."""

    def __init__(self) -> None:
        self._templates: dict[str, ServiceTemplate] = {}
        self._services: dict[str, ProvisioningPlan] = {}

    def register_template(self, template: ServiceTemplate) -> None:
        if not template.template_id.strip() or not template.runtime.strip():
            raise CatalogValidationError("template_id and runtime must be non-empty")
        if not (90.0 <= template.min_slo_percent <= 100.0):
            raise CatalogValidationError("min_slo_percent must be in [90.0, 100.0]")
        if template.max_replicas < 1:
            raise CatalogValidationError("max_replicas must be >= 1")
        self._templates[template.template_id.strip()] = template

    def provision(
        self,
        req: ProvisionRequest,
        apply_hook: Optional[Callable[[ProvisioningPlan], None]] = None,
    ) -> ProvisioningPlan:
        if not req.service_name.strip() or not req.owner_team.strip():
            raise CatalogValidationError("service_name and owner_team must be non-empty")
        svc = req.service_name.strip()
        if not _SLUG_RE.match(svc):
            raise CatalogValidationError(f"service_name '{svc}' must be lowercase alphanumeric with hyphens")

        tpl = self._templates.get(req.template_id.strip())
        if tpl is None:
            raise CatalogValidationError(f"unknown or unregistered template_id: '{req.template_id}' (register registered template first)")
        if req.replicas < 1 or req.replicas > tpl.max_replicas:
            raise CatalogValidationError(f"replicas {req.replicas} violates template max_replicas={tpl.max_replicas}")
        if req.target_slo_percent < tpl.min_slo_percent or req.target_slo_percent > 100.0:
            raise CatalogValidationError(f"target_slo_percent {req.target_slo_percent} below template minimum {tpl.min_slo_percent}")

        compliant = bool(req.telemetry_enabled and tpl.required_checks)
        payload = {
            "service_name": svc,
            "owner_team": req.owner_team.strip(),
            "template_id": tpl.template_id,
            "runtime": tpl.runtime,
            "replicas": req.replicas,
            "target_slo_percent": req.target_slo_percent,
            "telemetry_enabled": req.telemetry_enabled,
            "checks": list(tpl.required_checks),
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        plan = ProvisioningPlan(
            service_name=svc,
            owner_team=req.owner_team.strip(),
            template_id=tpl.template_id,
            runtime=tpl.runtime,
            replicas=req.replicas,
            target_slo_percent=req.target_slo_percent,
            telemetry_enabled=req.telemetry_enabled,
            applied_checks=tpl.required_checks,
            golden_path_compliant=compliant,
            audit_digest=digest,
        )

        existing = self._services.get(svc)
        if existing is not None and existing.audit_digest == plan.audit_digest:
            return existing

        if apply_hook is not None:
            try:
                apply_hook(plan)
            except Exception as exc:
                raise CatalogValidationError(f"provisioner hook failed: {exc}") from exc

        self._services[svc] = plan
        return plan

    def measure_adoption(self) -> AdoptionMetrics:
        total = len(self._services)
        compliant = sum(1 for p in self._services.values() if p.golden_path_compliant)
        rate = round(compliant / total, 4) if total else 0.0
        return AdoptionMetrics(total, compliant, rate)
