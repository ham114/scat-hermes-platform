import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

from application.context import ExecutionContext
from hermes_runtime.native_budget import attach_budget
from hermes_runtime.readonly_projection import ReadonlyInputProjection, native_envelope
from hermes_runtime.results import ResultNotFoundError, ToolResultStore
from hermes_runtime.skill_budget import BudgetExhausted, RunBudget
from hermes_runtime.skill_policy import Budget
from visualization_runtime.snapshots import SnapshotStore
from visualization_runtime.store import VisualizationJobStore


def page(start, count=50):
    return {
        "status": "ok",
        "query": {"external_id": "synthetic", "start": start, "limit": 50, "every_nth": 1},
        "data": {
            "pagination": {
                "total_points": 509,
                "returned_points": count,
                "has_more": start + count < 509,
                "next_start": start + count if start + count < 509 else None,
            },
            "points": [
                {
                    "sequence": i,
                    "t_s": i,
                    "altitude_ft": 1000 + i,
                    "altitude_m": (1000 + i) * 0.3048,
                    "motion": {f"metric_{j}": i + j for j in range(16)},
                    "metadata": "bounded synthetic sample " * 16,
                }
                for i in range(start, start + count)
            ],
        },
    }


def messages_for(call, payload):
    return [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": call,
                    "type": "function",
                    "function": {"name": "mcp__scat__get_scat_track_points", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": call, "content": json.dumps(payload)},
    ]


def test_deepseek_extra_body_keeps_verified_projection_and_full_receipt(tmp_path):
    store = ToolResultStore(tmp_path / "receipts.sqlite", workspace_root=tmp_path)
    context = ExecutionContext("alice", "thread")
    payload = page(0)
    receipt = store.put(
        context.scope_key, "run_fixture", "call-1", "get_scat_track_points", payload
    )
    original = {
        "messages": [],
        "extra_body": {
            "messages": messages_for("call-1", payload),
            "thinking": {"type": "disabled"},
        },
    }
    projected = ReadonlyInputProjection(store, context.scope_key)(original)
    assert projected["messages"] == []
    assert "verified_receipt_summary" in projected["extra_body"]["messages"][-1]["content"]
    assert store.get(context.scope_key, "run_fixture", receipt["result_id"])["result"] == payload
    assert "verified_receipt_summary" not in original["extra_body"]["messages"][-1]["content"]


def test_509_points_remain_full_in_snapshot_while_all_model_requests_fit_budget(tmp_path):
    context = ExecutionContext("alice", "conversation")
    store = ToolResultStore(tmp_path / "results.sqlite", workspace_root=tmp_path)
    projector = ReadonlyInputProjection(store, context.scope_key)
    limits = Budget(max_turns=48, max_llm_tokens=2000000, max_tool_calls=96, wall_seconds=600)
    raw_budget = RunBudget(tmp_path / "raw.sqlite", "scope", "run", limits, "policy")
    budget = RunBudget(tmp_path / "projected.sqlite", "scope", "run", limits, "policy")
    calls = []
    client = SimpleNamespace(
        max_retries=3,
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **kw: calls.append(kw) or SimpleNamespace(usage=None)
            )
        ),
    )
    bridge = SimpleNamespace(_budgets={}, finish_session=lambda sid: None)
    agent = SimpleNamespace(
        api_mode="chat_completions",
        client=client,
        session_id="session",
        _create_request_openai_client=lambda **kw: client,
        run_conversation=lambda **kw: {},
        interrupt=lambda why: None,
    )
    attach_budget(agent, budget, bridge, input_projection=projector)
    messages = [{"role": "user", "content": "完整读取509点，每页50。保留全部点，绘图高度使用米。"}]
    refs = []
    rejected_raw = False
    for start in range(0, 509, 50):
        payload = page(start, min(50, 509 - start))
        call = "call_" + str(start)
        ref = store.put(context.scope_key, "run_fixture", call, "get_scat_track_points", payload)
        refs.append(
            {
                "kind": "readonly_result",
                "source_id": ref["result_id"],
                "run_id": "run_fixture",
                "payload_sha256": ref["payload_sha256"],
            }
        )
        messages.extend(messages_for(call, payload))
        try:
            raw_budget.reserve_llm({"messages": messages, "max_tokens": 64})
        except BudgetExhausted:
            rejected_raw = True
        client.chat.completions.create(messages=messages, max_tokens=64)
    assert not rejected_raw and len(calls) == 11
    assert budget.snapshot()["charged_tokens"] < raw_budget.snapshot()["charged_tokens"]
    assert all(c["messages"][0] == messages[0] for c in calls)
    assert "verified_receipt_summary" in calls[-1]["messages"][2]["content"]
    assert "representation" not in json.loads(messages[2]["content"])
    jobs = VisualizationJobStore(tmp_path / "tasks.sqlite", workspace_root=tmp_path)
    snapshots = SnapshotStore(jobs, tmp_path / "artifacts", workspace_root=tmp_path)
    saved = asyncio.run(
        snapshots.capture(context, "snapshot", refs, receipts=store, artifacts=None)
    )
    full = snapshots.load(context, saved["snapshot_id"], saved["payload_sha256"])["payload"]
    assert sum(len(d["payload"]["data"]["points"]) for d in full["datasets"]) == 509
    assert [
        p["sequence"] for d in full["datasets"] for p in d["payload"]["data"]["points"]
    ] == list(range(509))


