"""Owner-scoped chat journal; never reads native sessions, reasoning or credentials."""

import base64
import hashlib
import json
import math
import time
from contextlib import closing


def cursor(kind, scope, position):
    return (
        base64.urlsafe_b64encode(json.dumps([kind, scope, position]).encode()).decode().rstrip("=")
    )


def position(value, kind, scope):
    try:
        if not isinstance(value, str) or len(value) > 512:
            raise ValueError()
        data = json.loads(
            base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        )
        if not isinstance(data, list) or len(data) != 3 or data[:2] != [kind, scope]:
            raise ValueError()
        return data[2]
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("invalid_history_cursor") from None


class ConversationHistory:
    """Mixin over the existing registry connection and ownership checks."""

    def original_question(self, context, run_id):
        self.require(context, run_id)
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT input,input_sha FROM conversation_turns WHERE scope_key=? AND run_id=?",
                (context.scope_key, run_id),
            ).fetchone()
        if (
            row is None
            or not isinstance(row[0], str)
            or hashlib.sha256(row[0].encode()).hexdigest() != row[1]
        ):
            raise ValueError("trusted_user_message_unavailable")
        return row[0]

    def delegation_history(self, context, run_id=None):
        """Trusted user-facing messages only; no native reasoning or tool credentials."""
        self.require_thread(context.user_id, context.thread_id)
        if run_id is not None:
            self.require(context, run_id)
        with closing(self._connect()) as db:
            end = (
                db.execute(
                    "SELECT id FROM conversation_turns WHERE scope_key=? AND run_id=?",
                    (context.scope_key, run_id),
                ).fetchone()
                if run_id
                else None
            )
            if run_id and end is None:
                raise ValueError("trusted_user_message_unavailable")
            rows = db.execute(
                "SELECT id,run_id,input,input_sha,output,status,created_at FROM conversation_turns "
                "WHERE scope_key=? AND id<=? ORDER BY id LIMIT 129",
                (context.scope_key, end[0] if end else 2**63 - 1),
            ).fetchall()
        if len(rows) > 128:
            raise ValueError("visualization_context_too_large")
        messages = []
        for identity, run, question, sha, answer, status, at in rows:
            if question is None:
                continue
            if hashlib.sha256(question.encode()).hexdigest() != sha:
                raise ValueError("trusted_user_message_unavailable")
            source = "chat:" + str(identity)
            messages.append(
                {"source_id": source + ":user", "role": "user", "content": question, "at": at or 0}
            )
            # Large assistant output is not a user requirement. Preserve its
            # absence explicitly rather than truncating a user instruction.
            if run != run_id and status == "completed" and answer:
                content = (
                    answer
                    if len(answer) <= 8000
                    else "[助手长回复未展开；请以用户原话及已登记图表产物为准]"
                )
                messages.append(
                    {
                        "source_id": source + ":assistant",
                        "role": "assistant",
                        "content": content,
                        "at": at or 0,
                    }
                )
        return messages

    def initialize_history(self, db):
        db.executescript("""
            CREATE TABLE IF NOT EXISTS conversation_turns(
                id INTEGER PRIMARY KEY, scope_key TEXT NOT NULL, request_id TEXT NOT NULL,
                run_id TEXT UNIQUE, input TEXT, input_sha TEXT, status TEXT NOT NULL,
                output TEXT, created_at REAL, updated_at REAL, last_sequence INTEGER NOT NULL DEFAULT -1,
                UNIQUE(scope_key,request_id));
            CREATE INDEX IF NOT EXISTS conversation_turn_scope ON conversation_turns(scope_key,id);
            CREATE TABLE IF NOT EXISTS conversation_titles(
                thread_id TEXT PRIMARY KEY, title TEXT NOT NULL, revision INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS conversation_deletions(
                thread_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL);
        """)
        db.execute("BEGIN IMMEDIATE")
        if "error_code" not in {
            row[1] for row in db.execute("PRAGMA table_info(conversation_turns)")
        }:
            db.execute("ALTER TABLE conversation_turns ADD COLUMN error_code TEXT")
        # Original bindings contain no questions. Preserve that absence explicitly.
        db.execute("""INSERT OR IGNORE INTO conversation_turns(scope_key,request_id,run_id,status)
            SELECT scope_key,request_id,run_id,'unavailable' FROM runtime_runs ORDER BY rowid""")

    def record_question(self, db, context, request_id, message, digest):
        row = db.execute(
            "SELECT input_sha FROM conversation_turns WHERE scope_key=? AND request_id=?",
            (context.scope_key, request_id),
        ).fetchone()
        if row:
            if row[0] is not None and row[0] != digest:
                from hermes_runtime.registry import RequestConflictError

                raise RequestConflictError("Request payload changed")
            return
        db.execute(
            "INSERT INTO conversation_turns(scope_key,request_id,input,input_sha,status,created_at,updated_at) VALUES(?,?,?,?,'admitting',?,?)",
            (context.scope_key, request_id, message, digest, time.time(), time.time()),
        )
        title = " ".join(message.split())[:60]
        db.execute(
            "INSERT OR IGNORE INTO conversation_titles VALUES(?,?,1)", (context.thread_id, title)
        )

    def bind_history(self, db, context, request, run):
        db.execute(
            "INSERT OR IGNORE INTO conversation_turns(scope_key,request_id,run_id,status) VALUES(?,?,?,'unavailable')",
            (context.scope_key, request, run),
        )
        db.execute(
            "UPDATE conversation_turns SET status=CASE WHEN input IS NOT NULL AND run_id IS NULL THEN 'started' ELSE status END,run_id=? WHERE scope_key=? AND request_id=?",
            (run, context.scope_key, request),
        )

    def save_delta(self, context, run, sequence, delta):
        if type(sequence) is not int or sequence < 0 or not isinstance(delta, str):
            return
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT output,last_sequence,status FROM conversation_turns WHERE scope_key=? AND run_id=?",
                (context.scope_key, run),
            ).fetchone()
            if (
                not row
                or row[1] >= sequence
                or row[2] in {"completed", "failed", "cancelled", "interrupted"}
            ):
                return
            output = (row[0] or "") + delta
            if len(output.encode()) <= 2 * 1024**2:
                db.execute(
                    "UPDATE conversation_turns SET output=?,last_sequence=?,updated_at=? WHERE scope_key=? AND run_id=?",
                    (output, sequence, time.time(), context.scope_key, run),
                )

    def save_turn(self, context, data):
        self.require(context, data.get("run_id"))
        status = data.get("status")
        if status not in {
            "started",
            "queued",
            "running",
            "completed",
            "failed",
            "cancelled",
            "interrupted",
        }:
            return
        if status == "completed" and (
            data.get("completed") is False or data.get("partial") or data.get("interrupted")
        ):
            status = "interrupted"
        # Running snapshots have no SSE cursor. Mixing them with sequenced deltas
        # would duplicate text during concurrent history reads and reconnection.
        output = (
            data.get("output")
            if status in {"completed", "failed", "cancelled", "interrupted"}
            and isinstance(data.get("output"), str)
            else None
        )
        omitted = output is not None and len(output.encode()) > 2 * 1024**2
        if omitted:
            output = None
        with closing(self._connect()) as db, db:
            db.execute(
                """UPDATE conversation_turns SET status=?,output=CASE WHEN ? THEN NULL ELSE coalesce(?,output) END,updated_at=?
                WHERE scope_key=? AND run_id=? AND (status NOT IN ('completed','failed','cancelled','interrupted') OR (status=? AND output IS NULL))""",
                (status, omitted, output, time.time(), context.scope_key, data["run_id"], status),
            )
            final = db.execute(
                "SELECT request_id,output,status FROM conversation_turns WHERE scope_key=? AND run_id=?",
                (context.scope_key, data["run_id"]),
            ).fetchone()
            if final and final[2] == "completed" and final[1]:
                source_epoch = db.execute(
                    "SELECT memory_epoch,memory_revision,memory_enabled FROM conversation_events WHERE owner=? AND thread_id=? AND source_ref=?",
                    (context.user_id, context.thread_id, "request:" + final[0]),
                ).fetchone()
                self._append_event(
                    db,
                    context,
                    final[0],
                    "assistant.message",
                    "main",
                    final[1],
                    "reply:" + data["run_id"],
                    memory_epoch=source_epoch[0] if source_epoch else 0,
                    memory_revision=source_epoch[1] if source_epoch else None,
                    memory_enabled=bool(source_epoch[2])
                    if source_epoch and source_epoch[2] is not None
                    else None,
                )
            if status == "failed":
                from hermes_runtime.run_failures import public_failure

                code = public_failure(data | {"status": status})["error_code"]
                db.execute(
                    "UPDATE conversation_turns SET error_code=? WHERE scope_key=? AND run_id=? "
                    "AND status='failed' AND (error_code IS NULL OR error_code='run_failed')",
                    (code, context.scope_key, data["run_id"]),
                )

    def history_threads(self, owner, limit=20, after=None):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("invalid_history_limit")
        scope = hashlib.sha256(owner.encode()).hexdigest()
        values = [owner]
        clause = ""
        if after:
            key = position(after, "threads", scope)
            if (
                not isinstance(key, list)
                or len(key) != 2
                or type(key[0]) not in (int, float)
                or not math.isfinite(key[0])
                or not isinstance(key[1], str)
            ):
                raise ValueError("invalid_history_cursor")
            clause = " AND (t.created_at<? OR (t.created_at=? AND t.thread_id<?))"
            values.extend([key[0], key[0], key[1]])
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT t.thread_id,t.created_at,c.title,coalesce(c.revision,0) FROM runtime_threads t LEFT JOIN conversation_titles c ON c.thread_id=t.thread_id WHERE t.owner_id=?"
                + clause
                + " ORDER BY t.created_at DESC,t.thread_id DESC LIMIT ?",
                (*values, limit + 1),
            ).fetchall()
        items = [
            dict(zip(("thread_id", "created_at", "title", "title_revision"), row))
            for row in rows[:limit]
        ]
        return {
            "items": items,
            "next_cursor": cursor("threads", scope, [rows[limit - 1][1], rows[limit - 1][0]])
            if len(rows) > limit
            else None,
        }

    def history_turns(self, context, limit=20, before=None):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("invalid_history_limit")
        key = position(before, "turns", context.scope_key) if before else 2**63 - 1
        if type(key) is not int or not 0 < key <= 2**63 - 1:
            raise ValueError("invalid_history_cursor")
        with closing(self._connect()) as db:
            db.row_factory = __import__("sqlite3").Row
            rows = db.execute(
                "SELECT id,request_id,run_id,input,output,status,created_at,updated_at,last_sequence,error_code FROM conversation_turns WHERE scope_key=? AND id<? ORDER BY id DESC LIMIT ?",
                (context.scope_key, key, limit + 1),
            ).fetchall()
        page = [dict(row) for row in rows[:limit]]
        for item in page:
            item["input_available"] = item["input"] is not None
            from hermes_runtime.run_failures import public_failure

            item.update(public_failure(item))
        return {
            "items": list(reversed(page)),
            "next_cursor": cursor("turns", context.scope_key, page[-1]["id"])
            if len(rows) > limit
            else None,
        }

    def delete_threads(self, owner, threads, task_paths=()):
        """Remove public chat journals atomically; keep task artifacts and memory separate."""
        from application.context import ExecutionContext
        from hermes_runtime.registry import ThreadBusyError, ThreadNotFoundError

        threads = list(dict.fromkeys(threads))
        task_paths = list(dict.fromkeys(task_paths))
        if not threads or len(threads) > 100:
            raise ValueError("invalid_history_limit")
        with closing(self._connect()) as db, db:
            for index, path in enumerate(task_paths):
                db.execute(f"ATTACH DATABASE ? AS tasks{index}", (str(path),))
            db.execute("BEGIN IMMEDIATE")
            scopes = []
            for thread in threads:
                context = ExecutionContext(owner, thread)
                if db.execute(
                    "SELECT 1 FROM conversation_deletions WHERE thread_id=? AND owner_id=?",
                    (thread, owner),
                ).fetchone():
                    continue
                if not db.execute(
                    "SELECT 1 FROM runtime_threads WHERE thread_id=? AND owner_id=?",
                    (thread, owner),
                ).fetchone():
                    raise ThreadNotFoundError("Thread not found")
                if db.execute(
                    "SELECT 1 FROM runtime_admissions WHERE scope_key=?", (context.scope_key,)
                ).fetchone():
                    raise ThreadBusyError("Thread has an active or unresolved request")
                for index in range(len(task_paths)):
                    tables = {
                        row[0] for row in db.execute(f"SELECT name FROM tasks{index}.sqlite_master")
                    }
                    if (
                        "model_tasks" in tables
                        and db.execute(
                            f"SELECT 1 FROM tasks{index}.model_tasks WHERE scope=? "
                            "AND state NOT IN ('completed','succeeded','failed','cancelled','expired','rejected') "
                            "AND NOT (state='pending' AND expires<=?) LIMIT 1",
                            (context.scope_key, time.time()),
                        ).fetchone()
                    ):
                        raise ThreadBusyError("Thread has an active task")
                    if (
                        "visualization_jobs" in tables
                        and db.execute(
                            f"SELECT 1 FROM tasks{index}.visualization_jobs WHERE owner=? AND thread=? "
                            "AND state NOT IN ('succeeded','failed','cancelled') LIMIT 1",
                            (owner, thread),
                        ).fetchone()
                    ):
                        raise ThreadBusyError("Thread has an active visualization")
                scopes.append(context)
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
            for context in scopes:
                db.execute(
                    "DELETE FROM conversation_event_outbox WHERE event_id IN "
                    "(SELECT event_id FROM conversation_events WHERE owner=? AND thread_id=?)",
                    (owner, context.thread_id),
                )
                db.execute(
                    "DELETE FROM conversation_events WHERE owner=? AND thread_id=?",
                    (owner, context.thread_id),
                )
                for table in (
                    "conversation_turns",
                    "conversation_request_targets",
                    "turn_context_snapshots",
                    "runtime_runs",
                    "runtime_admissions",
                    "runtime_admission_owners",
                ):
                    if table in tables:
                        db.execute(f"DELETE FROM {table} WHERE scope_key=?", (context.scope_key,))
                db.execute(
                    "DELETE FROM conversation_titles WHERE thread_id=?", (context.thread_id,)
                )
                db.execute("DELETE FROM runtime_threads WHERE thread_id=?", (context.thread_id,))
                # IDs only: retries remain safe without retaining message content.
                db.execute(
                    "INSERT INTO conversation_deletions VALUES(?,?)", (context.thread_id, owner)
                )
        return {"deleted": threads}

    def rename_thread(self, owner, thread, title, revision):
        self.require_thread(owner, thread)
        if (
            not isinstance(title, str)
            or not title.strip()
            or len(title) > 100
            or any(ord(c) < 32 for c in title)
            or type(revision) is not int
            or revision < 0
        ):
            raise ValueError("invalid_thread_title")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute(
                "SELECT 1 FROM runtime_threads WHERE thread_id=? AND owner_id=?", (thread, owner)
            ).fetchone():
                from hermes_runtime.registry import ThreadNotFoundError

                raise ThreadNotFoundError("Thread not found")
            old = db.execute(
                "SELECT revision FROM conversation_titles WHERE thread_id=?", (thread,)
            ).fetchone()
            if (old[0] if old else 0) != revision:
                raise ValueError("thread_title_conflict")
            db.execute(
                "INSERT INTO conversation_titles VALUES(?,?,?) ON CONFLICT(thread_id) DO UPDATE SET title=excluded.title,revision=excluded.revision",
                (thread, title.strip(), revision + 1),
            )
        return {"thread_id": thread, "title": title.strip(), "title_revision": revision + 1}
