import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from hermes_runtime.honcho_v3 import HonchoV3Client
from hermes_runtime.registry import RunRegistry
from hermes_runtime.turn_context import TurnContextRuntime
from hermes_runtime.unified_memory import UnifiedMemoryRuntime


class Honcho:
    """Contract replay, not a claim about real Honcho inference."""

    def __init__(self):
        self.calls = []
        self.messages = {}
        self.conclusions = {}
        self.timeout_message = False
        self.timeout_conclusion = False
        self.context_messages = []

    def __call__(self, request):
        path = request.url.path.removeprefix("/v3")
        body = json.loads(request.content or "{}")
        self.calls.append((request.method, path, body))
        parts = path.split("/")
        workspace = parts[2] if len(parts) > 2 else ""
        if path.endswith("/messages/list"):
            return httpx.Response(
                200, json={"items": self.messages.get((workspace, parts[4]), []), "pages": 1}
            )
        if path.endswith("/messages"):
            rows = self.messages.setdefault((workspace, parts[4]), [])
            value = body["messages"][0] | {"id": uuid4().hex}
            rows.append(value)
            if self.timeout_message:
                self.timeout_message = False
                raise httpx.ReadTimeout("received", request=request)
            return httpx.Response(201, json=[value])
        if path.endswith("/conclusions/list"):
            return httpx.Response(
                200, json={"items": self.conclusions.get(workspace, []), "pages": 1}
            )
        if path.endswith("/conclusions"):
            value = body["conclusions"][0] | {"id": uuid4().hex, "source_ids": []}
            self.conclusions.setdefault(workspace, []).append(value)
            if self.timeout_conclusion:
                self.timeout_conclusion = False
                raise httpx.ReadTimeout("received", request=request)
            return httpx.Response(201, json=[value])
        if path.endswith("/context"):
            return httpx.Response(
                200,
                json={
                    "peer_card": "",
                    "representation": "",
                    "messages": self.context_messages if "/sessions/" in path else [],
                    "summary": "Honcho session summary" if "/sessions/" in path else None,
                },
            )
        if path == "/workspaces/list":
            return httpx.Response(200, json={"items": [], "pages": 1})
        return httpx.Response(200, json={"id": body.get("id", "unused")})


@pytest.fixture
def setup(tmp_path):
    key = tmp_path / "identity"
    key.write_text("x" * 40)
    key.chmod(0o600)
    policy = SimpleNamespace(
        identity_key="identity", state="memory.sqlite", base_url="http://127.0.0.1:18140"
    )
    registry = RunRegistry(tmp_path / "bindings.sqlite", workspace_root=tmp_path)
    native = Honcho()
    client = HonchoV3Client(
        policy.base_url, "synthetic-signing-key", transport=httpx.MockTransport(native)
    )
    memory = UnifiedMemoryRuntime(tmp_path, policy, registry=registry, client=client)
    ctx = registry.require_thread("alice", registry.create_thread("alice")["thread_id"])
    return registry, native, memory, ctx


def accept(registry, memory, context, text):
    request = str(uuid4())
    registry.reserve_request(
        context,
        request,
        hashlib.sha256(text.encode()).hexdigest(),
        text,
        memory_epoch=memory.fence(context.user_id)["epoch"],
        memory_revision=memory.fence(context.user_id)["revision"],
        memory_enabled=memory.fence(context.user_id)["enabled"],
    )
    run = "run_" + uuid4().hex
    registry.bind(context, request, run)
    registry.finish_run(context, run)
    return request


