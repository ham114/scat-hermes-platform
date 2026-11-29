"""Explicit, source-verified legacy import. Reporting never initializes live stores.

Historical inputs become archive events with learning disabled. Only active,
current-epoch explicit preferences with a verified original user source become
Honcho operations. Legacy receipts, jobs and unknown calls remain untouched.
"""

import hashlib
import hmac
import json
import sqlite3
import time
from contextlib import closing

from application.context import ExecutionContext
from hermes_runtime.conversation_events import canonical


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def readonly(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def rows(db, table):
    exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return [dict(row) for row in db.execute('SELECT * FROM "' + table + '"')] if exists else []


def report(bindings, tasks, memory, identity):
    with closing(readonly(bindings)) as db:
        threads = rows(db, "runtime_threads")
        turns = rows(db, "conversation_turns")
    contexts = {
        ExecutionContext(row["owner_id"], row["thread_id"]).scope_key: ExecutionContext(
            row["owner_id"], row["thread_id"]
        )
        for row in threads
    }
    owners = {
        hmac.new(identity.encode(), ctx.user_id.encode(), hashlib.sha256).hexdigest(): ctx.user_id
        for ctx in contexts.values()
    }
    events = []
    for turn in turns:
        if turn["input"] is None:
            continue
        ctx = contexts.get(turn["scope_key"])
        if ctx is None or hashlib.sha256(turn["input"].encode()).hexdigest() != turn["input_sha"]:
            raise ValueError("legacy_chat_source_invalid")
        events.append(
            dict(
                owner=ctx.user_id,
                thread=ctx.thread_id,
                request_id=turn["request_id"],
                content=turn["input"],
                source_ref="request:" + turn["request_id"],
                kind="user.message",
                at=turn["created_at"] or 0,
                target=None,
            )
        )
    with closing(readonly(tasks)) as db:
        dialogue = rows(db, "visualization_dialogue")
        jobs = rows(db, "visualization_jobs")
        publications = {row["artifact_id"]: row for row in rows(db, "visualization_publications")}
    revisions = []
    for publication in publications.values():
        if digest(json.loads(publication["manifest"])) != publication["manifest_sha"]:
            raise ValueError("legacy_artifact_source_invalid")
    for job in jobs:
        request = json.loads(job["request"])
        if digest(request) != job["request_sha"]:
            raise ValueError("legacy_job_source_invalid")
        parent = publications.get(request.get("parent_artifact_id"))
        if parent is None:
            continue
        if (parent["owner"], parent["thread"]) != (job["owner"], job["thread"]):
            raise ValueError("legacy_revision_owner_invalid")
        delegation = request.get("delegation")
        if delegation:
            content = delegation.get("user_message")
            if content != request["intent"]:
                continue
        else:
            separator = "\n用户本次修改要求："
            if request["intent"].count(separator) != 1:
                continue
            content = request["intent"].split(separator, 1)[1]
        revisions.append(
            dict(
                owner=job["owner"],
                thread=job["thread"],
                request_id=job["request_id"],
                content=content,
                source_ref="legacy-revision:" + job["task_id"],
                kind="user.feedback",
                at=job["created"],
                target=parent["artifact_id"],
            )
        )
    for row in dialogue:
        if row["role"] != "user" or row["source_id"].startswith("chat:"):
            continue
        if hashlib.sha256(row["content"].encode()).hexdigest() != row["content_sha"]:
            raise ValueError("legacy_feedback_source_invalid")
        matches = [
            v
            for v in revisions
            if (v["owner"], v["thread"], v["content"])
            == (row["owner"], row["thread"], row["content"])
        ]
        if len(matches) != 1:
            raise ValueError("legacy_feedback_target_unverified")
        source = dict(matches[0])
        source.update(source_ref=row["source_id"], at=row["at"])
        events.append(source)
    for source in revisions:
        if not any(
            (v["owner"], v["thread"], v["content"])
            == (source["owner"], source["thread"], source["content"])
            for v in events
        ):
            events.append(source)
    with closing(readonly(memory)) as db:
        users = [
            {k: row[k] for k in ("owner", "epoch", "enabled", "updated")}
            for row in rows(db, "memory_users")
        ]
        revisions_by_owner = {v["owner"]: v["revision"] for v in rows(db, "chart_memory_state")}
        preferences = rows(db, "chart_preferences")
    user_by_owner = {u["owner"]: u for u in users}
    imports, excluded, unresolved = [], [], []
    for pref in preferences:
        user = user_by_owner.get(pref["owner"])
        if (
            user is None
            or pref["state"] != "active"
            or pref["epoch"] != user["epoch"]
            or not user["enabled"]
        ):
            excluded.append(dict(id=pref["id"], reason="inactive_disabled_or_old_epoch"))
            continue
        owner = owners.get(pref["owner"])
        parent = publications.get(pref["source_artifact"])
        matches = [
            v
            for v in events
            if v["owner"] == owner
            and v["content"] == pref["evidence"]
            and parent
            and v["thread"] == parent["thread"]
            and v["target"] == parent["artifact_id"]
        ]
        from hermes_runtime.honcho_memory import _SECRET

        if (
            pref["confidence"] != "explicit"
            or _SECRET.search(pref["evidence"])
            or not parent
            or parent["owner"] != owner
            or len(matches) != 1
        ):
            unresolved.append(dict(id=pref["id"], reason="explicit_user_source_unverified"))
            continue
        imports.append(
            dict(
                id=pref["id"],
                epoch=user["epoch"],
                owner=owner,
                event_source=matches[0]["source_ref"],
                content=pref["evidence"],
                legacy_sha=digest(pref),
            )
        )
    value = dict(
        schema_version=1,
        users=users,
        revisions=revisions_by_owner,
        events=sorted(events, key=lambda v: (v["at"], v["owner"], v["thread"], v["source_ref"])),
        imports=sorted(imports, key=lambda v: v["id"]),
        excluded=excluded,
        unresolved=unresolved,
    )
    return {**value, "sha256": digest(value)}


def summary(plan):
    return dict(
        sha256=plan["sha256"],
        users=len(plan["users"]),
        archive_events=len(plan["events"]),
        explicit_imports=len(plan["imports"]),
        excluded=plan["excluded"],
        unresolved=plan["unresolved"],
        historical_replay=False,
        assistant_evidence_imported=False,
    )


async def apply(plan, registry, memory):
    if (
        plan["sha256"] != digest({k: v for k, v in plan.items() if k != "sha256"})
        or plan["unresolved"]
    ):
        raise ValueError("migration_plan_unverified")
    with closing(memory.connect()) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS unified_memory_migrations(sha TEXT PRIMARY KEY,state TEXT NOT NULL,created REAL NOT NULL)"
        )
        prior = db.execute(
            "SELECT state FROM unified_memory_migrations WHERE sha=?", (plan["sha256"],)
        ).fetchone()
        if prior and prior[0] == "complete":
            return summary(plan)
        if prior is None:
            for old in plan["users"]:
                current = db.execute(
                    "SELECT * FROM memory_users WHERE owner=?", (old["owner"],)
                ).fetchone()
                if current is None or (current["epoch"], current["enabled"]) != (
                    old["epoch"],
                    old["enabled"],
                ):
                    raise ValueError("migration_memory_epoch_changed")
                db.execute(
                    "UPDATE memory_users SET chart_revision=max(chart_revision,?) WHERE owner=?",
                    (plan["revisions"].get(old["owner"], 0), old["owner"]),
                )
            db.execute(
                "INSERT INTO unified_memory_migrations VALUES(?,'started',?)",
                (plan["sha256"], time.time()),
            )
    event_ids = {}
    for source in plan["events"]:
        ctx = registry.require_thread(source["owner"], source["thread"])
        with closing(registry._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existed = db.execute(
                "SELECT 1 FROM conversation_events WHERE owner=? AND thread_id=? AND source_ref=?",
                (ctx.user_id, ctx.thread_id, source["source_ref"]),
            ).fetchone()
            event = registry._append_event(
                db,
                ctx,
                source["request_id"],
                source["kind"],
                "user",
                source["content"],
                source["source_ref"],
                target_artifact_id=source["target"],
                memory_enabled=False,
            )
            if existed is None:
                db.execute(
                    "UPDATE conversation_events SET created_at=? WHERE event_id=?",
                    (source["at"], event),
                )
        event_ids[(source["owner"], source["source_ref"])] = (ctx, event)
    for item in plan["imports"]:
        ctx, event_id = event_ids[(item["owner"], item["event_source"])]
        fence = memory.fence(ctx.user_id)
        if not fence["enabled"] or fence["epoch"] != item["epoch"]:
            raise ValueError("migration_memory_epoch_changed")
        operation_id = "legacy-source:" + digest([item["owner"], item["epoch"], event_id])
        identity = hashlib.sha256(
            canonical([memory.owner(ctx.user_id), operation_id]).encode()
        ).hexdigest()
        with closing(memory.connect()) as db:
            old = db.execute("SELECT * FROM memory_operations WHERE id=?", (identity,)).fetchone()
        if old is None:
            workspace = memory.workspace(memory.owner(ctx.user_id), fence["epoch"])
            existing = (
                await memory.client.conclusions(workspace)
                if await memory.client.exists(workspace)
                else []
            )
            matches = [
                v
                for v in existing
                if v["content"] == item["content"]
                and v["observer_id"] == v["observed_id"] == "user"
            ]
            if len(matches) > 1:
                raise ValueError("migration_ambiguous_remote_source")
            if matches:
                saved = matches[0]
                with closing(memory.connect()) as db, db:
                    db.execute(
                        "INSERT INTO memory_operations(id,owner,epoch,source_event_id,action,content,targets,state,receipt,created,plan) VALUES(?,?,?,?,'remember',?,'[]','acknowledged',?,?,?)",
                        (
                            identity,
                            memory.owner(ctx.user_id),
                            fence["epoch"],
                            event_id,
                            item["content"],
                            canonical(saved),
                            time.time(),
                            canonical(
                                [dict(content=item["content"], state="acknowledged", receipt=saved)]
                            ),
                        ),
                    )
        result = await memory.operate(ctx, operation_id, event_id, "remember")
        if result["state"] in {"unknown", "sending"}:
            result = await memory.reconcile_operation(ctx, result["id"])
        if result["state"] != "acknowledged":
            raise ValueError("migration_requires_reconciliation")
        memory._operation_event(ctx, result)
    # Historical events are cancelled by their explicit learning-disabled flag;
    # operation events are receipts, never additional training messages.
    memory.relay_events()
    with closing(memory.connect()) as db, db:
        db.execute(
            "UPDATE unified_memory_migrations SET state='complete' WHERE sha=?", (plan["sha256"],)
        )
    return summary(plan)
