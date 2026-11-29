# ruff: noqa: F811
import asyncio
import json

import httpx

from tests.visualization_runtime.test_pipeline import completion, pipeline  # noqa: F401
from visualization_runtime.shared_context import freeze_task
from visualization_runtime.snapshots import digest


def test_real_provider_payloads_share_frozen_context_and_never_commit_ds_memory(pipeline):  # noqa: F811
    app, context, job, worker, calls, reports, sources, sandbox = pipeline
    app.jobs.cancel(context, job["task_id"])
    turn = {
        "schema_version": 2,
        "context_id": "same-version",
        "revision": 4,
        "user_message": "地速默认米/秒，画这组数据",
        "user_event_id": "e1",
        "event_cursor": 140,
        "recent_events": [],
        "memory": {
            "enabled": False,
            "fence": {"epoch": 0, "revision": 0, "enabled": False},
            "honcho": {},
        },
        "target": {},
    }
    observed = {}

    def code(request):
        body = json.loads(request.content)
        assert body["response_format"] == {"type": "json_object"}
        assert "json" in body["messages"][0]["content"].lower()
        observed["ds"] = json.loads(body["messages"][1]["content"])
        return completion(
            json.dumps({"source": "export async function render() {}"}), body["model"]
        )

    def review(request):
        body = json.loads(request.content)
        observed["qwen"] = json.loads(body["messages"][1]["content"][0]["text"])
        import hashlib

        rendered_source = observed["qwen"]["candidate_source"]
        assert (
            hashlib.sha256(rendered_source.encode()).hexdigest()
            == observed["qwen"]["candidate_source_sha256"]
        )
        assert rendered_source == "export async function render() {}"
        assert any(part["type"] == "image_url" for part in body["messages"][1]["content"])
        return completion(
            json.dumps(
                {"decision": "pass", "issues": [], "checked_viewports": ["desktop", "mobile"]}
            ),
            body["model"],
        )

    from visualization_runtime.worker import VisualizationWorker

    worker = VisualizationWorker(
        app,
        worker.launcher,
        worker.settings,
        code_transport=httpx.MockTransport(code),
        review_transport=httpx.MockTransport(review),
    )
    snapshot = app.snapshots.load(context, job["request"].snapshot_id)
    refs = [row["reference"] for row in snapshot["payload"]["datasets"]]
    new = asyncio.run(
        app.prepare(
            context,
            "shared-request",
            intent="主Agent建议用kt",
            references=refs,
            preferences_sha256=digest({}),
            preferences={},
            context_setup=freeze_task(turn, "主Agent建议用kt"),
        )
    )
    assert asyncio.run(worker.run_once())
    result = app.jobs.get(context, new["task_id"])
    assert result["state"] == "succeeded", result["error_code"]
    assert observed["ds"]["context_sha256"] == observed["qwen"]["context_sha256"]
    assert observed["ds"]["shared_context"] == observed["qwen"]["shared_context"]
    assert observed["ds"]["shared_context"]["user_message"].startswith("地速默认米/秒")
    assert observed["ds"]["shared_context"]["task_brief"] == "主Agent建议用kt"
    with app.jobs.transaction() as db:
        assert db.execute("SELECT count(*) FROM visualization_delegation_memory").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT count(*) FROM visualization_preference_inputs WHERE task_id=?",
                (new["task_id"],),
            ).fetchone()[0]
            == 0
        )


def test_specialist_supplement_creates_common_version_and_repeated_question_does_not_recall(
    pipeline,
    monkeypatch,  # noqa: F811
):
    import pytest

    from visualization_runtime.context_query import supplement
    from visualization_runtime.store import JobConflict

    app, context, job, *_ = pipeline
    app.jobs.cancel(context, job["task_id"])
    turn = {
        "schema_version": 2,
        "context_id": "version-before-query",
        "revision": 1,
        "user_message": "按以前的条件画图",
        "user_event_id": "source-user",
        "event_cursor": 140,
        "recent_events": [],
        "memory": {
            "enabled": True,
            "fence": {"epoch": 1, "revision": 0, "enabled": True},
            "honcho": {},
        },
        "target": {},
    }
    data = app.snapshots.load(context, job["request"].snapshot_id)
    new = asyncio.run(
        app.prepare(
            context,
            "query-version",
            intent="画图",
            references=[row["reference"] for row in data["payload"]["datasets"]],
            preferences_sha256=digest({}),
            preferences={},
            context_setup=freeze_task(turn, "画图"),
        )
    )
    claimed = app.jobs.claim("query-worker")
    assert claimed["task_id"] == new["task_id"]

    class Memory:
        calls = 0

        def require_fence(self, *args):
            pass

        async def ask(self, *args):
            self.calls += 1
            return {
                "id": "actual-operation-ref",
                "state": "acknowledged",
                "receipt": json.dumps(
                    {
                        "content": "默认地速为米/秒",
                        "evidence": {"conclusions": [{"id": "remote-source-id"}]},
                    }
                ),
            }

        async def aclose(self):
            pass

    memory = Memory()
    monkeypatch.setattr("hermes_runtime.unified_memory.configured", lambda *args: memory)
    asyncio.run(
        supplement(
            app, context, new["task_id"], "query-worker", claimed["generation"], "旧规则是什么？"
        )
    )
    after = app.jobs.get(context, new["task_id"])["request"]
    assert after.shared_context["revision"] == 2 and new["request"].shared_context["revision"] == 1
    assert (
        after.shared_context["specialist_queries"][0]["receipt"]["evidence"]["conclusions"][0]["id"]
        == "remote-source-id"
    )
    with app.jobs.transaction() as db:
        assert db.execute("SELECT count(*) FROM visualization_context_versions").fetchone()[0] == 2
    with pytest.raises(JobConflict, match="context_query_no_new_evidence"):
        asyncio.run(
            supplement(
                app,
                context,
                new["task_id"],
                "query-worker",
                claimed["generation"],
                "旧规则是什么？",
            )
        )
    assert memory.calls == 1