def legacy_migration_fixture(setup):
    import sqlite3

    from hermes_runtime.conversation_events import canonical
    from hermes_runtime.memory_migration import digest

    registry, native, memory, ctx = setup
    memory.fence(ctx.user_id)
    path = registry.root if hasattr(registry, "root") else registry.path.parent
    tasks = path / "legacy-tasks.sqlite"
    texts = ["以后地速图默认米/秒，除非明确仅本图用节。", "后续高度图默认用米，英尺乘0.3048。"]
    with memory.connect() as db:
        db.executescript("""
        CREATE TABLE chart_memory_state(owner TEXT,revision INTEGER);
        CREATE TABLE chart_preferences(id TEXT,owner TEXT,epoch INTEGER,confidence TEXT,state TEXT,
          evidence TEXT,source_artifact TEXT);
        """)
        db.execute("INSERT INTO chart_memory_state VALUES(?,2)", (memory.owner(ctx.user_id),))
        for i, text in enumerate(texts):
            db.execute(
                "INSERT INTO chart_preferences VALUES(?,?,1,'explicit','active',?,?)",
                (str(i), memory.owner(ctx.user_id), text, "parent-" + str(i)),
            )
        db.execute(
            "INSERT INTO memory_outbox(id,owner,epoch,workspace,session,content,kind,state,created,protocol) VALUES('old-unknown',?,1,'old','old','old','correction','unknown',1,1)",
            (memory.owner(ctx.user_id),),
        )
    with sqlite3.connect(tasks) as db:
        db.executescript("""
        CREATE TABLE visualization_jobs(task_id TEXT,owner TEXT,thread TEXT,request_id TEXT,request TEXT,request_sha TEXT,created REAL);
        CREATE TABLE visualization_publications(artifact_id TEXT,owner TEXT,thread TEXT,manifest TEXT,manifest_sha TEXT);
        CREATE TABLE visualization_dialogue(owner TEXT,thread TEXT,source_id TEXT,role TEXT,content TEXT,content_sha TEXT,at REAL);
        CREATE TABLE provider_calls(id TEXT,state TEXT);
        INSERT INTO provider_calls VALUES('paid-unknown','unknown');
        """)
        for i, text in enumerate(texts):
            parent = "parent-" + str(i)
            request = dict(parent_artifact_id=parent, intent="原图\n用户本次修改要求：" + text)
            db.execute(
                "INSERT INTO visualization_publications VALUES(?,?,?,?,?)",
                (parent, ctx.user_id, ctx.thread_id, "{}", digest({})),
            )
            db.execute(
                "INSERT INTO visualization_jobs VALUES(?,?,?,?,?,?,?)",
                (
                    str(i),
                    ctx.user_id,
                    ctx.thread_id,
                    str(uuid4()),
                    canonical(request),
                    digest(request),
                    i + 2,
                ),
            )
        db.execute(
            "INSERT INTO visualization_dialogue VALUES(?,?,?,'user',?,?,2)",
            (
                ctx.user_id,
                ctx.thread_id,
                "chart:feedback-0",
                texts[0],
                hashlib.sha256(texts[0].encode()).hexdigest(),
            ),
        )
        db.execute(
            "INSERT INTO visualization_dialogue VALUES(?,?,?,'assistant',?,?,2)",
            (
                ctx.user_id,
                ctx.thread_id,
                "assistant-only",
                "以后都用节",
                hashlib.sha256("以后都用节".encode()).hexdigest(),
            ),
        )
    with registry._connect() as db:
        text = "请画合成图"
        db.execute(
            "INSERT INTO conversation_turns(scope_key,request_id,input,input_sha,status,created_at,output) VALUES(?,?,?,?,?,?,?)",
            (
                ctx.scope_key,
                str(uuid4()),
                text,
                hashlib.sha256(text.encode()).hexdigest(),
                "completed",
                1,
                "机器人说以后默认用节",
            ),
        )
    return tasks, texts


