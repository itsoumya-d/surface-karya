import pytest

from surface_karya.customer_agent import (
    ConversationTurn,
    CustomerAgentError,
    CustomerAgentOrchestrator,
    ToolCallIntent,
    ToolSpec,
    run_customer_agent_eval,
)


def _sample_tools():
    calls = []
    def lookup_order(args):
        calls.append(("lookup_order", dict(args)))
        return {"order_id": args["order_id"], "status": "dispatched"}
    def book_slot(args):
        calls.append(("book_slot", dict(args)))
        return {"slot_id": f"slot-{args['branch']}", "confirmed": True}
    return (
        ToolSpec("lookup_order", required_args=("order_id",), handler=lookup_order),
        ToolSpec("book_slot", required_args=("branch", "date"), handler=book_slot),
    ), calls


def test_normal_multiturn_omnichannel_orchestration_and_tool_use():
    specs, calls = _sample_tools()
    agent = CustomerAgentOrchestrator(tools=specs)
    t1 = agent.handle_turn(ConversationTurn("t1", "sess-42", "web", "Check order ORD-771", ToolCallIntent("lookup_order", {"order_id": "ORD-771"})))
    assert t1.tool_executed == "lookup_order" and t1.tool_output["status"] == "dispatched"
    assert t1.ui_surface["surface_type"] == "card" and t1.memory_turns_used == 0
    t2 = agent.handle_turn(ConversationTurn("t2", "sess-42", "messaging", "Confirm **visit**", quick_replies=("A", "B", "C", "D")))
    assert t2.memory_turns_used == 1 and t2.ui_surface["surface_type"] == "quick_reply" and len(t2.ui_surface["actions"]) == 3
    t3 = agent.handle_turn(ConversationTurn("t3", "sess-42", "voice", "Repeat status **now** https://example.com/1"))
    assert t3.ui_surface["surface_type"] == "speech" and "**" not in t3.reply_text and "https" not in t3.reply_text
    assert len(calls) == 1


@pytest.mark.parametrize("session_id,turn_id,msg", [("", "t1", "hi"), ("s1", "  ", "hi"), ("s1", "t1", "\n\t")])
def test_rejects_empty_session_turn_or_message(session_id, turn_id, msg):
    agent = CustomerAgentOrchestrator(tools=_sample_tools()[0])
    with pytest.raises(CustomerAgentError):
        agent.handle_turn(ConversationTurn(turn_id=turn_id, session_id=session_id, channel="web", user_message=msg))


def test_rejects_malformed_channel_tool_and_missing_args():
    agent = CustomerAgentOrchestrator(tools=_sample_tools()[0])
    with pytest.raises(CustomerAgentError, match="channel"):
        agent.handle_turn(ConversationTurn("t1", "s1", "fax", "hello"))
    with pytest.raises(CustomerAgentError, match="allowlisted"):
        agent.handle_turn(ConversationTurn("t2", "s1", "web", "run", ToolCallIntent("drop_db", {})))
    with pytest.raises(CustomerAgentError, match="required"):
        agent.handle_turn(ConversationTurn("t3", "s1", "web", "book", ToolCallIntent("book_slot", {"branch": "west"})))


def test_boundary_max_history_turns_and_invalid_bounds():
    agent = CustomerAgentOrchestrator(tools=_sample_tools()[0])
    for idx in range(4):
        res = agent.handle_turn(ConversationTurn(f"t-{idx}", "s-bound", "web", f"msg {idx}", max_history_turns=1))
        assert res.memory_turns_used == min(idx, 1)
    for bad in (0, -2, 51, True):
        with pytest.raises(CustomerAgentError, match="max_history_turns"):
            agent.handle_turn(ConversationTurn("t-bad", "s-bound", "web", "hi", max_history_turns=bad))


def test_dependency_failure_raises_clear_error_from_memory_or_tool():
    agent_bad_tool = CustomerAgentOrchestrator(tools=(ToolSpec("lookup_order", ("order_id",), lambda _: (_ for _ in ()).throw(TimeoutError("upstream timeout"))),))
    with pytest.raises(CustomerAgentError, match="lookup_order.*upstream timeout"):
        agent_bad_tool.handle_turn(ConversationTurn("t1", "s1", "web", "status", ToolCallIntent("lookup_order", {"order_id": "1"})))
    agent_bad_mem = CustomerAgentOrchestrator(tools=_sample_tools()[0], memory_loader=lambda _: (_ for _ in ()).throw(RuntimeError("postgres down")))
    with pytest.raises(CustomerAgentError, match="memory store failed"):
        agent_bad_mem.handle_turn(ConversationTurn("t1", "s1", "web", "hello"))


def test_invariant_idempotent_retry_and_no_input_mutation():
    specs, calls = _sample_tools()
    agent = CustomerAgentOrchestrator(tools=specs)
    raw_args = {"branch": "north", "date": "2026-12-09"}
    turn = ConversationTurn("t-idem", "s-idem", "web", "Book slot", ToolCallIntent("book_slot", raw_args))
    first, second = agent.handle_turn(turn), agent.handle_turn(turn)
    assert not first.from_cache and second.from_cache and first.tool_output == second.tool_output
    assert len(calls) == 1 and raw_args == {"branch": "north", "date": "2026-12-09"}
    with pytest.raises(CustomerAgentError, match="conflict"):
        agent.handle_turn(ConversationTurn("t-idem", "s-idem", "web", "Different text"))


def test_customer_agent_eval_suite_improves_over_baseline():
    baseline_passed, orchestrated_summary = run_customer_agent_eval()
    assert orchestrated_summary.total_cases == 12 and baseline_passed < orchestrated_summary.passed_cases
    assert orchestrated_summary.passed_cases == 12 and orchestrated_summary.pass_rate == 1.0
