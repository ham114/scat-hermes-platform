# ruff: noqa: F811
"""Shared-context tasks retain publication fencing after budget retirement."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from hermes_runtime.unified_memory import UnifiedMemoryRuntime
from tests.visualization_runtime.test_pipeline import completion, pipeline  # noqa: F401
from visualization_runtime.shared_context import freeze_task
from visualization_runtime.snapshots import digest


@pytest.mark.parametrize("withdrawal", ["pause", "clear"])
def test_memory_withdrawal_after_real_review_boundary_prevents_publication(
    pipeline, monkeypatch, withdrawal
):
    app, context, old, worker, calls, *_ = pipeline
    app.jobs.cancel(context, old["task_id"])
    root = app.snapshots.workspace_root
    (root / "identity").write_text("synthetic-identity-" + "x" * 40)
    (root / "identity").chmod(0o600)
    (root / "signing").write_text("synthetic-signing-" + "x" * 40)
    (root / "signing").chmod(0o600)
    policy = SimpleNamespace(
        identity_key="identity",
        signing_key="signing",
        state="memory.sqlite",
        base_url="http://127.0.0.1:18140",
    )
    memory = UnifiedMemoryRuntime(root, policy)
    (root / "autonomy.json").write_text(
        json.dumps(
            {
                "memory": {
                    "identity_key": "identity",
                    "signing_key": "signing",
                    "state": "memory.sqlite",
                }
            }
        )
    )
    monkeypatch.setenv("SCAT_AUTONOMY_CONFIG", "autonomy.json")
    turn = {
        "schema_version": 2,
        "context_id": "accepted-context",
        "revision": 1,
        "user_event_id": "real-test-input",
        "user_message": "按米/秒默认画速度",
        "recent_events": [],
        "memory": {
            "enabled": True,
            "available": True,
            "honcho": {},
            "fence": memory.fence(context.user_id),
        },
        "target": {},
    }
    data = app.require_snapshot(context, old["task_id"])["payload"]["datasets"]
    job = asyncio.run(
        app.prepare(
            context,
            "fenced-publication",
            intent="主Agent任务建议",
            references=[v["reference"] for v in data],
            preferences_sha256=digest({}),
            preferences={},
            context_setup=freeze_task(turn, "主Agent任务建议"),
        )
    )

    def review(request):
        body = json.loads(request.content)
        shared = json.loads(body["messages"][1]["content"][0]["text"])["shared_context"]
        assert shared["user_message"] == "按米/秒默认画速度"
        assert any(part["type"] == "image_url" for part in body["messages"][1]["content"])
        if withdrawal == "pause":
            memory.settings(context.user_id, False)
        else:
            memory.forget(context.user_id)
        return completion(
            json.dumps(
                {"decision": "pass", "issues": [], "checked_viewports": ["desktop", "mobile"]}
            ),
            body["model"],
        )

    worker.reviewer.provider.transport = httpx.MockTransport(review)
    assert asyncio.run(worker.run_once())
    current = app.jobs.get(context, job["task_id"])
    assert current["state"] == "failed" and current["error_code"] == "memory_context_revoked"
    with app.jobs.transaction() as db:
        assert db.execute("SELECT count(*) FROM visualization_publications").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM visualization_delegation_memory").fetchone()[0] == 0
    asyncio.run(memory.aclose())