@pytest.mark.asyncio
async def test_legacy_migration_is_idempotent_without_replaying_history_or_unknown(setup):
    import sqlite3

    from hermes_runtime.memory_migration import apply, report

    registry, native, memory, ctx = setup
    tasks, texts = legacy_migration_fixture(setup)
    before = tasks.read_bytes()
    plan = report(registry.path, tasks, memory.path, memory.identity)
    assert len(plan["events"]) == 3 and len(plan["imports"]) == 2 and not plan["unresolved"]
    assert not any(v["content"].startswith("机器人") for v in plan["events"])
    await apply(plan, registry, memory)
    await memory.drain()
    await apply(report(registry.path, tasks, memory.path, memory.identity), registry, memory)
    with registry._connect() as db:
        assert {
            v[0]
            for v in db.execute("SELECT created_at FROM conversation_events WHERE actor='user'")
        } == {1, 2, 3}
    assert tasks.read_bytes() == before
    assert not native.messages
    values = await memory.client.conclusions(memory.workspace(memory.owner(ctx.user_id), 1))
    assert {v["content"] for v in values} == set(texts)
    assert len([v for v in native.calls if v[1].endswith("/conclusions")]) == 2
    assert memory.fence(ctx.user_id)["revision"] == 2
    with memory.connect() as db:
        assert (
            db.execute("SELECT state FROM memory_outbox WHERE id='old-unknown'").fetchone()[0]
            == "unknown"
        )
    with sqlite3.connect(tasks) as db:
        assert db.execute("SELECT state FROM provider_calls").fetchone()[0] == "unknown"
    assert registry.legacy_events(ctx) == []
    await memory.aclose()


@pytest.mark.asyncio
async def test_migration_lost_remote_receipt_reconciles_without_second_create(setup):
    from hermes_runtime.memory_migration import apply, report

    registry, native, memory, ctx = setup
    tasks, _texts = legacy_migration_fixture(setup)
    native.timeout_conclusion = True
    await apply(report(registry.path, tasks, memory.path, memory.identity), registry, memory)
    assert len([v for v in native.calls if v[1].endswith("/conclusions")]) == 2
    with memory.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM memory_operations WHERE state='acknowledged'"
            ).fetchone()[0]
            == 2
        )
    await memory.aclose()


@pytest.mark.asyncio
async def test_migration_excludes_old_epoch_and_never_reimports_after_clear(setup):
    from hermes_runtime.memory_migration import apply, report

    registry, native, memory, ctx = setup
    tasks, texts = legacy_migration_fixture(setup)
    with memory.connect() as db:
        db.execute("UPDATE chart_preferences SET epoch=0 WHERE id='1'")
    plan = report(registry.path, tasks, memory.path, memory.identity)
    assert len(plan["excluded"]) == 1 and len(plan["imports"]) == 1
    await apply(plan, registry, memory)
    memory.forget(ctx.user_id)
    memory.settings(ctx.user_id, True)
    await apply(plan, registry, memory)
    values = await memory.client.conclusions(memory.workspace(memory.owner(ctx.user_id), 2))
    assert values == []
    assert len([v for v in native.calls if v[1].endswith("/conclusions")]) == 1
    await memory.aclose()


@pytest.mark.asyncio
async def test_migration_blocks_unverified_source_before_remote_write(setup):
    from hermes_runtime.memory_migration import apply, report

    registry, native, memory, ctx = setup
    tasks, _texts = legacy_migration_fixture(setup)
    with memory.connect() as db:
        db.execute("UPDATE chart_preferences SET evidence='并非用户说过的话' WHERE id='1'")
    plan = report(registry.path, tasks, memory.path, memory.identity)
    assert len(plan["unresolved"]) == 1
    with pytest.raises(ValueError, match="migration_plan_unverified"):
        await apply(plan, registry, memory)
    assert native.calls == []
    await memory.aclose()


@pytest.mark.asyncio
async def test_migration_reuses_exact_existing_honcho_receipts_with_events(setup, monkeypatch):
    from hermes_runtime.memory_migration import apply, report

    registry, native, memory, ctx = setup
    tasks, texts = legacy_migration_fixture(setup)
    workspace = memory.workspace(memory.owner(ctx.user_id), 1)
    for text in texts:
        await memory.client.remember(workspace, ctx.thread_id, text)

    async def exists(_workspace):
        return True

    monkeypatch.setattr(memory.client, "exists", exists)
    before = len([v for v in native.calls if v[1].endswith("/conclusions")])
    await apply(report(registry.path, tasks, memory.path, memory.identity), registry, memory)
    assert len([v for v in native.calls if v[1].endswith("/conclusions")]) == before
    with registry._connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM conversation_events WHERE kind='memory.operation'"
            ).fetchone()[0]
            == 2
        )
    await memory.aclose()


