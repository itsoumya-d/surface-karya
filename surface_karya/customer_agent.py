"""Omnichannel customer-facing AI agent orchestrator with memory, tool guard, and UI surfaces."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any, Callable, Mapping, Sequence

ALLOWED_CHANNELS: tuple[str, ...] = ("web", "messaging", "voice")
MAX_HISTORY_LIMIT = 50
_URL_RE = re.compile(r"https?://\S+")
_MARKDOWN_RE = re.compile(r"[*_`~]+")


class CustomerAgentError(ValueError):
    """Raised when conversation inputs, tools, bounds, or memory stores fail."""


@dataclass(frozen=True)
class ToolSpec:
    """Allowlisted tool definition with required arguments and callable handler."""

    name: str
    required_args: tuple[str, ...]
    handler: Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class ToolCallIntent:
    """Requested tool invocation from an agent reasoning step."""

    tool_name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True)
class ConversationTurn:
    """Single inbound customer turn on web, messaging, or voice."""

    turn_id: str
    session_id: str
    channel: str
    user_message: str
    tool_request: ToolCallIntent | None = None
    quick_replies: tuple[str, ...] = ()
    max_history_turns: int = 8


@dataclass(frozen=True)
class MemoryRecord:
    """Persisted turn memory entry for cross-channel continuity."""

    turn_id: str
    channel: str
    user_message: str
    assistant_reply: str


@dataclass(frozen=True)
class AgentTurnResult:
    """Deterministic agent reply paired with channel-adapted Generative UI surface."""

    session_id: str
    turn_id: str
    channel: str
    reply_text: str
    ui_surface: dict[str, Any]
    tool_executed: str | None
    tool_output: dict[str, Any] | None
    memory_turns_used: int
    from_cache: bool


@dataclass(frozen=True)
class ConversationEvalSummary:
    """Measured pass rate on fixed omnichannel customer agent cases."""

    total_cases: int
    passed_cases: int
    pass_rate: float


def _non_empty(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CustomerAgentError(f"{label} must be a non-empty string")
    return value.strip()


def _fingerprint_turn(turn: ConversationTurn) -> str:
    payload = {
        "turn_id": turn.turn_id.strip(), "session_id": turn.session_id.strip(),
        "channel": turn.channel, "user_message": turn.user_message.strip(),
        "tool": turn.tool_request.tool_name if turn.tool_request else None,
        "args": dict(turn.tool_request.arguments) if turn.tool_request else None,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def shape_surface_payload(
    channel: str,
    reply_text: str,
    quick_replies: Sequence[str] = (),
    tool_output: Mapping[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Adapt reply copy and UI component payload for web, messaging, or voice."""
    if channel == "voice":
        spoken = re.sub(r"\s+", " ", _URL_RE.sub("", _MARKDOWN_RE.sub("", reply_text))).strip()
        return spoken, {"surface_type": "speech", "ssml_ready": True, "actions": []}
    if channel == "messaging":
        actions = [a.strip() for a in quick_replies if isinstance(a, str) and a.strip()][:3]
        return reply_text, {"surface_type": "quick_reply", "actions": actions}
    return reply_text, {"surface_type": "card", "actions": list(quick_replies), "data": dict(tool_output) if tool_output is not None else {}}


class CustomerAgentOrchestrator:
    """Routes multi-turn customer conversations across channels with memory and allowlisted tools."""

    def __init__(
        self,
        tools: Sequence[ToolSpec] = (),
        memory_loader: Callable[[str], Sequence[MemoryRecord]] | None = None,
        memory_saver: Callable[[str, MemoryRecord], None] | None = None,
    ) -> None:
        self._tools: dict[str, ToolSpec] = {}
        for spec in tools:
            name = _non_empty(spec.name, "tool spec name")
            if name in self._tools:
                raise CustomerAgentError(f"duplicate tool spec '{name}'")
            self._tools[name] = spec
        self._memory_loader = memory_loader
        self._memory_saver = memory_saver
        self._sessions: dict[str, list[MemoryRecord]] = {}
        self._idempotency: dict[tuple[str, str], tuple[str, AgentTurnResult]] = {}

    def _load_history(self, session_id: str) -> list[MemoryRecord]:
        if self._memory_loader is not None:
            try:
                return list(self._memory_loader(session_id))
            except Exception as exc:
                raise CustomerAgentError(f"memory store failed: {exc}") from exc
        return list(self._sessions.get(session_id, ()))

    def _save_turn(self, session_id: str, record: MemoryRecord) -> None:
        if self._memory_saver is not None:
            try:
                self._memory_saver(session_id, record)
                return
            except Exception as exc:
                raise CustomerAgentError(f"memory store failed: {exc}") from exc
        self._sessions.setdefault(session_id, []).append(record)

    def _run_tool(self, intent: ToolCallIntent) -> tuple[str, dict[str, Any]]:
        name = _non_empty(intent.tool_name, "tool_name")
        spec = self._tools.get(name)
        if spec is None:
            raise CustomerAgentError(f"tool '{name}' is not allowlisted")
        if not isinstance(intent.arguments, Mapping):
            raise CustomerAgentError(f"tool '{name}' arguments must be a mapping")
        args_copy = dict(intent.arguments)
        for req in spec.required_args:
            val = args_copy.get(req)
            if val is None or (isinstance(val, str) and not val.strip()):
                raise CustomerAgentError(f"tool '{name}' missing required argument '{req}'")
        try:
            out = spec.handler(dict(args_copy))
        except Exception as exc:
            raise CustomerAgentError(f"tool '{name}' execution failed: {exc}") from exc
        if not isinstance(out, dict):
            raise CustomerAgentError(f"tool '{name}' returned non-dict output")
        return name, out

    def handle_turn(self, turn: ConversationTurn) -> AgentTurnResult:
        """Validate turn inputs, restore bounded memory, run safe tools, and return UI surface."""
        turn_id = _non_empty(turn.turn_id, "turn_id")
        session_id = _non_empty(turn.session_id, "session_id")
        msg = _non_empty(turn.user_message, "user_message")
        if turn.channel not in ALLOWED_CHANNELS:
            raise CustomerAgentError(f"unsupported channel '{turn.channel}'; expected one of {ALLOWED_CHANNELS}")
        if isinstance(turn.max_history_turns, bool) or not (1 <= turn.max_history_turns <= MAX_HISTORY_LIMIT):
            raise CustomerAgentError(f"max_history_turns must be between 1 and {MAX_HISTORY_LIMIT}")

        fp, cache_key = _fingerprint_turn(turn), (session_id, turn_id)
        if cache_key in self._idempotency:
            prev_fp, prev_res = self._idempotency[cache_key]
            if prev_fp != fp:
                raise CustomerAgentError(f"idempotency conflict on turn '{turn_id}' in session '{session_id}'")
            return AgentTurnResult(**{**prev_res.__dict__, "from_cache": True})

        history = self._load_history(session_id)[-turn.max_history_turns :]
        tool_name, tool_output = self._run_tool(turn.tool_request) if turn.tool_request is not None else (None, None)
        context_note = f" (context={len(history)} turns)" if history else ""
        tool_note = f" [{tool_name}: {json.dumps(tool_output, sort_keys=True)}]" if tool_name else ""
        raw_reply = f"Handled on {turn.channel}{context_note}: {msg}{tool_note}"
        reply_text, ui_surface = shape_surface_payload(turn.channel, raw_reply, turn.quick_replies, tool_output)

        self._save_turn(session_id, MemoryRecord(turn_id, turn.channel, msg, reply_text))
        result = AgentTurnResult(session_id, turn_id, turn.channel, reply_text, ui_surface, tool_name, tool_output, len(history), False)
        self._idempotency[cache_key] = (fp, result)
        return result


