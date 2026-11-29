"""Usage observation and trusted bindings for the pinned Hermes profile."""

from __future__ import annotations

import hashlib
import json


def verify_budget_source(root, source):
    pins = json.loads((root / "services/hermes/budget.lock.json").read_text())
    for name, expected in pins["native_sources"].items():
        if hashlib.sha256((source / name).read_bytes()).hexdigest() != expected:
            raise RuntimeError("native_budget_source_mismatch")


def attach_observer(agent, observer, bridge, *, input_projection=None):
    if getattr(agent, "api_mode", None) != "chat_completions":
        raise RuntimeError("unsupported_observation_transport")
    from hermes_runtime.native_unbounded import attach_unbounded

    attach_unbounded(agent)
    # Honcho owns semantic summaries. Do not create a hidden auxiliary model.
    agent.compression_enabled = False
    original_factory = agent._create_request_openai_client

    def instrument(client):
        current = client.chat.completions.create
        cursor = current
        while cursor is not None:
            if getattr(cursor, "_scat_observer", None) is observer:
                return client
            cursor = getattr(cursor, "__wrapped__", None)
        client.max_retries = 0
        observed = observer.wrap_create(current)
        observed._scat_observer = observer
        observed.__wrapped__ = current
        client.chat.completions.create = (
            (lambda **kwargs: observed(**input_projection(kwargs)))
            if input_projection
            else observed
        )
        if input_projection:
            client.chat.completions.create.__wrapped__ = observed
        return client

    agent._create_request_openai_client = lambda **kwargs: instrument(original_factory(**kwargs))
    instrument(agent.client)
    original_run = agent.run_conversation
    bridge._budgets[agent.session_id] = observer

    def run(**kwargs):
        try:
            return original_run(**kwargs)
        finally:
            observer.finish()
            bridge.finish_session(agent.session_id)

    agent.run_conversation = run
    agent._scat_run_budget = observer  # Existing trusted script/RAG binding.


# Compatibility import for old callers; this no longer installs budget gates.
attach_budget = attach_observer