@pytest.mark.asyncio
async def test_all_user_events_are_delivered_once_without_per_turn_extraction(setup):
    registry, native, memory, ctx = setup
    runtime = TurnContextRuntime(registry, memory)
    for text in ["画速度图", "只调整这张的颜色", "换一组数据"]:
        request = accept(registry, memory, ctx, text)
        snapshot = await runtime.build(ctx, text, request)
        assert snapshot["user_message"] == text
        await memory.drain()
        await memory.drain()
    delivered = [c for c in native.calls if c[1].endswith("/messages")]
    assert len(delivered) == 3
    assert all(c[2]["messages"][0]["peer_id"] == "user" for c in delivered)
    assert not any(c[1].endswith("/conclusions") for c in native.calls)
    assert sum(c[1].endswith("/context") for c in native.calls) == 6
    with memory.connect() as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='chart_preferences'"
        ).fetchone()
    await memory.aclose()


@pytest.mark.asyncio
async def test_honcho_exhaustive_messages_are_archived_without_reentering_turn_context(setup):
    registry, native, memory, ctx = setup
    runtime = TurnContextRuntime(registry, memory)
    sizes = []
    for count in (20, 100, 140):
        native.context_messages = [
            {"id": str(i), "content": "HONCHO_RAW_REPLAY_" + "historical text " * 500}
            for i in range(count)
        ]
        text = "当前原话必须完整保留 " + str(count)
        request = accept(registry, memory, ctx, text)
        snapshot = await runtime.build(ctx, text, request)
        session = snapshot["memory"]["honcho"]["session"]
        assert session["summary"] == "Honcho session summary"
        assert "messages" not in session
        assert session["message_history"]["count"] == count
        assert session["message_history"]["read_via"] == "memory_control.read_events"
        assert snapshot["user_message"] == text
        assert "HONCHO_RAW_REPLAY_" not in json.dumps(snapshot)
        assert len(native.context_messages) == count
        sizes.append(len(json.dumps(snapshot)))
    assert max(sizes) - min(sizes) < 2000
    await memory.aclose()


@pytest.mark.asyncio
async def test_unknown_delivery_is_reconciled_without_post_replay(setup):
    registry, native, memory, ctx = setup
    accept(registry, memory, ctx, "普通请求也要入Honcho")
    native.timeout_message = True
    await memory.drain()
    assert memory.status("alice")["queue"]["unknown"] == 1
    await memory.drain()
    assert memory.status("alice")["queue"]["acknowledged"] == 1
    assert sum(c[1].endswith("/messages") for c in native.calls) == 1
    await memory.aclose()


@pytest.mark.asyncio
async def test_explicit_default_new_session_and_long_unrelated_dialogue(setup):
    registry, native, memory, ctx = setup
    runtime = TurnContextRuntime(registry, memory)
    text = "以后没有特别说明，地速默认用米/秒"
    request = accept(registry, memory, ctx, text)
    snapshot = await runtime.build(ctx, text, request)
    operation = await memory.operate(ctx, "stable-operation", snapshot["user_event_id"], "remember")
    assert operation["state"] == "acknowledged"
    other = registry.require_thread("alice", registry.create_thread("alice")["thread_id"])
    for i in range(140):
        message = "绘制方向玫瑰图，不改变其他约定。" + ("说明 " * 60) + str(i)
        current = accept(registry, memory, other, message)
        snapshot = await runtime.build(other, message, current)
    assert len(snapshot["recent_events"]) < 140
    assert text in json.dumps(snapshot["memory"], ensure_ascii=False)
    assert snapshot["archive"]["before_sequence"] > 1
    reopened = TurnContextRuntime(
        RunRegistry(registry.path, workspace_root=registry.path.parent), memory
    )
    assert reopened.load(other, current) == snapshot
    with pytest.raises(ValueError):
        await memory.operate(other, "forged", snapshot["user_event_id"] + "x", "remember")
    await memory.aclose()


