"""Tests for cross-session resilient workflow recovery in surface_karya."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from surface_karya import RecoveryError, ResilientSessionRunner, ToolStepSpec, run_resilient_session


def test_normal_case_executes_steps_and_persists_checkpoint(tmp_path: Path) -> None:
    ckpt = tmp_path / "sess.json"
    steps = [
        ToolStepSpec("s1", "fetch_context", {"topic": "brief"}, fallback_tool="fetch_cache"),
        ToolStepSpec("s2", "draft_plan", {"format": "json"}),
    ]
    registry = {
        "fetch_context": lambda p: {"summary": f"ok:{p['topic']}"},
        "fetch_cache": lambda p: {"summary": "cached"},
        "draft_plan": lambda p: {"plan": p["format"]},
    }
    state = run_resilient_session("sess-1", steps, registry, checkpoint_path=ckpt)
    assert state.status == "completed"
    assert state.completed_steps == ("s1", "s2")
    assert state.fallbacks_used == ()
    assert len(state.completed_steps) == len(state.results)
    assert json.loads(ckpt.read_text(encoding="utf-8"))["completed_steps"] == ["s1", "s2"]


def test_empty_input_raises_clear_error() -> None:
    reg = {"noop": lambda p: {"ok": True}}
    with pytest.raises(RecoveryError, match="session_id"):
        run_resilient_session("   ", [ToolStepSpec("s1", "noop", {})], reg)
    with pytest.raises(RecoveryError, match="at least one step"):
        run_resilient_session("sess-empty", [], reg)


def test_malformed_input_and_corrupt_checkpoint_raise(tmp_path: Path) -> None:
    reg = {"noop": lambda p: {"ok": True}}
    with pytest.raises(RecoveryError, match="max_retries"):
        run_resilient_session("sess-bad", [ToolStepSpec("s1", "noop", {}, max_retries=-1)], reg)
    with pytest.raises(RecoveryError, match="duplicate step_id"):
        run_resilient_session("sess-dup", [ToolStepSpec("s1", "noop", {}), ToolStepSpec("s1", "noop", {})], reg)
    bad_ckpt = tmp_path / "corrupt.json"
    bad_ckpt.write_text("{not json", encoding="utf-8")
    with pytest.raises(RecoveryError, match="corrupt checkpoint"):
        run_resilient_session("sess-bad-file", [ToolStepSpec("s1", "noop", {})], reg, checkpoint_path=bad_ckpt)


def test_boundary_retries_and_primary_to_fallback_switch() -> None:
    calls = {"primary": 0}

    def flaky(payload: dict[str, object]) -> dict[str, object]:
        calls["primary"] += 1
        if calls["primary"] < 2:
            raise RuntimeError("transient timeout")
        return {"source": "primary", "id": payload["id"]}

    runner = ResilientSessionRunner({
        "flaky": flaky,
        "always_fail": lambda _p: (_ for _ in ()).throw(RuntimeError("rate limited")),
        "backup": lambda _p: {"source": "backup"},
    })
    res = runner.run("sess-b", [
        ToolStepSpec("s1", "flaky", {"id": 1}, max_retries=1),
        ToolStepSpec("s2", "always_fail", {}, fallback_tool="backup", max_retries=0),
    ])
    assert res.attempts_by_step["s1"] == 2
    assert res.fallbacks_used == ("s2",)
    assert res.results["s2"]["source"] == "backup"


def test_dependency_failure_triggers_rollback_and_cross_session_resume(tmp_path: Path) -> None:
    ckpt, ckpt2 = tmp_path / "r1.json", tmp_path / "r2.json"
    rolled_back: list[str] = []
    s1_calls = {"count": 0}

    def step1(_p: dict[str, object]) -> dict[str, object]:
        s1_calls["count"] += 1
        return {"created": "draft-1"}

    failing = {"create": step1, "pub": lambda _p: (_ for _ in ()).throw(TimeoutError("upstream unavailable"))}
    with pytest.raises(RecoveryError, match="upstream unavailable"):
        run_resilient_session(
            "s-rb", [ToolStepSpec("s1", "create", {}, compensatable=True), ToolStepSpec("s2", "pub", {})],
            failing, checkpoint_path=ckpt, compensators={"s1": lambda r: rolled_back.append(str(r["created"]))},
        )
    assert rolled_back == ["draft-1"]

    s1_calls["count"] = 0
    run_resilient_session("s-res", [ToolStepSpec("s1", "create", {})], failing, checkpoint_path=ckpt2)
    resumed = run_resilient_session(
        "s-res", [ToolStepSpec("s1", "create", {}), ToolStepSpec("s2", "pub", {})],
        {"create": step1, "pub": lambda _p: {"published": True}}, checkpoint_path=ckpt2,
    )
    assert s1_calls["count"] == 1
    assert resumed.completed_steps == ("s1", "s2")


def test_invariant_property_digest_and_12_case_eval() -> None:
    cases = [
        ("ok", True, False), ("retry_once", True, False), ("fallback_ok", True, True),
        ("retry_then_fallback", True, True), ("fatal_no_fallback", False, False),
        ("fatal_after_retry", False, False), ("missing_tool", False, False),
        ("multi_clean", True, False), ("multi_fallback", True, True),
        ("boundary_zero_retry", False, False), ("non_dict_output", False, False),
        ("empty_payload_ok", True, False),
    ]
    passed = 0
    for name, ok, fb in cases:
        attempts = {"n": 0}

        def primary(p: dict[str, object], cname: str = name, ctr: dict[str, int] = attempts) -> dict[str, object]:
            ctr["n"] += 1
            if cname in ("retry_once", "retry_then_fallback") and ctr["n"] == 1:
                raise RuntimeError("blip")
            if cname in ("fallback_ok", "retry_then_fallback", "fatal_no_fallback", "fatal_after_retry", "multi_fallback", "boundary_zero_retry"):
                raise RuntimeError("down")
            if cname == "non_dict_output":
                return "bad"  # type: ignore[return-value]
            return {"case": cname, "ok": p is not None}

        reg = {"primary": primary, "fallback": lambda _p: {"recovered": True}}
        if name == "missing_tool":
            spec = [ToolStepSpec("s1", "unknown_tool", {})]
        elif name in ("multi_clean", "multi_fallback"):
            spec = [ToolStepSpec("s1", "primary", {}, fallback_tool="fallback" if name == "multi_fallback" else None), ToolStepSpec("s2", "fallback", {})]
        else:
            spec = [ToolStepSpec("s1", "primary", {}, fallback_tool="fallback" if fb else None, max_retries=1 if "retry" in name else 0)]
        try:
            out = run_resilient_session(f"eval-{name}", spec, reg)
            replay = run_resilient_session(f"eval-{name}", spec, {"primary": primary, "fallback": lambda _p: {"recovered": True}}) if name == "ok" else out
            if ok and bool(out.fallbacks_used) == fb and len(out.audit_digest) == 64 and out.audit_digest == replay.audit_digest:
                passed += 1
        except RecoveryError:
            if not ok:
                passed += 1
    assert passed == len(cases) == 12
