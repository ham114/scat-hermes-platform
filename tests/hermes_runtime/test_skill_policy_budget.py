"""Usage is persistent observation; permissions, closure and unknown remain fenced."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from hermes_runtime.native_budget import attach_observer
from hermes_runtime.skill_budget import BudgetExhausted, RunBudget
from hermes_runtime.skill_policy import Budget, SkillPolicy, load_policy


@pytest.mark.parametrize(
    "patch",
    [
        {"unknown": 1},
        {"trace": {"max_hot_records": 0}},
        {"sessions": {"max_active": True}},
        {"composition": {"max_depth": 17}},
        {"trace": {"archive_high_watermark": float("nan")}},
        {"trace": {"hot_retention_days": 20, "archive_retention_days": 10}},
        {"budgets": {"readonly": {"currency": "INVALID"}}},
        {"user_preferences": {"one": {"shell": 1}}},
    ],
)
def test_bad_deployment_policy_is_rejected(patch):
    with pytest.raises((ValidationError, ValueError)):
        SkillPolicy.model_validate(patch)


def ledger(tmp_path, **limits):
    return RunBudget(tmp_path / "usage.sqlite", "owner", "run", Budget(**limits), "policy")


def test_retired_overrides_do_not_create_new_limits(tmp_path):
    policy = SkillPolicy(
        category_overrides={"query": {"max_tool_calls": 20}},
        user_preferences={"one": {"max_tool_calls": 10}},
    )
    assert (
        policy.effective(
            category="query", user="one", request={"max_tool_calls": 11}
        ).max_tool_calls
        is None
    )
    assert Budget(max_cost=1, max_turns=1, max_llm_tokens=1).max_cost is None
    path = tmp_path / "policy.yaml"
    path.write_text("schema_version: 1\nsessions:\n  max_active: 2\n")
    assert load_policy(tmp_path, path).sessions.max_active == 2
    with pytest.raises(ValueError, match="outside_workspace"):
        load_policy(tmp_path, Path("../outside.yaml"))


def test_concurrent_observation_and_restart_preserve_all_attempts(tmp_path):
    observers = [ledger(tmp_path, max_tool_calls=1) for _ in range(8)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda b: b.admit_tool(), observers))
    assert ledger(tmp_path, max_tool_calls=100).snapshot()["tool_calls"] == 8
    with pytest.raises(ValueError, match="snapshot_mismatch"):
        RunBudget(tmp_path / "usage.sqlite", "owner", "run", Budget(), "different-policy")


def test_requests_cross_old_token_call_and_elapsed_limits_without_payload_clamping(tmp_path):
    now = [100.0]
    observer = RunBudget(
        tmp_path / "b.sqlite",
        "s",
        "r",
        Budget(max_turns=1, max_llm_tokens=1, wall_seconds=1),
        "p",
        clock=lambda: now[0],
    )
    seen = []

    def create(**kwargs):
        seen.append(kwargs)
        return SimpleNamespace(
            usage={"prompt_tokens": 2000001, "completion_tokens": 9, "prompt_cache_hit_tokens": 3}
        )

    invoke = observer.wrap_create(create)
    now[0] = 1000000
    for i in range(70):
        invoke(messages=[{"role": "user", "content": str(i)}], max_tokens=100000, timeout=120)
    row = observer.snapshot()
    assert (
        row["llm_calls"] == 70
        and row["provider_input_tokens"] == 70 * 2000001
        and row["provider_cached_tokens"] == 210
        and row["exhausted"] is None
    )
    assert all(v["max_tokens"] == 100000 and v["timeout"] == 120 for v in seen)
    observer.admit_tool()
    observer.finish()
    with pytest.raises(BudgetExhausted, match="run_closed"):
        observer.admit_tool()


def test_provider_default_output_is_not_replaced_with_a_project_cap(tmp_path):
    seen = []
    observer = ledger(tmp_path)
    observer.wrap_create(lambda **kw: seen.append(kw) or SimpleNamespace(usage=None))(
        messages=["large" * 10000]
    )
    assert "max_tokens" not in seen[0]
    with observer.lock, __import__("sqlite3").connect(observer.path) as db:
        assert db.execute("SELECT state,usage FROM skill_model_calls").fetchone() == (
            "succeeded",
            None,
        )


def test_unknown_native_call_is_persistent_and_never_replayed(tmp_path):
    observer = ledger(tmp_path)
    seen = []

    def fail(**kwargs):
        seen.append(kwargs)
        raise httpx.ReadTimeout("synthetic lost response")

    with pytest.raises(httpx.ReadTimeout):
        observer.wrap_create(fail)(messages=["same"])
    with pytest.raises(BudgetExhausted, match="provider_outcome_unknown"):
        ledger(tmp_path).wrap_create(fail)(messages=["same"])
    assert len(seen) == 1


def test_stream_usage_is_counted_once_and_early_close_stays_unknown(tmp_path):
    observer = ledger(tmp_path)
    chunks = [
        SimpleNamespace(usage=None),
        SimpleNamespace(usage={"prompt_tokens": 10, "completion_tokens": 7}),
    ]
    stream = observer.wrap_create(lambda **kw: iter(chunks))(messages=[], stream=True)
    assert list(stream) == chunks
    stream.close()
    assert observer.snapshot()["provider_output_tokens"] == 7
    other = observer.wrap_create(lambda **kw: iter(chunks))(messages=["abort"], stream=True)
    other.close()
    with pytest.raises(BudgetExhausted, match="provider_outcome_unknown"):
        observer.wrap_create(lambda **kw: iter(chunks))(messages=["abort"], stream=True)


def test_native_factory_rebuild_is_observed_and_session_binding_is_cleaned(tmp_path):
    observer = ledger(tmp_path, max_turns=1)
    calls = []
    client = SimpleNamespace(
        max_retries=3,
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **kw: calls.append(kw) or SimpleNamespace(usage=None)
            )
        ),
    )
    bridge = SimpleNamespace(_budgets={}, finish_session=lambda sid: calls.append(sid))

    def conversation(**kwargs):
        for i in range(70):
            agent._create_request_openai_client(reason=str(i)).chat.completions.create(
                messages=[str(i)]
            )
        return {"completed": True}

    agent = SimpleNamespace(
        api_mode="chat_completions",
        client=client,
        session_id="n",
        _create_request_openai_client=lambda **kw: client,
        run_conversation=conversation,
    )
    attach_observer(agent, observer, bridge)
    assert agent.run_conversation()["completed"] and agent.max_iterations is None
    assert len(calls) == 71 and calls[-1] == "n" and client.max_retries == 0
    assert observer.snapshot()["llm_calls"] == 70


def test_checked_in_policy_keeps_safety_and_has_no_cumulative_limit():
    policy = load_policy(Path(__file__).resolve().parents[2])
    assert policy.effective().max_turns is None and policy.resources.max_concurrent_jobs == 1
    assert json.loads(json.dumps(SkillPolicy.model_json_schema()))["additionalProperties"] is False