@pytest.mark.asyncio
async def test_unknown_conclusion_uses_real_receipt_without_resending(setup):
    registry, native, memory, ctx = setup
    text = "请记住，高度默认米"
    req = accept(registry, memory, ctx, text)
    snapshot = await TurnContextRuntime(registry, memory).build(ctx, text, req)
    native.timeout_conclusion = True
    row = await memory.operate(ctx, "op", snapshot["user_event_id"], "remember")
    assert row["state"] == "unknown"
    assert (await memory.operate(ctx, "op", snapshot["user_event_id"], "remember"))[
        "state"
    ] == "unknown"
    row = await memory.reconcile_operation(ctx, row["id"])
    assert row["state"] == "acknowledged"
    assert json.loads(row["receipt"])["id"]
    assert sum(c[1].endswith("/conclusions") for c in native.calls) == 1
    await memory.aclose()


@pytest.mark.asyncio
async def test_pause_clear_and_retraction_do_not_restore_old_epoch(setup):
    registry, native, memory, ctx = setup
    runtime = TurnContextRuntime(registry, memory)
    ids = []
    for text in ["以后地速默认米/秒", "以后高度默认米"]:
        req = accept(registry, memory, ctx, text)
        snap = await runtime.build(ctx, text, req)
        row = await memory.operate(ctx, req, snap["user_event_id"], "remember")
        ids.append(json.loads(row["receipt"])["id"])
    old_workspace = memory.workspace(memory.owner("alice"), memory.fence("alice")["epoch"])
    text = "撤销地速默认，保留高度默认"
    req = accept(registry, memory, ctx, text)
    snap = await runtime.build(ctx, text, req)
    row = await memory.operate(ctx, req, snap["user_event_id"], "forget_one", [ids[0]])
    assert row["state"] == "acknowledged"
    value = await memory.recall(ctx)
    contents = [r["content"] for r in value["honcho"]["conclusions"]]
    assert contents == ["以后高度默认米"]
    # A late old worker can still write to its old namespace; readers cannot.
    native.conclusions[old_workspace].append(
        {"id": "late", "content": "旧默认复活", "observer_id": "user", "observed_id": "user"}
    )
    assert "旧默认复活" not in json.dumps(await memory.recall(ctx), ensure_ascii=False)
    memory.settings("alice", False)
    calls = len(native.calls)
    req = accept(registry, memory, ctx, "暂停时的新默认不学习")
    snap = await runtime.build(ctx, "暂停时的新默认不学习", req)
    await memory.drain()
    assert not snap["memory"]["enabled"]
    # drain may perform old-epoch idempotent deletion, but no new message POST.
    assert not any(c[1].endswith("/messages") for c in native.calls[calls:])
    memory.forget("alice")
    memory.settings("alice", True)
    assert not (await memory.recall(ctx))["honcho"]["conclusions"]
    with pytest.raises(ValueError, match="memory_context_revoked"):
        runtime.load(ctx, req)
    await memory.aclose()


def test_honcho_observation_crosses_old_daily_and_campaign_limits(tmp_path):
    from hermes_runtime.daily_budget import DailyBudget

    ledger = DailyBudget(
        tmp_path / "usage.sqlite",
        daily_requests=1,
        daily_units=1,
        lifetime_requests=1,
        lifetime_units=1,
        campaign={"id": "expired", "max_requests": 1, "max_units": 1, "expires_at": 1},
    )
    ids = [ledger.observe("memory", b"synthetic request", 2000001) for _ in range(3)]
    assert len(set(ids)) == 3
    ledger.finish(ids[-1], "ok", {"prompt_tokens": 2000001, "completion_tokens": 2})


@pytest.mark.asyncio
async def test_pause_resume_without_draining_never_learns_paused_events(setup):
    registry, native, memory, ctx = setup
    memory.settings("alice", False)
    accept(registry, memory, ctx, "暂停期间以后都用节")
    memory.settings("alice", True)
    await memory.drain()
    assert not any(call[1].endswith("/messages") for call in native.calls)
    await memory.aclose()