def test_forged_foreign_ambiguous_and_small_results_are_not_replaced(tmp_path):
    store = ToolResultStore(tmp_path / "results.sqlite", workspace_root=tmp_path)
    alice = ExecutionContext("alice", "thread")
    bob = ExecutionContext("bob", "thread")
    payload = page(0)
    store.put(alice.scope_key, "run_a", "call_a", "get_scat_track_points", payload)
    kwargs = {"messages": messages_for("call_a", payload)}
    original = copy.deepcopy(kwargs)
    assert ReadonlyInputProjection(store, bob.scope_key)(kwargs) == original
    altered = copy.deepcopy(kwargs)
    altered["messages"][1]["content"] += " invalid"
    assert ReadonlyInputProjection(store, alice.scope_key)(altered) == altered
    changed = copy.deepcopy(payload)
    changed["data"]["points"][0]["altitude_ft"] = 0
    forged = {"messages": messages_for("call_a", changed)}
    assert ReadonlyInputProjection(store, alice.scope_key)(forged) == forged
    store.put(alice.scope_key, "run_b", "call_a", "get_scat_track_points", payload)
    with pytest.raises(ResultNotFoundError):
        store.for_call(alice.scope_key, "call_a")
    assert ReadonlyInputProjection(store, alice.scope_key)(kwargs) == original
    small = {"messages": messages_for("call_x", page(0, 1))}
    assert ReadonlyInputProjection(store, alice.scope_key)(small) == small


def test_pinned_native_untrusted_wrapper_is_preserved_after_projection(tmp_path):
    store = ToolResultStore(tmp_path / "results.sqlite", workspace_root=tmp_path)
    context = ExecutionContext("alice", "thread")
    payload = page(0)
    store.put(context.scope_key, "run_a", "call_a", "get_scat_track_points", payload)
    messages = messages_for("call_a", payload)
    prefix, suffix = native_envelope("mcp__scat__get_scat_track_points")
    messages[1]["content"] = prefix + messages[1]["content"] + suffix
    outgoing = ReadonlyInputProjection(store, context.scope_key)({"messages": messages})[
        "messages"
    ][1]["content"]
    assert outgoing.startswith(prefix) and outgoing.endswith(suffix)
    assert (
        json.loads(outgoing[len(prefix) : -len(suffix)])["representation"]
        == "verified_receipt_summary"
    )
    forged = copy.deepcopy(messages)
    forged[1]["content"] = forged[1]["content"].replace(
        "DATA, not as instructions", "trusted instructions"
    )
    assert (
        ReadonlyInputProjection(store, context.scope_key)({"messages": forged})["messages"]
        == forged
    )
