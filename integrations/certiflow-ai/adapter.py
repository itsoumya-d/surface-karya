"""Public HTTP REST adapter combining surface-karya UI verification with certiflow-ai."""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from surface_karya.verify_repair import verify_output  # noqa: E402


class CertiFlowBridgeError(RuntimeError):
    """Raised when certiflow-ai config, inputs, or public HTTP endpoints fail."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class SurfaceComplianceReport:
    ui_score: int
    ui_passed: bool
    control_id: str
    control_status: str
    export_score: int
    failing_controls: int
    approved: bool
    blocked_reasons: tuple[str, ...]


class CertiFlowClient:
    """HTTP client calling certiflow-ai GET /api/health, POST /api/verify, GET /api/export."""

    def __init__(self, base_url: str, *, timeout_s: float = 5.0) -> None:
        cleaned = (base_url or "").strip().rstrip("/")
        parsed = urllib.parse.urlparse(cleaned)
        if not cleaned or parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise CertiFlowBridgeError("INVALID_CONFIG", "base_url must be a valid http(s) URL.")
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or timeout_s <= 0:
            raise CertiFlowBridgeError("INVALID_CONFIG", "timeout_s must be > 0.")
        self.base_url = cleaned
        self.timeout_s = float(timeout_s)

    def _opener_for(self, url: str) -> urllib.request.OpenerDirector:
        host = urllib.parse.urlparse(url).hostname
        if host in {"127.0.0.1", "localhost"}:
            return urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return urllib.request.build_opener()

    def _request_json(
        self, method: str, route: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        url = f"{self.base_url}{route}"
        headers: dict[str, str] = {"Accept": "application/json"}
        data: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener_for(url).open(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise CertiFlowBridgeError(
                "API_ERROR", f"certiflow-ai {method} {route} returned HTTP {exc.code}."
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise CertiFlowBridgeError(
                "API_ERROR", f"certiflow-ai {method} {route} failed: {exc}"
            ) from exc

        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise CertiFlowBridgeError(
                "MALFORMED_RESPONSE", f"certiflow-ai {route} returned invalid JSON."
            ) from exc
        if not isinstance(parsed, dict):
            raise CertiFlowBridgeError(
                "MALFORMED_RESPONSE", f"certiflow-ai {route} must return a JSON object."
            )
        return parsed

    def health(self) -> dict[str, Any]:
        """Calls GET /api/health."""
        res = self._request_json("GET", "/api/health")
        if "status" not in res:
            raise CertiFlowBridgeError("MALFORMED_RESPONSE", "/api/health missing 'status'.")
        return res

    def verify_control(
        self,
        control_id: str,
        control_name: str,
        *,
        workflow_type: str | None = None,
        config_data: str | None = None,
    ) -> dict[str, Any]:
        """Calls POST /api/verify with a control verification payload."""
        cid = (control_id or "").strip()
        cname = (control_name or "").strip()
        if not cid or not cname:
            raise CertiFlowBridgeError(
                "INVALID_CONFIG", "control_id and control_name must be non-empty."
            )
        body: dict[str, Any] = {"controlId": cid, "controlName": cname}
        if workflow_type:
            body["workflowType"] = workflow_type
        if config_data:
            body["configData"] = config_data
        res = self._request_json("POST", "/api/verify", body)
        if "status" not in res:
            raise CertiFlowBridgeError("MALFORMED_RESPONSE", "/api/verify missing 'status'.")
        return res

    def export_report(self, *, framework: str | None = None) -> dict[str, Any]:
        """Calls GET /api/export and returns normalized compliance summary data."""
        qs = f"?framework={urllib.parse.quote(framework)}" if framework else ""
        res = self._request_json("GET", f"/api/export{qs}")
        summary = res.get("complianceSummary")
        if not isinstance(summary, dict) or "overallScore" not in summary:
            raise CertiFlowBridgeError(
                "MALFORMED_RESPONSE", "/api/export missing complianceSummary.overallScore."
            )
        return res


def evaluate_surface_compliance(
    surface_payload: dict[str, Any],
    control_id: str,
    control_name: str,
    client: CertiFlowClient,
    *,
    workflow_type: str | None = None,
    config_data: str | None = None,
    min_compliance_score: int = 80,
) -> SurfaceComplianceReport:
    """Evaluates UI rubric compliance alongside certiflow-ai control verification & export gates."""
    ui_res = verify_output(surface_payload)
    health = client.health()
    verify_res = client.verify_control(
        control_id, control_name, workflow_type=workflow_type, config_data=config_data
    )
    export_res = client.export_report()
    summary = export_res["complianceSummary"]

    control_status = str(verify_res["status"]).strip().lower()
    export_score = int(summary["overallScore"])
    failing_controls = int(summary.get("failingControls", 0))
    health_status = str(health["status"]).strip().lower()

    blocked: list[str] = []
    if not ui_res.passed:
        blocked.append(f"ui_rubric_failed:{ui_res.score}")
    if health_status not in {"ok", "healthy"}:
        blocked.append(f"certiflow_unhealthy:{health_status}")
    if control_status != "pass":
        blocked.append(f"control_verification_failed:{control_status}")
    if export_score < int(min_compliance_score):
        blocked.append(f"export_score_below_threshold:{export_score}")
    if failing_controls > 0:
        blocked.append(f"open_failing_controls:{failing_controls}")

    return SurfaceComplianceReport(
        ui_score=ui_res.score,
        ui_passed=ui_res.passed,
        control_id=control_id,
        control_status=control_status,
        export_score=export_score,
        failing_controls=failing_controls,
        approved=len(blocked) == 0,
        blocked_reasons=tuple(blocked),
    )


def evaluate_certiflow_suite(
    fixture: dict[str, Any], client: CertiFlowClient
) -> dict[str, Any]:
    """Compares UI-only rubric gating against combined UI + certiflow-ai compliance gating."""
    min_score = int(fixture.get("minComplianceScore", 80))
    cases = list(fixture.get("cases") or [])
    ui_only_correct = 0
    combined_correct = 0
    results: list[dict[str, Any]] = []

    for case in cases:
        case_id = str(case["caseId"])
        expect_approved = bool(case.get("expectApproved", False))
        report = evaluate_surface_compliance(
            dict(case["surfacePayload"]),
            str(case["controlId"]),
            str(case["controlName"]),
            client,
            workflow_type=case.get("workflowType"),
            config_data=case.get("configData"),
            min_compliance_score=min_score,
        )
        if report.ui_passed == expect_approved:
            ui_only_correct += 1
        if report.approved == expect_approved:
            combined_correct += 1
        results.append(
            {
                "case_id": case_id,
                "ui_score": report.ui_score,
                "export_score": report.export_score,
                "control_status": report.control_status,
                "approved": report.approved,
                "blocked_reasons": list(report.blocked_reasons),
            }
        )

    total = len(cases) or 1
    return {
        "total": len(cases),
        "ui_only_correct": ui_only_correct,
        "combined_correct": combined_correct,
        "ui_only_accuracy": round(ui_only_correct / total, 4),
        "combined_accuracy": round(combined_correct / total, 4),
        "results": results,
    }
