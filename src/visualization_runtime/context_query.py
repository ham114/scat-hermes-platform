"""Specialist context queries create a new common version, never one-sided hints."""

import json

from visualization_runtime.snapshots import digest
from visualization_runtime.store import JobConflict, canonical


async def supplement(app, context, task_id, worker, generation, query):
    from hermes_runtime.unified_memory import configured

    request = app.jobs.get(context, task_id)["request"]
    common = request.shared_context
    if common is None or not isinstance(query, str) or not query.strip():
        raise JobConflict("invalid_context_query")
    previous = common.get("specialist_queries", [])
    query_sha = digest(query)
    if any(value["query_sha"] == query_sha for value in previous):
        raise JobConflict("context_query_no_new_evidence")
    from core import settings
    from hermes_runtime.registry import RunRegistry
    from hermes_runtime.skills import checked_path

    root = app.snapshots.workspace_root
    registry = RunRegistry(checked_path(root, settings.HERMES_STATE_FILE), workspace_root=root)
    memory = configured(root, registry)
    if memory is None:
        raise JobConflict("memory_context_unavailable")
    try:
        memory.require_fence(context.user_id, common["memory"]["fence"])
        receipt = await memory.ask(
            context, query, digest([common["user_event_id"], query_sha]), common["user_event_id"]
        )
        with app.jobs.transaction() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS visualization_context_queries(task_id TEXT NOT NULL,query_sha TEXT NOT NULL,operation_id TEXT NOT NULL,state TEXT NOT NULL,PRIMARY KEY(task_id,query_sha))"
            )
            db.execute(
                "INSERT OR REPLACE INTO visualization_context_queries VALUES(?,?,?,?)",
                (task_id, query_sha, receipt["id"], receipt["state"]),
            )
        if receipt["state"] != "acknowledged":
            raise JobConflict("context_query_outcome_unknown")
    finally:
        await memory.aclose()
    updated = json.loads(canonical(common))
    updated["revision"] += 1
    updated["specialist_queries"] = previous + [
        {
            "query_sha": query_sha,
            "receipt": json.loads(receipt["receipt"]),
            "operation_id": receipt["id"],
        }
    ]
    updated["context_id"] = digest({k: v for k, v in updated.items() if k != "context_id"})
    with app.jobs.transaction() as db:
        row = app.jobs._fence(db, task_id, worker, generation)
        if row["request_sha"] != digest(request.model_dump(mode="json")):
            raise JobConflict("shared_context_version_changed")
        db.execute(
            "CREATE TABLE IF NOT EXISTS visualization_context_versions(task_id TEXT NOT NULL,revision INTEGER NOT NULL,body TEXT NOT NULL,sha TEXT NOT NULL,PRIMARY KEY(task_id,revision))"
        )
        for packet in [common, updated]:
            db.execute(
                "INSERT OR IGNORE INTO visualization_context_versions VALUES(?,?,?,?)",
                (task_id, packet["revision"], canonical(packet), digest(packet)),
            )
        new = request.model_copy(
            update={
                "shared_context": updated,
                "shared_context_sha256": digest(updated),
                "preferences_round": request.preferences_round + 1,
            }
        )
        db.execute(
            "UPDATE visualization_jobs SET request=?,request_sha=?,phase='generating' WHERE task_id=?",
            (canonical(new.model_dump(mode="json")), digest(new.model_dump(mode="json")), task_id),
        )
        app.jobs._event(db, row, "context_supplemented")
