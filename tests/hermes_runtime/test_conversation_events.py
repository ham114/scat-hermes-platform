import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4

import pytest

from application.context import ExecutionContext
from hermes_runtime.registry import RequestConflictError, RunRegistry, ThreadNotFoundError
from tests.hermes_runtime.test_platform_api import api, thread  # noqa: F401


def test_atomic_input_target_restart_and_conflict(tmp_path):
    reg = RunRegistry(tmp_path / "bindings.sqlite", workspace_root=tmp_path)
    ctx = reg.require_thread("alice", reg.create_thread("alice")["thread_id"])
    request = str(uuid4())
    text = "以后没有特别说明，地速都用米/秒"
    sha = hashlib.sha256(text.encode()).hexdigest()
    target = {"target_artifact_id": "a" * 32}

    def accept(_):
        reg.reserve_request(ctx, request, sha, text, target)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(accept, range(8)))
    reg = RunRegistry(reg.path, workspace_root=tmp_path)
    events = reg.list_events(ctx)["items"]
    assert len(events) == 1
    assert events[0]["kind"] == "user.feedback"
    assert events[0]["content"] == text
    assert reg.request_target(ctx, request) == target
    with pytest.raises(RequestConflictError):
        reg.reserve_request(ctx, request, sha, text, {})
    with pytest.raises(ThreadNotFoundError):
        reg.list_events(ExecutionContext("bob", ctx.thread_id))
    with reg._connect() as db:
        assert db.execute("SELECT state FROM conversation_event_outbox").fetchall() == [
            ("pending",)
        ]


def test_sequence_task_relay_and_legacy_read_only(tmp_path):
    from visualization_runtime.store import VisualizationJobStore

    reg = RunRegistry(tmp_path / "bindings.sqlite", workspace_root=tmp_path)
    ctx = reg.require_thread("alice", reg.create_thread("alice")["thread_id"])
    jobs = VisualizationJobStore(tmp_path / "tasks.sqlite", workspace_root=tmp_path)
    text = "原反馈"
    sha = hashlib.sha256(text.encode()).hexdigest()
    with jobs.transaction() as db:
        db.execute(
            "INSERT INTO visualization_dialogue VALUES(?,?,?,?,?,?,?)",
            ("alice", ctx.thread_id, "chart:old", "user", text, sha, 1),
        )
        db.execute(
            "INSERT INTO visualization_dialogue VALUES(?,?,?,?,?,?,?)",
            ("other", ctx.thread_id, "chart:foreign", "user", "private", sha, 0),
        )
    assert reg.legacy_events(ctx, jobs)[0]["content"] == text
    assert reg.list_events(ctx)["items"] == []  # no migration or Honcho delivery
    reg.append_task_event(ctx, "task", "state:1", "task.state", "failed")
    reg.append_task_event(ctx, "task", "state:1", "task.state", "failed")
    assert len(reg.list_events(ctx)["items"]) == 1
    assert reg.list_events(ctx, after=reg.list_events(ctx)["cursor"])["items"] == []
    with jobs.transaction() as db:
        db.execute(
            "INSERT INTO visualization_jobs(task_id,owner,thread,request_id,request,request_sha,state,phase,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ('task', 'alice', ctx.thread_id, 'req', '{}', 'sha', 'failed', 'generating', 1, 2),
        )
        db.execute('INSERT INTO visualization_events VALUES(NULL,?,?,?,?)', ('task', 0, 'failed', 2))
    reg.relay_task_events(ctx, jobs)
    reg.relay_task_events(ctx, jobs)
    assert len(reg.list_events(ctx)['items']) == 2
    assert reg.list_events(ctx)['items'][-1]['request_id'] == 'req'


def test_chat_feedback_chat_order_and_atomic_busy_rollback(tmp_path):
    from hermes_runtime.registry import ThreadBusyError

    reg = RunRegistry(tmp_path / 'bindings.sqlite', workspace_root=tmp_path)
    ctx = reg.require_thread('alice', reg.create_thread('alice')['thread_id'])
    for i, text in enumerate(['画地速图', '以后默认米/秒', '再画另一组数据']):
        request = str(uuid4())
        target = {'target_artifact_id': 'a' * 32} if i == 1 else {}
        reg.reserve_request(ctx, request, hashlib.sha256(text.encode()).hexdigest(), text, target)
        if i == 1:
            with pytest.raises(ThreadBusyError):
                reg.reserve_request(ctx, str(uuid4()), hashlib.sha256(b'busy').hexdigest(), 'busy')
        run = 'run_' + uuid4().hex
        reg.bind(ctx, request, run)
        reg.finish_run(ctx, run)
    events = reg.list_events(ctx)['items']
    assert [item['kind'] for item in events] == ['user.message', 'user.feedback', 'user.message']
    assert [item['sequence'] for item in events] == sorted(item['sequence'] for item in events)
    assert len(reg.history_turns(ctx)['items']) == 3


@pytest.mark.asyncio
async def test_feedback_uses_run_history_target_and_clarification(api):  # noqa: F811
    client, native, reg, app = api
    tid = await thread(client)
    target = "a" * 32

    def artifact(ctx, identity):
        if ctx.user_id != "owner-one" or identity != target:
            raise LookupError("missing")
        return {"task_id": "old-task"}

    app.state.visualization_tasks = SimpleNamespace(publisher=SimpleNamespace(get=artifact))
    path = f"/api/v1/hermes/threads/{tid}"
    request = str(uuid4())
    body = {"request_id": request, "message": "以后地速用米/秒", "target_artifact_id": target}
    reply = await client.post(path + "/runs", json=body)
    assert reply.status_code == 202
    rid = reply.json()["run_id"]
    sent = json.loads(native.requests[-1].content)
    assert sent["input"] == body["message"]
    assert target in sent["instructions"]
    native.runs[rid].update(status="completed", completed=True, output="请确认要修改哪条曲线")
    await client.get(path + "/runs/" + rid)
    page = (await client.get(path + "/messages")).json()
    assert page["items"][0]["input"] == body["message"]
    assert page["items"][0]["status"] == "completed"  # no task_id required
    replay = await client.post(path + "/runs", json=body)
    assert replay.status_code == 202
    changed = await client.post(path + "/runs", json=body | {"target_artifact_id": None})
    assert changed.status_code == 409
    bad = await client.post(
        path + "/runs", json=body | {"request_id": str(uuid4()), "target_artifact_id": "b" * 32}
    )
    assert bad.status_code == 404
    events = reg.list_events(reg.require_thread("owner-one", tid))["items"]
    assert [e["kind"] for e in events] == ["user.feedback", "assistant.message"]
    assert len(native.keys) == 1