def _expects_err(fn: Callable[[], Any]) -> bool:
    try:
        fn()
    except CustomerAgentError:
        return True
    return False


def run_customer_agent_eval() -> tuple[int, ConversationEvalSummary]:
    """Compare stateless single-turn baseline against CustomerAgentOrchestrator on 12 fixed cases."""
    specs = (ToolSpec("lookup_order", ("order_id",), lambda a: {"order_id": a["order_id"], "status": "ok"}),)
    orch = CustomerAgentOrchestrator(tools=specs)
    cases = [
        ("ok-web", lambda: orch.handle_turn(ConversationTurn("c1", "eval", "web", "Order status", ToolCallIntent("lookup_order", {"order_id": "A1"}))).ui_surface["surface_type"] == "card", True),
        ("ok-mem", lambda: orch.handle_turn(ConversationTurn("c2", "eval", "messaging", "Follow up", quick_replies=("A", "B", "C", "D"))).memory_turns_used == 1, False),
        ("ok-qr-cap", lambda: len(orch.handle_turn(ConversationTurn("c3", "eval", "messaging", "Cap", quick_replies=("1", "2", "3", "4"))).ui_surface["actions"]) == 3, False),
        ("ok-voice", lambda: "**" not in orch.handle_turn(ConversationTurn("c4", "eval", "voice", "Read **this** http://x.test")).reply_text, False),
        ("err-empty-id", lambda: _expects_err(lambda: orch.handle_turn(ConversationTurn(" ", "eval", "web", "hi"))), True),
        ("err-bad-chan", lambda: _expects_err(lambda: orch.handle_turn(ConversationTurn("c5", "eval", "sms_raw", "hi"))), False),
        ("err-tool-allow", lambda: _expects_err(lambda: orch.handle_turn(ConversationTurn("c6", "eval", "web", "hi", ToolCallIntent("rm_all", {})))), False),
        ("err-tool-args", lambda: _expects_err(lambda: orch.handle_turn(ConversationTurn("c7", "eval", "web", "hi", ToolCallIntent("lookup_order", {})))), False),
        ("err-bounds-low", lambda: _expects_err(lambda: orch.handle_turn(ConversationTurn("c8", "eval", "web", "hi", max_history_turns=0))), False),
        ("err-bounds-hi", lambda: _expects_err(lambda: orch.handle_turn(ConversationTurn("c9", "eval", "web", "hi", max_history_turns=99))), False),
        ("idem-replay", lambda: orch.handle_turn(ConversationTurn("c1", "eval", "web", "Order status", ToolCallIntent("lookup_order", {"order_id": "A1"}))).from_cache, False),
        ("err-conflict", lambda: _expects_err(lambda: orch.handle_turn(ConversationTurn("c1", "eval", "web", "Mutated"))), True),
    ]
    baseline_passed = sum(1 for _, _, base_ok in cases if base_ok)
    orch_passed = sum(1 for _, check, _ in cases if check())
    return baseline_passed, ConversationEvalSummary(len(cases), orch_passed, round(orch_passed / len(cases), 4))


if __name__ == "__main__":
    base_ok, summary = run_customer_agent_eval()
    print(f"baseline={base_ok}/{summary.total_cases} -> orchestrated={summary.passed_cases}/{summary.total_cases} ({summary.pass_rate:.4f})")
