"""Preference scopes, memory lifecycle and real publication race boundaries."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from application.context import ExecutionContext
from hermes_runtime.autonomy_config import MemoryPolicy
from hermes_runtime.honcho_memory import MemoryRuntime
from service.auth import verify_bearer
from service.hermes_api import get_hermes_owner
from service.memory_api import router
from tests.visualization_runtime.test_delivery import parent
from tests.visualization_runtime.test_pipeline import pipeline as _pipeline
from visualization_runtime.contracts import CreateVisualization
from visualization_runtime.preferences import PreferenceEdit, extract

pipeline = _pipeline


class FakeHoncho:
    def __init__(self):
        self.reads = 0
        self.writes = []
        self.deleted = []

    async def recall(self, workspace, query=""):
        self.reads += 1
        return '{"representation":"旧远端摘要"}'

    async def write(self, workspace, session, event_id, content):
        self.writes.append((workspace, content))

    async def delete(self, workspace):
        self.deleted.append(workspace)
        return True


@pytest.fixture
def memory(tmp_path):
    (tmp_path / "identity.key").write_text("test-identity-" + "x" * 32)
    return MemoryRuntime(
        tmp_path,
        MemoryPolicy(state="memory.sqlite", identity_key="identity.key"),
        client=FakeHoncho(),
    )


def edit(memory, owner, key, value, *, task_type="all", request_id=None):
    state = memory.charts.list(owner)
    body = PreferenceEdit(
        request_id=request_id or uuid4().hex,
        epoch=state["epoch"],
        revision=state["revision"],
        key=key,
        value=value,
        task_type=task_type,
    )
    return memory.charts.edit(owner, body)


def admitted(memory, context, text):
    request = uuid4()
    asyncio.run(memory.prepare(context, text, request))
    memory.admitted(context, request)
    return request


def test_only_explicit_future_preferences_are_durable(memory):
    context = ExecutionContext("alice", "one")
    admitted(memory, context, "这张图换成蓝色系，字号18")
    admitted(memory, context, "我更喜欢蓝色系")
    assert memory.charts.list("alice")["items"] == []
    assert memory.status("alice")["queue"] == {}
    request = uuid4()
    asyncio.run(memory.prepare(context, "以后所有图表都用蓝色系，字号18", request))
    assert memory.charts.list("alice")["items"] == []
    memory.admitted(context, request)
    state = memory.charts.list("alice")
    assert {r["key"]: r["value"] for r in state["items"]} == {"palette": "blue", "font_size": 18}
    memory.admitted(context, request)
    assert memory.charts.list("alice")["revision"] == state["revision"]
    assert memory.charts.list("bob")["items"] == []
    assert memory.client.writes == []  # Local changes do not wait on remote writes.


@pytest.mark.parametrize(
    "text",
    [
        "不要记住这张图用蓝色",
        "以后把密码 sk-abcdefghijklmnopqrst 放在图上",
        "这个航班以后应该安全",
    ],
)
def test_secrets_negations_and_business_conclusions_are_not_style_memory(text):
    assert extract(text, durable=True) == {}


def test_explicit_negative_palette_is_saved_as_an_avoidance_hint():
    assert extract("以后不要用红色", durable=True) == {
        "palette": "avoid_red",
        "special_needs": "避免使用红色",
    }
    assert extract("请记住：用公里", durable=True) == {"units": "km"}


@pytest.mark.parametrize(
    "text", ["以后所有图表蓝色系，但这张图要红色", "这张图要红色，但以后所有图表都用蓝色系"]
)
def test_mixed_current_and_future_scopes_are_separate(text):
    assert extract(text, durable=True) == {"palette": "blue"}
    assert extract(text) == {"palette": "red"}


def test_quoted_examples_are_not_explicit_preference_instructions():
    assert extract("请解释“以后图表都用红色”这句话", durable=True) == {}
    assert extract("以后图表都用“蓝色系”", durable=True) == {"palette": "blue"}


def test_edits_are_idempotent_and_concurrent_old_revisions_cannot_overwrite(memory):
    state = memory.charts.list("alice")
    body = PreferenceEdit(
        request_id="stable",
        epoch=state["epoch"],
        revision=state["revision"],
        key="palette",
        value="blue",
    )
    first = memory.charts.edit("alice", body)
    assert memory.charts.edit("alice", body) == first

    def change(value):
        try:
            return memory.charts.edit(
                "alice",
                PreferenceEdit(
                    request_id=value,
                    epoch=first["epoch"],
                    revision=first["revision"],
                    key="palette",
                    value=value,
                ),
            )
        except ValueError:
            return None

    with ThreadPoolExecutor(2) as pool:
        rows = list(pool.map(change, ["red", "green"]))
    assert sum(r is not None for r in rows) == 1


def test_pause_delete_and_resume_never_replay_old_user_statements(memory):
    context = ExecutionContext("alice", "one")
    admitted(memory, context, "以后图表都用蓝色系")
    stale = memory.charts.list("alice")
    old = uuid4()
    asyncio.run(memory.prepare(context, "以后图表都用红色系", old))
    memory.settings("alice", False)
    memory.settings("alice", True)
    memory.admitted(context, old)
    assert memory.charts.list("alice")["items"][0]["value"] == "blue"
    memory.forget("alice")
    memory.settings("alice", True)
    memory.admitted(context, old)
    with pytest.raises(ValueError):
        memory.charts.edit(
            "alice",
            PreferenceEdit(
                request_id="stale",
                epoch=stale["epoch"],
                revision=stale["revision"],
                key="palette",
                value="red",
            ),
        )
    assert memory.charts.list("alice")["items"] == []
    with memory.connect() as db:
        assert db.execute("SELECT count(*) FROM chart_preferences").fetchone()[0] == 0
        assert not any(
            r[0] for r in db.execute("SELECT content FROM memory_outbox WHERE kind!='delete'")
        )
        assert not any(r[0] for r in db.execute("SELECT instructions FROM memory_requests"))
    asyncio.run(memory.drain())
    assert memory.client.writes == [] and memory.client.deleted


def test_single_key_delete_scrubs_basis_and_respects_pause(memory):
    context = ExecutionContext("alice", "one")
    admitted(memory, context, "以后图表用蓝色系，字号18")
    memory.settings("alice", False)
    edit(memory, "alice", "palette", None)
    state = memory.charts.list("alice")
    assert [r["key"] for r in state["items"]] == ["font_size"]
    assert all(not r["evidence"] for r in state["items"])
    asyncio.run(memory.drain())
    assert memory.client.writes == []
    memory.settings("alice", True)
    assert [r["key"] for r in memory.charts.list("alice")["items"]] == ["font_size"]


def prepare_job(pipeline, memory):
    app, context, old, *_ = pipeline
    app.preferences = memory.charts
    parent(app, context)
    edit(memory, context.user_id, "palette", "blue")
    refs = app.require_snapshot(context, old["task_id"])["payload"]["datasets"][0]["reference"]
    app.jobs.cancel(context, old["task_id"])
    job = asyncio.run(
        app.create(
            context,
            CreateVisualization(request_id="drawing", intent="绘制本页轨迹", data_refs=[refs]),
            parent_run_id="run_fixture",
        )
    )
    return app, context, job


def test_generic_memory_api_keeps_versions_and_specialized_routes_are_removed(memory):
    web = FastAPI()
    web.include_router(router)
    web.state.memory_runtime = memory
    web.dependency_overrides[verify_bearer] = lambda: None
    web.dependency_overrides[get_hermes_owner] = lambda: "alice"

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=web), base_url="http://test"
        ) as client:
            path = "/api/v1/hermes/memory"
            assert (await client.get(path + "/chart-preferences")).status_code == 404
            assert (await client.post(path + "/chart-preferences", json={})).status_code == 404
            assert path + "/chart-preferences" not in web.openapi()["paths"]
            state = (await client.get(path)).json()
            body = {
                "request_id": str(uuid4()),
                "epoch": state["epoch"],
                "revision": state["chart_revision"],
                "content": "请更正，以后图表用蓝色",
            }
            assert (await client.post(path + "/corrections", json=body)).status_code == 202
            assert memory.charts.list("alice")["items"][0]["value"] == "blue"
            assert (await client.get(path)).json()["chart_revision"] > state["chart_revision"]
            assert (
                await client.post(path + "/corrections", json=body | {"owner": "bob"})
            ).status_code == 422
            web.dependency_overrides[get_hermes_owner] = lambda: "bob"
            assert (await client.get(path)).json()["chart_revision"] == 0
            web.dependency_overrides[get_hermes_owner] = lambda: "alice"
            assert (await client.delete(path)).status_code == 202
            assert (await client.get(path)).json()["epoch"] > state["epoch"]
            assert (await client.post(path + "/corrections", json=body)).status_code == 409

    asyncio.run(exercise())


def test_native_question_is_exact_owner_scoped_and_integrity_checked(tmp_path):
    import hashlib

    from hermes_runtime.registry import RunRegistry

    registry = RunRegistry(tmp_path / "registry.sqlite", workspace_root=tmp_path)
    thread = registry.create_thread("alice")["thread_id"]
    context = ExecutionContext("alice", thread)
    question = "请绘制本页数据，蓝色只用于这张图，不要记住。"
    request = uuid4().hex
    registry.reserve_request(
        context, request, hashlib.sha256(question.encode()).hexdigest(), question
    )
    registry.bind(context, request, "run_native")
    assert registry.original_question(context, "run_native") == question
    with pytest.raises(LookupError):
        registry.original_question(ExecutionContext("bob", thread), "run_native")
    with registry._connect() as db:
        db.execute("UPDATE conversation_turns SET input='篡改的用户偏好'")
    with pytest.raises(ValueError, match="trusted_user_message"):
        registry.original_question(context, "run_native")


def test_legacy_memory_table_writes_and_lifecycle_remain_compatible(memory):
    context = ExecutionContext("alice", "legacy-thread")
    request = uuid4()
    identity = context.scope_key + ":" + str(request)
    owner = memory.owner(context.user_id)
    with memory.connect() as db:
        assert len(list(db.execute("PRAGMA table_info(memory_users)"))) == 4
        assert len(list(db.execute("PRAGMA table_info(memory_requests)"))) == 9
        db.execute("INSERT INTO memory_users VALUES(?,1,1,0)", (owner,))
        db.execute(
            "INSERT INTO memory_requests VALUES(?,?,1,'sha','','以后图表红色系','legacy','prepared',0)",
            (identity, owner),
        )
    edit(memory, context.user_id, "palette", "blue")
    with memory.connect() as db:
        db.execute("UPDATE memory_users SET enabled=0 WHERE owner=?", (owner,))
        db.execute("UPDATE memory_users SET enabled=1 WHERE owner=?", (owner,))
    memory.admitted(context, request)
    assert memory.charts.list(context.user_id)["items"][0]["value"] == "blue"
    with memory.connect() as db:
        db.execute("UPDATE memory_users SET epoch=epoch+1,enabled=0 WHERE owner=?", (owner,))
    assert memory.charts.list(context.user_id)["items"] == []
