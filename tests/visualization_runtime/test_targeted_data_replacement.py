import asyncio
import hashlib
from types import SimpleNamespace
from uuid import uuid4

import pytest

from application.context import ExecutionContext
from hermes_runtime.registry import RunRegistry
from hermes_runtime.turn_context import TurnContextRuntime
from scripts import run_visualization_tool as bridge
from tests.visualization_runtime.test_delivery import _turn, published
from tests.visualization_runtime.test_pipeline import pipeline as pipeline  # noqa: PLC0414
from visualization_runtime.contracts import CreateVisualization
from visualization_runtime.store import JobNotFound


@pytest.mark.parametrize(
    "start,step,count", [(200, 1, 100), (0, 5, 102), (0, 1, 509), (200, 1, 1500)]
)
def test_card_create_replaces_data_through_run_bound_bridge(
    pipeline, tmp_path, monkeypatch, start, step, count
):
    from core import settings

    app, context, original, worker, calls, *_ = pipeline
    artifact = published(pipeline)
    old_png = app.publisher.read_file(context, artifact, "desktop.png")
    registry = RunRegistry(tmp_path / "bindings.sqlite", workspace_root=tmp_path)
    with registry._connect() as db:
        db.execute(
            "INSERT INTO runtime_threads VALUES(?,?,0)", (context.thread_id, context.user_id)
        )
    message = "改用当前选定区间和采样，保留这张图的其他要求"
    request_id, run = uuid4().hex, "run_replacement"
    registry.reserve_request(
        context,
        request_id,
        hashlib.sha256(message.encode()).hexdigest(),
        message,
        target={"target_artifact_id": artifact},
    )
    registry.bind(context, request_id, run)
    asyncio.run(TurnContextRuntime(registry).build(context, message, request_id))
    references = []
    expected = [start + i * step for i in range(count)]
    for offset in range(0, count, 100):
        points = [{"sequence": i, "x": i, "y": i * 0.5} for i in expected[offset : offset + 100]]
        receipt = app.receipts.put(
            context.scope_key,
            run,
            "page-" + str(offset),
            "get_scat_track_points",
            {
                "status": "ok",
                "query": {"start": points[0]["sequence"], "every_nth": step},
                "data": {"points": points},
            },
        )
        references.append(
            {
                "kind": "readonly_result",
                "source_id": receipt["result_id"],
                "run_id": run,
                "payload_sha256": receipt["payload_sha256"],
            }
        )
    monkeypatch.setattr(bridge, "ROOT", tmp_path)
    monkeypatch.setattr(settings, "HERMES_STATE_FILE", "bindings.sqlite")
    monkeypatch.setattr(settings, "HERMES_TASK_STATE_FILE", "tasks.sqlite")
    monkeypatch.setattr(settings, "HERMES_RESULT_STATE_FILE", "receipts.sqlite")
    monkeypatch.setattr(
        "visualization_runtime.settings.load_settings",
        lambda _: SimpleNamespace(parent_budget_path=None),
    )
    monkeypatch.setattr(
        "application.visualization_tasks.create_visualization_tasks", lambda *a, **k: app
    )
    payload = {
        "scope": context.scope_key,
        "source_run_id": run,
        "operation": "create_visualization",
        "arguments": {"request_id": "new-data", "intent": message, "data_refs": references},
    }
    result = asyncio.run(bridge.invoke(payload))
    assert result["status"] == "ok"
    task = result["data"]["task_id"]
    assert asyncio.run(bridge.invoke(payload))["data"]["task_id"] == task
    new = app.jobs.get(context, task)["request"]
    assert new.parent_artifact_id == artifact and new.parent_version == 1
    assert new.snapshot_id != original["request"].snapshot_id
    assert new.shared_context["target_artifact_id"] == artifact
    points = [
        p
        for d in app.require_snapshot(context, task)["payload"]["datasets"]
        for p in d["payload"]["data"]["points"]
    ]
    assert [p["sequence"] for p in points] == expected
    assert asyncio.run(worker.run_once())
    view = app.view(context, task)
    assert view.state == "succeeded" and view.version == 2
    assert view.parent_artifact_id == artifact
    assert app.publisher.read_file(context, artifact, "desktop.png") == old_png
    assert calls == {"code": 2, "review": 2}
    with pytest.raises(ValueError, match="trusted_visualization_target_mismatch"):
        asyncio.run(
            bridge.invoke(
                {
                    **payload,
                    "operation": "revise_visualization",
                    "arguments": {
                        "request_id": "wrong-target",
                        "feedback": "改颜色",
                        "artifact_id": "f" * 32,
                    },
                }
            )
        )


@pytest.mark.parametrize(
    "other", [ExecutionContext("bob", "thread-1"), ExecutionContext("alice", "other-thread")]
)
def test_replacement_cannot_bypass_selected_card_ownership(pipeline, other):
    app, context, original, *_ = pipeline
    artifact = published(pipeline)
    turn = _turn()
    turn["target"] = {"target_artifact_id": artifact}
    refs = [
        d["reference"]
        for d in app.require_snapshot(context, original["task_id"])["payload"]["datasets"]
    ]
    with pytest.raises(JobNotFound):
        asyncio.run(
            app.create(
                other,
                CreateVisualization(request_id="denied", intent="换数据", data_refs=refs),
                parent_run_id="run_fixture",
                shared_context=turn,
            )
        )
