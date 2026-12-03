"""Cross-session resilient workflow runner with retry, fallback, and compensation."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

ToolFn = Callable[[dict[str, Any]], dict[str, Any]]
CompensatorFn = Callable[[dict[str, Any]], None]


class RecoveryError(ValueError):
    """Raised on invalid step specs, checkpoint errors, or unrecoverable tool failure."""

    def __init__(self, message: str, step_id: str | None = None) -> None:
        super().__init__(message)
        self.step_id = step_id


@dataclass(frozen=True)
class ToolStepSpec:
    """Declarative workflow step with retry ceiling and optional fallback tool."""

    step_id: str
    primary_tool: str
    payload: dict[str, Any]
    fallback_tool: str | None = None
    max_retries: int = 1
    compensatable: bool = False


@dataclass(frozen=True)
class SessionCheckpoint:
    """Serializable cross-session state with deterministic SHA-256 audit digest."""

    session_id: str
    status: str
    completed_steps: tuple[str, ...]
    results: dict[str, dict[str, Any]]
    attempts_by_step: dict[str, int]
    fallbacks_used: tuple[str, ...]
    audit_digest: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "status": self.status,
            "completed_steps": list(self.completed_steps),
            "results": self.results,
            "attempts_by_step": self.attempts_by_step,
            "fallbacks_used": list(self.fallbacks_used),
            "audit_digest": self.audit_digest,
        }


def _compute_digest(
    session_id: str, status: str, completed: Sequence[str],
    attempts: Mapping[str, int], fallbacks: Sequence[str], results: Mapping[str, dict[str, Any]],
) -> str:
    body = json.dumps(
        {
            "session_id": session_id, "status": status, "completed": list(completed),
            "attempts": dict(attempts), "fallbacks": list(fallbacks),
            "results": {k: sorted(results[k].keys()) for k in completed if k in results},
        },
        sort_keys=True,
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class ResilientSessionRunner:
    """Executes multi-step agent tool plans with retries, fallbacks, and disk checkpoints."""

    def __init__(
        self,
        tool_registry: Mapping[str, ToolFn],
        compensators: Mapping[str, CompensatorFn] | None = None,
    ) -> None:
        if not isinstance(tool_registry, Mapping) or not tool_registry:
            raise RecoveryError("tool_registry must be a non-empty mapping of callables")
        for name, fn in tool_registry.items():
            if not isinstance(name, str) or not name.strip() or not callable(fn):
                raise RecoveryError(f"Tool '{name}' must map to a callable")
        self._tools = dict(tool_registry)
        self._compensators = dict(compensators or {})

    def run(
        self,
        session_id: str,
        steps: Sequence[ToolStepSpec],
        checkpoint_path: Path | str | None = None,
        rollback_on_fatal: bool = True,
    ) -> SessionCheckpoint:
        if not isinstance(session_id, str) or not session_id.strip():
            raise RecoveryError("session_id must be a non-empty string")
        if not steps:
            raise RecoveryError("steps must contain at least one step")
        seen: set[str] = set()
        for step in steps:
            if not step.step_id.strip() or step.step_id in seen:
                raise RecoveryError(f"Invalid or duplicate step_id '{step.step_id}'", step.step_id)
            seen.add(step.step_id)
            if step.max_retries < 0 or not isinstance(step.payload, dict):
                raise RecoveryError("max_retries must be >= 0 and payload must be dict", step.step_id)

        ckpt_file = Path(checkpoint_path) if checkpoint_path else None
        completed, results, attempts, fallbacks = self._load_checkpoint(ckpt_file, session_id)
        executed_now: list[ToolStepSpec] = []

        for step in steps:
            if step.step_id in results:
                continue
            out, used_fb, step_attempts = self._run_step(step, results, executed_now, rollback_on_fatal)
            completed.append(step.step_id)
            results[step.step_id] = out
            attempts[step.step_id] = step_attempts
            if used_fb:
                fallbacks.append(step.step_id)
            if step.compensatable:
                executed_now.append(step)
            self._save_checkpoint(ckpt_file, session_id, "in_progress", completed, results, attempts, fallbacks)

        final_state = self._build_state(session_id, "completed", completed, results, attempts, fallbacks)
        self._save_checkpoint(ckpt_file, session_id, "completed", completed, results, attempts, fallbacks)
        return final_state

    def _run_step(
        self, step: ToolStepSpec, results: dict[str, dict[str, Any]],
        executed_now: list[ToolStepSpec], rollback_on_fatal: bool,
    ) -> tuple[dict[str, Any], bool, int]:
        primary = self._tools.get(step.primary_tool)
        if primary is None:
            self._rollback(executed_now, results, rollback_on_fatal)
            raise RecoveryError(f"Primary tool '{step.primary_tool}' is not registered", step.step_id)
        last_err: Exception | None = None
        tries = 0
        for _ in range(step.max_retries + 1):
            tries += 1
            try:
                res = primary(step.payload)
                if not isinstance(res, dict):
                    raise TypeError(f"Tool '{step.primary_tool}' must return dict")
                return res, False, tries
            except Exception as exc:
                last_err = exc
        if step.fallback_tool:
            fb = self._tools.get(step.fallback_tool)
            if fb is None:
                self._rollback(executed_now, results, rollback_on_fatal)
                raise RecoveryError(f"Fallback tool '{step.fallback_tool}' is not registered", step.step_id)
            tries += 1
            try:
                res = fb(step.payload)
                if not isinstance(res, dict):
                    raise TypeError(f"Fallback '{step.fallback_tool}' must return dict")
                return res, True, tries
            except Exception as exc:
                last_err = exc
        self._rollback(executed_now, results, rollback_on_fatal)
        raise RecoveryError(f"Step '{step.step_id}' failed after {tries} attempts: {last_err}", step.step_id)

    def _rollback(self, executed: list[ToolStepSpec], results: dict[str, dict[str, Any]], enabled: bool) -> None:
        if not enabled:
            return
        for step in reversed(executed):
            comp = self._compensators.get(step.step_id)
            if comp is not None and step.step_id in results:
                comp(results[step.step_id])

    def _load_checkpoint(
        self, path: Path | None, session_id: str
    ) -> tuple[list[str], dict[str, dict[str, Any]], dict[str, int], list[str]]:
        if path is None or not path.exists():
            return [], {}, {}, []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RecoveryError(f"Unable to load corrupt checkpoint '{path}': {exc}") from exc
        if not isinstance(raw, dict) or raw.get("session_id") != session_id:
            raise RecoveryError(f"Checkpoint '{path}' is invalid or belongs to another session")
        return (
            list(raw.get("completed_steps", [])),
            dict(raw.get("results", {})),
            dict(raw.get("attempts_by_step", {})),
            list(raw.get("fallbacks_used", [])),
        )

    def _save_checkpoint(
        self, path: Path | None, session_id: str, status: str,
        completed: list[str], results: dict[str, dict[str, Any]], attempts: dict[str, int], fallbacks: list[str],
    ) -> None:
        if path is None:
            return
        state = self._build_state(session_id, status, completed, results, attempts, fallbacks)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state.to_dict(), indent=2), encoding="utf-8")

    def _build_state(
        self, session_id: str, status: str,
        completed: list[str], results: dict[str, dict[str, Any]], attempts: dict[str, int], fallbacks: list[str],
    ) -> SessionCheckpoint:
        return SessionCheckpoint(
            session_id=session_id, status=status, completed_steps=tuple(completed),
            results=results, attempts_by_step=attempts, fallbacks_used=tuple(fallbacks),
            audit_digest=_compute_digest(session_id, status, completed, attempts, fallbacks, results),
        )


def run_resilient_session(
    session_id: str,
    steps: Sequence[ToolStepSpec],
    tool_registry: Mapping[str, ToolFn],
    checkpoint_path: Path | str | None = None,
    compensators: Mapping[str, CompensatorFn] | None = None,
    rollback_on_fatal: bool = True,
) -> SessionCheckpoint:
    """Execute or resume a durable multi-step tool session with automatic fallback routing."""
    return ResilientSessionRunner(tool_registry, compensators).run(
        session_id, steps, checkpoint_path=checkpoint_path, rollback_on_fatal=rollback_on_fatal
    )