@pytest.mark.asyncio
async def test_generic_memory_page_uses_the_same_explicit_honcho_receipts(setup):
    registry, native, memory, ctx = setup
    request = uuid4()
    row = await memory.correct_async("alice", "以后高度使用米", request)
    assert row["state"] == "acknowledged"
    assert memory.corrections("alice")["items"][0]["request_id"] == str(request)
    assert isinstance((await memory.context("alice"))["context"], str)
    await memory.aclose()


def test_unknown_memory_provider_fingerprints_cannot_be_replayed(tmp_path):
    from hermes_runtime.daily_budget import DailyBudget, UnresolvedModelCall

    ledger = DailyBudget(tmp_path / "usage.sqlite")
    identity = ledger.observe("memory", b"same body", 100, protect_unknown=True)
    ledger.finish(identity, "unknown")
    with pytest.raises(UnresolvedModelCall):
        ledger.observe("memory", b"same body", 100, protect_unknown=True)
    assert ledger.observe("memory", b"a different request", 100, protect_unknown=True) != identity


@pytest.mark.asyncio
async def test_pause_during_survivor_copy_stops_remaining_writes(setup):
    registry, native, memory, ctx = setup
    runtime = TurnContextRuntime(registry, memory)
    identifiers = []
    for text in ["以后地速默认米/秒", "以后高度默认米", "以后时间使用UTC"]:
        request = accept(registry, memory, ctx, text)
        snap = await runtime.build(ctx, text, request)
        row = await memory.operate(ctx, request, snap["user_event_id"], "remember")
        identifiers.append(json.loads(row["receipt"])["id"])
    original = memory.client.remember

    async def pause_after_write(*args):
        saved = await original(*args)
        memory.settings("alice", False)
        return saved

    memory.client.remember = pause_after_write
    text = "撤回地速默认，其他约定保留"
    request = accept(registry, memory, ctx, text)
    snap = await runtime.build(ctx, text, request)
    before = sum(call[1].endswith("/conclusions") for call in native.calls)
    row = await memory.operate(ctx, request, snap["user_event_id"], "forget_one", identifiers[:1])
    assert row["state"] == "revoked"
    assert sum(call[1].endswith("/conclusions") for call in native.calls) == before + 1
    memory.settings("alice", True)
    assert (await memory.reconcile_operation(ctx, row["id"]))["state"] == "revoked"
    assert sum(call[1].endswith("/conclusions") for call in native.calls) == before + 1
    await memory.aclose()


@pytest.mark.asyncio
async def test_partial_survivor_copy_recovers_once_with_concurrent_reconciliation(setup):
    import asyncio

    registry, native, memory, ctx = setup
    runtime = TurnContextRuntime(registry, memory)
    identifiers = []
    for text in ["以后地速默认米/秒", "以后高度默认米", "以后时间使用UTC"]:
        request = accept(registry, memory, ctx, text)
        snap = await runtime.build(ctx, text, request)
        row = await memory.operate(ctx, request, snap["user_event_id"], "remember")
        identifiers.append(json.loads(row["receipt"])["id"])
    text = "撤回地速默认，其他约定保留"
    request = accept(registry, memory, ctx, text)
    snap = await runtime.build(ctx, text, request)
    native.timeout_conclusion = True
    row = await memory.operate(ctx, request, snap["user_event_id"], "forget_one", identifiers[:1])
    assert row["state"] == "unknown"
    original = memory.client.remember

    async def yield_before_write(*args):
        await asyncio.sleep(0)
        return await original(*args)

    memory.client.remember = yield_before_write
    await asyncio.gather(
        memory.reconcile_operation(ctx, row["id"]), memory.reconcile_operation(ctx, row["id"])
    )
    recalled = await memory.recall(ctx)
    assert sorted(c["content"] for c in recalled["honcho"]["conclusions"]) == sorted(
        ["以后高度默认米", "以后时间使用UTC"]
    )
    assert sum(call[1].endswith("/conclusions") for call in native.calls) == 5
    await memory.aclose()
