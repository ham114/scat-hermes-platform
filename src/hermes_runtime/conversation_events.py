"""Append-only, owner-bound user-visible events in the bindings transaction.

The outbox records delivery intent only. R2 owns remote delivery/reconciliation;
pending never means Honcho has stored or inferred a memory.
"""

import hashlib
import json
import time
from contextlib import closing


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class ConversationEvents:
    def initialize_events(self, db):
        db.executescript("""
        CREATE TABLE IF NOT EXISTS conversation_events(
          sequence INTEGER PRIMARY KEY AUTOINCREMENT,event_id TEXT UNIQUE NOT NULL,
          owner TEXT NOT NULL,thread_id TEXT NOT NULL,request_id TEXT NOT NULL,
          kind TEXT NOT NULL,actor TEXT NOT NULL,content TEXT NOT NULL,
          content_sha TEXT NOT NULL,source_ref TEXT NOT NULL,target_artifact_id TEXT,
          task_id TEXT,memory_epoch INTEGER,created_at REAL NOT NULL,
          UNIQUE(owner,thread_id,source_ref));
        CREATE INDEX IF NOT EXISTS conversation_event_thread
          ON conversation_events(owner,thread_id,sequence);
        CREATE TABLE IF NOT EXISTS conversation_event_outbox(
          event_id TEXT PRIMARY KEY,state TEXT NOT NULL DEFAULT 'pending',
          remote_id TEXT,error_code TEXT);
        CREATE TABLE IF NOT EXISTS conversation_request_targets(
          scope_key TEXT NOT NULL,request_id TEXT NOT NULL,envelope TEXT NOT NULL,
          PRIMARY KEY(scope_key,request_id));
        """)
        for name, decl in [("memory_revision", "INTEGER"), ("memory_enabled", "INTEGER")]:
            if name not in {row[1] for row in db.execute("PRAGMA table_info(conversation_events)")}:
                db.execute("ALTER TABLE conversation_events ADD COLUMN " + name + " " + decl)

    def _append_event(
        self,
        db,
        context,
        request_id,
        kind,
        actor,
        content,
        source_ref,
        *,
        target_artifact_id=None,
        task_id=None,
        memory_epoch=None,
        memory_revision=None,
        memory_enabled=None,
    ):
        from hermes_runtime.registry import RequestConflictError, ThreadNotFoundError

        # Serialize with deletion before writing any event/outbox records.
        if not db.execute(
            "UPDATE runtime_threads SET owner_id=owner_id WHERE thread_id=? AND owner_id=?",
            (context.thread_id, context.user_id),
        ).rowcount:
            raise ThreadNotFoundError("Thread not found")

        sha = hashlib.sha256(content.encode()).hexdigest()
        identity = hashlib.sha256(
            canonical([context.user_id, context.thread_id, source_ref]).encode()
        ).hexdigest()
        old = db.execute(
            "SELECT kind,actor,content_sha,target_artifact_id,task_id FROM conversation_events WHERE event_id=?",
            (identity,),
        ).fetchone()
        values = (kind, actor, sha, target_artifact_id, task_id)
        if old:
            if tuple(old) != values:
                raise RequestConflictError("Event source changed")
            if memory_epoch is not None:
                db.execute(
                    "UPDATE conversation_events SET memory_epoch=?,memory_revision=?,memory_enabled=? WHERE event_id=? AND memory_epoch IS NULL",
                    (
                        memory_epoch,
                        memory_revision,
                        None if memory_enabled is None else int(memory_enabled),
                        identity,
                    ),
                )
            return identity
        db.execute(
            "INSERT INTO conversation_events(event_id,owner,thread_id,request_id,kind,actor,content,content_sha,source_ref,target_artifact_id,task_id,memory_epoch,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                identity,
                context.user_id,
                context.thread_id,
                request_id,
                kind,
                actor,
                content,
                sha,
                source_ref,
                target_artifact_id,
                task_id,
                memory_epoch,
                time.time(),
            ),
        )
        db.execute("INSERT INTO conversation_event_outbox(event_id) VALUES(?)", (identity,))
        db.execute(
            "UPDATE conversation_events SET memory_revision=?,memory_enabled=? WHERE event_id=?",
            (memory_revision, None if memory_enabled is None else int(memory_enabled), identity),
        )
        return identity

    def list_events(self, context, *, after=0, limit=100):
        self.require_thread(context.user_id, context.thread_id)
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("invalid_event_cursor")
        with closing(self._connect()) as db:
            db.row_factory = __import__("sqlite3").Row
            rows = db.execute(
                "SELECT * FROM conversation_events WHERE owner=? AND thread_id=? AND sequence>? ORDER BY sequence LIMIT ?",
                (context.user_id, context.thread_id, after, limit),
            ).fetchall()
        items = [dict(row) for row in rows]
        for item in items:
            if hashlib.sha256(item["content"].encode()).hexdigest() != item["content_sha"]:
                raise ValueError("conversation_event_integrity_failed")
        return {"items": items, "cursor": items[-1]["sequence"] if items else after}

    def request_target(self, context, request_id):
        # Internal runtime callers can predate the thread journal. The lookup
        # remains bound to the owner+thread-derived scope; public entry points
        # validate thread ownership before admission.
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT envelope FROM conversation_request_targets WHERE scope_key=? AND request_id=?",
                (context.scope_key, str(request_id)),
            ).fetchone()
        return json.loads(row[0]) if row else {}

    def append_task_event(
        self,
        context,
        task_id,
        source_ref,
        kind,
        content,
        *,
        request_id="",
        artifact_id=None,
        memory_epoch=None,
        memory_revision=None,
        memory_enabled=None,
    ):
        self.require_thread(context.user_id, context.thread_id)
        if kind not in {"task.state", "artifact.published"}:
            raise ValueError("invalid_task_event")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            return self._append_event(
                db,
                context,
                request_id,
                kind,
                "system",
                content,
                source_ref,
                task_id=task_id,
                target_artifact_id=artifact_id,
                memory_epoch=memory_epoch,
                memory_revision=memory_revision,
                memory_enabled=memory_enabled,
            )

    def legacy_events(self, context, jobs=None):
        """Read-only bridge; validates chat SHA and drops copied chat sources.

        Legacy timestamps order old records only. New acceptance order always
        uses the committed sequence; no production history is auto-imported.
        """
        self.require_thread(context.user_id, context.thread_id)
        items = []
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT id,request_id,input,input_sha,output,status,created_at FROM conversation_turns WHERE scope_key=? ORDER BY id",
                (context.scope_key,),
            ).fetchall()
            active = {
                row[0]
                for row in db.execute(
                    "SELECT source_ref FROM conversation_events WHERE owner=? AND thread_id=?",
                    (context.user_id, context.thread_id),
                )
            }
        for identity, request, text, sha, answer, status, at in rows:
            if text is None:
                continue
            if hashlib.sha256(text.encode()).hexdigest() != sha:
                raise ValueError("trusted_user_message_unavailable")
            if "request:" + request not in active:
                items.append(
                    {
                        "source_ref": "chat:" + str(identity) + ":user",
                        "kind": "user.message",
                        "actor": "user",
                        "content": text,
                        "created_at": at or 0,
                    }
                )
            # Answers are never imported as user evidence.
        if jobs is not None:
            with jobs.transaction() as db:
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='visualization_dialogue'"
                ).fetchone():
                    for row in db.execute(
                        "SELECT source_id,role,content,content_sha,at FROM visualization_dialogue WHERE owner=? AND thread=? ORDER BY at,rowid",
                        (context.user_id, context.thread_id),
                    ):
                        source, role, content, sha, at = row
                        if source.startswith("chat:"):
                            # These are copies, not an additional user message.
                            continue
                        if role != "user" or source in active:
                            continue
                        if hashlib.sha256(content.encode()).hexdigest() != sha:
                            raise ValueError("conversation_event_integrity_failed")
                        items.append(
                            {
                                "source_ref": source,
                                "kind": "user.feedback",
                                "actor": "user",
                                "content": content,
                                "created_at": at,
                            }
                        )
        return sorted(items, key=lambda item: (item["created_at"], item["source_ref"]))

    def relay_task_events(self, context, jobs):
        """Replay the existing task journal; source IDs survive interrupted relays.

        This is a read bridge across databases, not another task producer.
        Only server-owned visible lifecycle fields are copied.
        """
        self.require_thread(context.user_id, context.thread_id)
        with jobs.transaction() as db:
            rows = db.execute(
                "SELECT e.*,j.request_id,p.artifact_id FROM visualization_events e JOIN visualization_jobs j ON j.task_id=e.task_id LEFT JOIN visualization_publications p ON p.task_id=e.task_id WHERE j.owner=? AND j.thread=? ORDER BY e.rowid",
                (context.user_id, context.thread_id),
            ).fetchall()
        for row in rows:
            event = dict(row)
            self.append_task_event(
                context,
                event["task_id"],
                "task-event:" + str(event["id"]),
                "artifact.published" if event["kind"] == "published" else "task.state",
                canonical({k: event[k] for k in ("id", "task_id", "generation", "kind", "at")}),
                request_id=event["request_id"],
                artifact_id=event["artifact_id"] if event["kind"] == "published" else None,
            )

    def request_for_run(self, context, run_id):
        self.require(context, run_id)
        with closing(self._connect()) as db:
            return db.execute(
                "SELECT request_id FROM runtime_runs WHERE scope_key=? AND run_id=?",
                (context.scope_key, run_id),
            ).fetchone()[0]
