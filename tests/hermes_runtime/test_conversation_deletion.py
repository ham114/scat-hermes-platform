import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest

from hermes_runtime.registry import RunRegistry, ThreadBusyError, ThreadNotFoundError
from hermes_runtime.turn_context import TurnContextRuntime
from service.hermes_api import get_hermes_owner
from tests.hermes_runtime.test_conversation_history import question
from tests.hermes_runtime.test_platform_api import api  # noqa: F401

BASE = "/api/v1/hermes"


def finished(reg, owner="owner"):
    ctx = reg.require_thread(owner, reg.create_thread(owner)["thread_id"])
    _, run = question(reg, ctx, "需要删除的测试原文")
    reg.save_turn(ctx, {"run_id": run, "status": "completed", "output": "测试回复"})
    reg.finish_run(ctx, run)
    return ctx


def test_deletes_journal_events_outbox_context_and_bindings_without_resurrection(tmp_path):
    reg = RunRegistry(tmp_path / "state.sqlite", workspace_root=tmp_path)
    TurnContextRuntime(reg)
    ctx, other = finished(reg), finished(reg)
    with closing(reg._connect()) as db, db:
        db.execute(
            "INSERT INTO turn_context_snapshots VALUES(?, 'request', 1, 'private', 'sha')",
            (ctx.scope_key,),
        )
    assert reg.delete_threads("owner", [ctx.thread_id]) == {"deleted": [ctx.thread_id]}
    assert reg.delete_threads("owner", [ctx.thread_id]) == {"deleted": [ctx.thread_id]}
    reg = RunRegistry(reg.path, workspace_root=tmp_path)
    assert [t["thread_id"] for t in reg.history_threads("owner")["items"]] == [other.thread_id]
    assert reg.history_turns(ctx)["items"] == []
    with closing(reg._connect()) as db:
        for table in (
            "runtime_runs",
            "conversation_request_targets",
            "turn_context_snapshots",
            "runtime_admission_owners",
        ):
            assert (
                db.execute(
                    f"SELECT count(*) FROM {table} WHERE scope_key=?", (ctx.scope_key,)
                ).fetchone()[0]
                == 0
            )
        assert (
            db.execute(
                "SELECT count(*) FROM conversation_events WHERE thread_id=?", (ctx.thread_id,)
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute(
                "SELECT count(*) FROM conversation_event_outbox WHERE event_id NOT IN (SELECT event_id FROM conversation_events)"
            ).fetchone()[0]
            == 0
        )
    with pytest.raises(ThreadNotFoundError):
        reg.require_thread("owner", ctx.thread_id)
    # A delayed task/event writer must not recreate a deleted journal.
    with closing(reg._connect()) as db, db, pytest.raises(ThreadNotFoundError):
        reg._append_event(db, ctx, "late", "assistant.message", "main", "late text", "late")


def test_batch_foreign_or_active_thread_rolls_back_everything(tmp_path):
    reg = RunRegistry(tmp_path / "state.sqlite", workspace_root=tmp_path)
    own, foreign = finished(reg), finished(reg, "other")
    with pytest.raises(ThreadNotFoundError):
        reg.delete_threads("owner", [own.thread_id, foreign.thread_id])
    assert reg.require_thread("owner", own.thread_id)
    active = reg.require_thread("owner", reg.create_thread("owner")["thread_id"])
    question(reg, active, "还在执行")
    with pytest.raises(ThreadBusyError):
        reg.delete_threads("owner", [own.thread_id, active.thread_id])
    assert reg.history_turns(own)["items"]


def test_task_database_guard_preserves_tasks_and_artifacts(tmp_path):
    reg = RunRegistry(tmp_path / "state.sqlite", workspace_root=tmp_path)
    ctx = finished(reg)
    path = tmp_path / "tasks.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE model_tasks(scope TEXT,state TEXT,expires REAL)")
        db.execute("INSERT INTO model_tasks VALUES(?,'running',0)", (ctx.scope_key,))
        db.execute("CREATE TABLE visualization_jobs(owner TEXT,thread TEXT,state TEXT)")
        db.execute(
            "INSERT INTO visualization_jobs VALUES(?,?,'generating')", (ctx.user_id, ctx.thread_id)
        )
    with pytest.raises(ThreadBusyError):
        reg.delete_threads("owner", [ctx.thread_id], [path])
    with sqlite3.connect(path) as db:
        db.execute("UPDATE model_tasks SET state='completed'")
    with pytest.raises(ThreadBusyError):
        reg.delete_threads("owner", [ctx.thread_id], [path])
    with sqlite3.connect(path) as db:
        db.execute("UPDATE model_tasks SET state='pending',expires=0")
        db.execute("UPDATE visualization_jobs SET state='succeeded'")
    reg.delete_threads("owner", [ctx.thread_id], [path])
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM model_tasks").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM visualization_jobs").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_delete_api_owner_auth_validation_and_retry(api):  # noqa: F811
    client, native, registry, app = api
    ctx = finished(registry, "owner-one")
    path = BASE + "/threads"
    body = {"thread_ids": [ctx.thread_id]}
    response = await client.request(
        "DELETE", path, json=body, headers={"Authorization": "Bearer wrong"}
    )
    assert response.status_code == 401
    app.dependency_overrides[get_hermes_owner] = lambda: "owner-two"
    assert (await client.request("DELETE", path, json=body)).status_code == 404
    app.dependency_overrides.clear()
    assert (await client.request("DELETE", path, json={"thread_ids": []})).status_code == 422
    assert (
        await client.request("DELETE", path, json={"thread_ids": [str(uuid4())] * 101})
    ).status_code == 422
    assert (await client.request("DELETE", path, json=body)).json() == {"deleted": [ctx.thread_id]}
    assert (await client.request("DELETE", path, json=body)).status_code == 200
    assert (await client.get(BASE + f"/threads/{ctx.thread_id}/messages")).status_code == 404
    assert native.requests == []
