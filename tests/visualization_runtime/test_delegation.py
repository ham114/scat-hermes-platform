"""Dialogue continuity is independent from cross-session preference storage."""

import asyncio
import hashlib
import json
from uuid import uuid4

import httpx
import pytest

from application.context import ExecutionContext
from hermes_runtime.registry import RunRegistry
from scripts.run_visualization_tool import trusted_delegation
from tests.visualization_runtime.test_delivery import parent
from tests.visualization_runtime.test_pipeline import completion
from tests.visualization_runtime.test_pipeline import pipeline as _pipeline
from tests.visualization_runtime.test_preferences import memory as _memory
from visualization_runtime.contracts import CreateVisualization, ReviseVisualization
from visualization_runtime.store import JobConflict

pipeline, memory = _pipeline, _memory


def configure(pipeline, memory=None):
    app, context, old, worker, *_ = pipeline
    app.jobs.cancel(context, old["task_id"])
    app.delegation_enabled = True
    if memory:
        app.preferences = memory.charts
    parent(app, context)
    refs = app.require_snapshot(context, old["task_id"])["payload"]["datasets"][0]["reference"]
    observed = {"code": [], "review": []}
    updates = []
    original = worker.reviewer.provider.transport

    def generate(request):
        body = json.loads(request.content)
        assert body.get("response_format") == {"type": "json_object"}
        evidence = json.loads(body["messages"][1]["content"])
        assert "CURRENT" not in evidence  # no separate preference extraction
        observed["code"].append(evidence)
        return completion(
            json.dumps({"source": "export async function render() {}"}),
            body["model"],
        )

    def inspect(request):
        body = json.loads(request.content)
        observed["review"].append(json.loads(body["messages"][1]["content"][0]["text"]))
        return original.handle_request(request)

    worker.code.transport = httpx.MockTransport(generate)
    worker.reviewer.provider.transport = httpx.MockTransport(inspect)
    return app, context, worker, refs, observed, updates


def create(app, context, refs, intent, **options):
    state = app.preferences.list(context.user_id) if app.preferences else None
    return asyncio.run(
        app.create(
            context,
            CreateVisualization(
                request_id=options.pop("request_id", uuid4().hex),
                intent=intent,
                data_refs=[refs],
                memory_epoch=state["epoch"] if state else None,
                memory_revision=state["revision"] if state else None,
            ),
            parent_run_id="run_fixture",
            shared_context=options.pop(
                "shared_context",
                {
                    "schema_version": 2,
                    "context_id": "test-current",
                    "revision": 1,
                    "user_event_id": "real-fixture-input",
                    "user_message": options.get("user_message", intent),
                    "recent_events": [],
                    "memory": {
                        "enabled": False,
                        "fence": {"epoch": 0, "revision": 0, "enabled": False},
                        "honcho": {},
                    },
                    "target": {},
                },
            ),
            **options,
        )
    )


def finish(app, context, worker, job):
    assert asyncio.run(worker.run_once())
    view = app.view(context, job["task_id"])
    assert view.state == "succeeded", view.error_code
    return view.artifact_id


def test_native_brief_and_current_question_are_preserved_separately(pipeline, tmp_path):
    app, context, worker, refs, _, _ = configure(pipeline)
    registry = RunRegistry(tmp_path / "bindings.sqlite", workspace_root=tmp_path)
    with registry._connect() as db:
        db.execute(
            "INSERT INTO runtime_threads VALUES(?,?,0)", (context.thread_id, context.user_id)
        )
    for index, text in enumerate(["高度图改成米", "改为104362"]):
        request = uuid4().hex
        registry.reserve_request(context, request, hashlib.sha256(text.encode()).hexdigest(), text)
        registry.bind(context, request, "run_" + str(index))
        registry.finish_run(context, "run_" + str(index))
    from hermes_runtime.turn_context import TurnContextRuntime

    asyncio.run(TurnContextRuntime(registry).build(context, "改为104362", request))
    raw = trusted_delegation(registry, context, "run_1")
    brief = "绘制104362高度随时间折线图，数值换算为米，保留采样范围；不要增加速度面板"
    job = create(app, context, refs, brief, **raw)
    packet = job["request"].shared_context
    assert job["request"].intent == packet["task_brief"] == brief
    assert packet["user_message"] == "改为104362"
    assert [item["content"] for item in packet["recent_events"]] == ["高度图改成米"]
    with pytest.raises(LookupError):
        trusted_delegation(registry, ExecutionContext("other", context.thread_id), "run_1")
    with registry._connect() as db:
        db.execute("UPDATE conversation_turns SET input='伪造的历史要求' WHERE run_id='run_0'")
    with pytest.raises(ValueError, match="trusted_user_message"):
        registry.delegation_history(context, "run_1")


def test_public_tool_contracts_add_no_scope_or_chart_template_parameters():
    assert set(CreateVisualization.model_fields) == {
        "request_id",
        "intent",
        "data_refs",
        "memory_epoch",
        "memory_revision",
    }
    assert set(ReviseVisualization.model_fields) == {
        "request_id",
        "feedback",
        "memory_epoch",
        "memory_revision",
    }


@pytest.mark.parametrize("operation", ["create", "revise"])
def test_legacy_entrypoints_require_current_trusted_context_and_never_learn(pipeline, operation):
    app, context, job, worker, calls, *_ = pipeline

    with pytest.raises(JobConflict, match="shared_user_context_required"):
        if operation == "create":
            asyncio.run(
                app.create(
                    context,
                    CreateVisualization(
                        request_id="old",
                        intent="以后默认米",
                        data_refs=[
                            app.require_snapshot(context, job["task_id"])["payload"]["datasets"][0][
                                "reference"
                            ]
                        ],
                    ),
                    parent_run_id="run_fixture",
                )
            )
        else:
            app.revise(
                context,
                "a" * 32,
                ReviseVisualization(request_id="old", feedback="以后默认米"),
                parent_run_id="run_fixture",
            )
    assert calls == {"code": 0, "review": 0}


def test_retired_ds_writer_does_not_mutate_legacy_receipts(pipeline):
    from visualization_runtime.delegation import commit_memory

    app, context, job, *_ = pipeline
    with app.jobs.transaction() as db:
        commit_memory(db, app.jobs, None, context, job, None)
        assert db.execute("SELECT count(*) FROM visualization_delegation_memory").fetchone()[0] == 0
        db.execute(
            "INSERT INTO visualization_delegation_memory VALUES(?,?,?,?)",
            (
                job["task_id"],
                "saved",
                "[]",
                __import__("visualization_runtime.snapshots", fromlist=["digest"]).digest([]),
            ),
        )
    assert app.view(context, job["task_id"]).memory_outcome == "saved"
