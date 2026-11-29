"""Override native restored history at the actual provider boundary, including client rebuilds."""

from hermes_runtime.turn_context import TurnContextRuntime, digest


def attach_turn_context(
    agent, load, *, audit=None, input_projection=None, on_projected=None, on_finished=None
):
    original_run = agent.run_conversation
    original_factory = agent._create_request_openai_client
    initial_instructions = TurnContextRuntime.instructions(load())

    def instrument(client):
        create = client.chat.completions.create
        cursor = create
        while cursor is not None:
            if getattr(cursor, "_scat_turn_context", None) is load:
                return client
            cursor = getattr(cursor, "__wrapped__", None)

        def projected(**kwargs):
            if audit is not None:
                audit(kwargs)
            snapshot = load()
            extra = kwargs.get("extra_body") or {}
            # Pinned Hermes bypasses the SDK's transform with messages in
            # extra_body and a deliberately empty top-level messages list.
            messages = extra.get("messages", kwargs.get("messages", []))
            boundary = max(
                (
                    i
                    for i, m in enumerate(messages)
                    if m.get("role") == "user"
                    and isinstance(m.get("content"), str)
                    and (
                        m["content"] == snapshot["user_message"]
                        or m["content"].endswith("\n\n" + snapshot["user_message"])
                    )
                ),
                default=None,
            )
            if boundary is None:
                raise ValueError("native_current_user_message_unavailable")
            systems = [dict(m) for m in messages[:boundary] if m.get("role") == "system"]
            for message in systems:
                message["content"] = str(message.get("content", "")).replace(
                    initial_instructions, ""
                )
            if systems:
                systems[0]["content"] += "\n" + TurnContextRuntime.instructions(snapshot)
            else:
                systems = [{"role": "system", "content": TurnContextRuntime.instructions(snapshot)}]
            history = TurnContextRuntime.history(snapshot)
            if extra.get("thinking", {}).get("type") == "enabled":
                history = [
                    m | ({"reasoning_content": " "} if m["role"] == "assistant" else {})
                    for m in history
                ]
            current = dict(messages[boundary]) | {"content": snapshot["user_message"]}
            actual = systems + history + [current] + messages[boundary + 1 :]
            outbound = kwargs | (
                {"extra_body": extra | {"messages": actual}}
                if "messages" in extra
                else {"messages": actual}
            )
            if input_projection is not None:
                outbound = input_projection(outbound)
            effective = (outbound.get("extra_body") or {}).get("messages", outbound["messages"])
            agent._scat_context_receipt = {
                "context_id": snapshot["context_id"],
                "revision": snapshot["revision"],
                "outbound_sha256": digest(effective),
                "messages": len(effective),
            }
            if on_projected is not None:
                on_projected(agent._scat_context_receipt)
            return create(**outbound)

        projected._scat_turn_context = load
        projected.__wrapped__ = create
        client.chat.completions.create = projected
        return client

    def factory(**kwargs):
        return instrument(original_factory(**kwargs))

    def run(**kwargs):
        snapshot = load()
        try:
            return original_run(
                **(kwargs | {"conversation_history": TurnContextRuntime.history(snapshot)[:1]})
            )
        finally:
            if on_finished is not None:
                on_finished()

    agent._create_request_openai_client = factory
    instrument(agent.client)
    agent.run_conversation = run
