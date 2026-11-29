from types import SimpleNamespace

from hermes_runtime.native_context import attach_turn_context
from hermes_runtime.turn_context import TurnContextRuntime


def test_actual_boundary_replaces_restored_history_preserves_current_tool_protocol_and_rebuilt_clients():
    sent = []

    def client():
        return SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: sent.append(kw)))
        )

    initial = client()
    agent = SimpleNamespace(
        client=initial,
        _create_request_openai_client=lambda **kwargs: client(),
        run_conversation=lambda **kwargs: kwargs,
    )
    snapshot = {
        "context_id": "v1",
        "revision": 1,
        "user_message": "当前要求",
        "recent_events": [{"actor": "user", "kind": "user.feedback", "content": "以后默认米/秒"}],
    }
    attach_turn_context(agent, lambda: snapshot)
    assert (
        len(
            agent.run_conversation(
                user_message="当前要求", conversation_history=[{"role": "tool", "content": "BAD"}]
            )["conversation_history"]
        )
        == 1
    )
    messages = [
        {"role": "system", "content": "原生系统 " + TurnContextRuntime.instructions(snapshot)},
        {"role": "user", "content": "不应泄漏的原生全部历史"},
        {"role": "user", "content": "当前要求"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "call_1"}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "合法本轮工具结果"},
    ]
    initial.chat.completions.create(messages=messages, model="synthetic")
    assert "不应泄漏的原生全部历史" not in str(sent[-1])
    assert sent[-1]["messages"][-2:] == messages[-2:]
    assert str(sent[-1]).count("<scat_turn_context>") == 1
    snapshot = snapshot | {"context_id": "v2", "revision": 2}
    rebuilt = agent._create_request_openai_client()
    rebuilt.chat.completions.create(messages=messages, model="synthetic")
    assert agent._scat_context_receipt["context_id"] == "v2"
    assert "v2" in str(sent[-1])


def test_deepseek_sdk_extra_body_and_merged_user_message_are_projected():
    captured = []
    agent = SimpleNamespace(
        client=SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=lambda **kw: captured.append(kw))
            )
        ),
        _create_request_openai_client=lambda **kw: None,
        run_conversation=lambda **kw: kw,
    )
    snapshot = {
        "context_id": "shared",
        "revision": 1,
        "user_message": "当前要求",
        "recent_events": [],
    }
    attach_turn_context(agent, lambda: snapshot)
    agent.client.chat.completions.create(
        messages=[],
        extra_body={
            "thinking": {"type": "enabled"},
            "messages": [
                {"role": "system", "content": "system"},
                {"role": "user", "content": "旧原生历史\n\n当前要求"},
            ],
        },
    )
    actual = captured[0]["extra_body"]["messages"]
    assert actual[-1]["content"] == "当前要求"
    assert "旧原生历史" not in str(actual)
    assert captured[0]["messages"] == []
