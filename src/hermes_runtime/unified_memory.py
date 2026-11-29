"""Event delivery and operation receipts for Honcho, without semantic preference keys.

Protocol 2 reuses memory_outbox. Protocol 1 records remain readable but are never
silently replayed by this writer. A missing acknowledgement is always unknown.
"""

import asyncio
import hashlib
import hmac
import json
import sqlite3
import time
from contextlib import closing

import httpx

from hermes_runtime.autonomy_config import private_text
from hermes_runtime.conversation_events import canonical
from hermes_runtime.honcho_v3 import HonchoV3Client
from hermes_runtime.skills import checked_path


class UnifiedMemoryRuntime:
    unified = True

    def __init__(self, root, policy, *, registry=None, client=None):
        self.root, self.policy, self.registry = root.resolve(), policy, registry
        self.identity = private_text(self.root, policy.identity_key)
        self.path = checked_path(self.root, policy.state)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.client = client or HonchoV3Client(
            policy.base_url, private_text(self.root, policy.signing_key)
        )
        self._task = None
        self.tasks = None
        with closing(self.connect()) as db, db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS memory_users(owner TEXT PRIMARY KEY,epoch INTEGER NOT NULL,
                enabled INTEGER NOT NULL,updated REAL NOT NULL,chart_revision INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS memory_outbox(id TEXT PRIMARY KEY,owner TEXT NOT NULL,epoch INTEGER NOT NULL,
                workspace TEXT NOT NULL,session TEXT NOT NULL,content TEXT NOT NULL,kind TEXT NOT NULL,state TEXT NOT NULL,created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS memory_event_cursor(id INTEGER PRIMARY KEY CHECK(id=1),cursor INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS memory_operations(id TEXT PRIMARY KEY,owner TEXT NOT NULL,epoch INTEGER NOT NULL,
                source_event_id TEXT NOT NULL,action TEXT NOT NULL,content TEXT NOT NULL,targets TEXT NOT NULL,
                state TEXT NOT NULL,receipt TEXT,created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS memory_revoked_sources(owner TEXT NOT NULL,event_id TEXT NOT NULL,PRIMARY KEY(owner,event_id));
            """)
            for table, name, decl in [
                ("memory_users", "chart_revision", "INTEGER NOT NULL DEFAULT 0"),
                ("memory_outbox", "protocol", "INTEGER NOT NULL DEFAULT 1"),
                ("memory_outbox", "remote_id", "TEXT"),
                ("memory_outbox", "payload", "TEXT"),
                ("memory_outbox", "lease_until", "REAL"),
                ("memory_operations", "plan", "TEXT"),
                ("memory_operations", "lease_until", "REAL"),
            ]:
                if name not in {row[1] for row in db.execute("PRAGMA table_info(" + table + ")")}:
                    db.execute("ALTER TABLE " + table + " ADD COLUMN " + name + " " + decl)
        self.path.chmod(0o600)
        if registry is not None:
            # Only initial activation chooses a floor. Reopening an existing
            # consumer never discards pending events or resets sending rows.
            with closing(registry._connect()) as source:
                floor = source.execute(
                    "SELECT coalesce(max(sequence),0) FROM conversation_events"
                ).fetchone()[0]
            with closing(self.connect()) as db, db:
                db.execute("INSERT OR IGNORE INTO memory_event_cursor VALUES(1,?)", (floor,))

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def owner(self, owner):
        return hmac.new(self.identity.encode(), owner.encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def workspace(owner, epoch):
        return "scat-" + owner + "-" + str(epoch)

    def user(self, db, owner):
        db.execute(
            "INSERT OR IGNORE INTO memory_users(owner,epoch,enabled,updated) VALUES(?,1,1,?)",
            (owner, time.time()),
        )
        return dict(db.execute("SELECT * FROM memory_users WHERE owner=?", (owner,)).fetchone())

    def status(self, owner):
        owner = self.owner(owner)
        with closing(self.connect()) as db, db:
            user = self.user(db, owner)
            counts = dict(
                db.execute(
                    "SELECT state,count(*) FROM memory_outbox WHERE owner=? AND protocol=2 GROUP BY state",
                    (owner,),
                )
            )
            deletes = [
                row[0]
                for row in db.execute(
                    "SELECT state FROM memory_outbox WHERE owner=? AND protocol=2 AND kind='delete'",
                    (owner,),
                )
            ]

        return {
            "enabled": bool(user["enabled"]),
            "epoch": user["epoch"],
            "revision": user["chart_revision"],
            "chart_revision": user["chart_revision"],
            "queue": counts,
            "recording": "conversation_events",
            "automatic_publication": False,
            "deletion": (
                "completed" if all(value == "acknowledged" for value in deletes) else "pending"
            )
            if deletes
            else "none",
        }

    def fence(self, owner):
        state = self.status(owner)
        return {k: state[k] for k in ("epoch", "revision", "enabled")}

    def require_fence(self, owner, fence):
        if self.fence(owner) != fence:
            raise ValueError("memory_context_revoked")

    def settings(self, owner, enabled):
        if type(enabled) is not bool:
            raise ValueError("memory_enabled_requires_boolean")
        key = self.owner(owner)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            user = self.user(db, key)
            if bool(user["enabled"]) != enabled:
                db.execute(
                    "UPDATE memory_users SET enabled=?,chart_revision=chart_revision+1,updated=? WHERE owner=?",
                    (int(enabled), time.time(), key),
                )
                db.execute(
                    "UPDATE memory_outbox SET state='cancelled' WHERE owner=? AND protocol=2 AND kind!='delete' AND state IN ('pending','sending','unknown')",
                    (key,),
                )
                db.execute(
                    "UPDATE memory_operations SET state='revoked' WHERE owner=? AND state IN ('pending','sending','unknown')",
                    (key,),
                )
        return self.status(owner)

    def relay_events(self):
        if self.registry is None:
            return
        with closing(self.connect()) as db:
            cursor = db.execute("SELECT cursor FROM memory_event_cursor WHERE id=1").fetchone()[0]
        with closing(self.registry._connect()) as source:
            source.row_factory = sqlite3.Row
            rows = source.execute(
                "SELECT * FROM conversation_events WHERE sequence>? ORDER BY sequence", (cursor,)
            ).fetchall()
        for row in rows:
            event = dict(row)
            if hashlib.sha256(event["content"].encode()).hexdigest() != event["content_sha"]:
                raise ValueError("conversation_event_integrity_failed")
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                key = self.owner(event["owner"])
                user = self.user(db, key)
                # Operation results are already durable receipts; they are not
                # additional user training messages or duplicate conclusions.
                from hermes_runtime.honcho_memory import _SECRET

                state = (
                    "pending"
                    if user["enabled"]
                    and event["kind"] != "memory.operation"
                    and event.get("memory_enabled") != 0
                    and (
                        event.get("memory_revision") is None
                        or event["memory_revision"] == user["chart_revision"]
                    )
                    and not _SECRET.search(event["content"])
                    and (event["memory_epoch"] is None or event["memory_epoch"] == user["epoch"])
                    else "cancelled"
                )
                db.execute(
                    "INSERT OR IGNORE INTO memory_outbox(id,owner,epoch,workspace,session,content,kind,state,created,protocol,payload) VALUES(?,?,?,?,?,?,?,?,?,2,?)",
                    (
                        event["event_id"],
                        key,
                        user["epoch"],
                        self.workspace(key, user["epoch"]),
                        event["thread_id"],
                        event["content"],
                        "event",
                        state,
                        time.time(),
                        canonical(event),
                    ),
                )
                db.execute(
                    "UPDATE memory_event_cursor SET cursor=max(cursor,?) WHERE id=1",
                    (event["sequence"],),
                )
            # The durable memory row commits first. A crash before this local
            # mirror is harmless: the event ID makes the next relay a no-op.
            with closing(self.registry._connect()) as source, source:
                source.execute(
                    "UPDATE conversation_events SET memory_epoch=? WHERE event_id=? AND memory_epoch IS NULL",
                    (user["epoch"], event["event_id"]),
                )
                source.execute(
                    "UPDATE conversation_event_outbox SET state=? WHERE event_id=? AND state='pending'",
                    ("queued" if state == "pending" else "cancelled", event["event_id"]),
                )

    async def drain(self):
        self.relay_tasks()
        self.relay_events()
        with closing(self.connect()) as db:
            ids = [
                row[0]
                for row in db.execute(
                    "SELECT id FROM memory_outbox WHERE protocol=2 AND (state IN ('pending','unknown') OR (state='sending' AND lease_until<?)) ORDER BY created,id",
                    (time.time(),),
                )
            ]
        for identity in ids:
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = dict(
                    db.execute("SELECT * FROM memory_outbox WHERE id=?", (identity,)).fetchone()
                )
                user = self.user(db, row["owner"])
                if row["kind"] != "delete" and (
                    not user["enabled"] or row["epoch"] != user["epoch"]
                ):
                    db.execute("UPDATE memory_outbox SET state='cancelled' WHERE id=?", (identity,))
                    continue
                if row["state"] not in {"pending", "unknown"} and not (
                    row["state"] == "sending" and (row["lease_until"] or 0) < time.time()
                ):
                    continue
                if row["state"] == "sending":
                    row["state"] = "unknown"
                    db.execute("UPDATE memory_outbox SET state='unknown' WHERE id=?", (identity,))
                if row["state"] == "pending":
                    db.execute(
                        "UPDATE memory_outbox SET state='sending',lease_until=? WHERE id=? AND state='pending'",
                        (time.time() + 300, identity),
                    )
            state, remote = "unknown", None
            try:
                if row["kind"] == "delete":
                    state = (
                        "acknowledged" if await self.client.delete(row["workspace"]) else "pending"
                    )
                elif row["kind"] == "event":
                    event = json.loads(row["payload"])
                    result = (
                        await self.client.find_event(row["workspace"], row["session"], event)
                        if row["state"] == "unknown"
                        else await self.client.ingest(row["workspace"], row["session"], event)
                    )
                    if result:
                        state, remote = "acknowledged", result["id"]
            except (httpx.HTTPError, ValueError, TypeError):
                pass
            with closing(self.connect()) as db, db:
                current = self.user(db, row["owner"])
                if row["kind"] != "delete" and (
                    current["epoch"] != row["epoch"] or not current["enabled"]
                ):
                    state = "cancelled"
                    # A late remote write can only land in its old epoch.
                    if current["epoch"] != row["epoch"]:
                        self._delete(db, row["owner"], row["epoch"])
                db.execute(
                    "UPDATE memory_outbox SET state=?,remote_id=? WHERE id=? AND state IN ('sending','unknown')",
                    (state, remote, identity),
                )
            if self.registry and row["kind"] == "event":
                with closing(self.registry._connect()) as source, source:
                    source.execute(
                        "UPDATE conversation_event_outbox SET state=?,remote_id=? WHERE event_id=?",
                        (state, remote, identity),
                    )

    def _delete(self, db, owner, epoch):
        workspace = self.workspace(owner, epoch)
        db.execute(
            "INSERT INTO memory_outbox(id,owner,epoch,workspace,session,content,kind,state,created,protocol) VALUES(?,?,?,?,?,'','delete','pending',?,2) ON CONFLICT(id) DO UPDATE SET state='pending'",
            ("delete:" + workspace, owner, epoch, workspace, "", time.time()),
        )

    def relay_tasks(self):
        if self.tasks is None or self.registry is None:
            return
        from application.context import ExecutionContext

        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS memory_task_cursor(id INTEGER PRIMARY KEY,cursor INTEGER NOT NULL)"
            )
            found = db.execute("SELECT cursor FROM memory_task_cursor WHERE id=1").fetchone()
            if found is None:
                with self.tasks.transaction() as tasks:
                    floor = tasks.execute(
                        "SELECT coalesce(max(id),0) FROM visualization_events"
                    ).fetchone()[0]
                db.execute("INSERT INTO memory_task_cursor VALUES(1,?)", (floor,))
                return
            cursor = found[0]
        with self.tasks.transaction() as tasks:
            rows = tasks.execute(
                "SELECT e.*,j.owner,j.thread,j.request_id,j.request,p.artifact_id FROM visualization_events e JOIN visualization_jobs j USING(task_id) LEFT JOIN visualization_publications p USING(task_id) WHERE e.id>? ORDER BY e.id",
                (cursor,),
            ).fetchall()
        for row in rows:
            common = json.loads(row["request"]).get("shared_context")
            if common:
                context = ExecutionContext(row["owner"], row["thread"])
                fence = common["memory"]["fence"]
                self.registry.append_task_event(
                    context,
                    row["task_id"],
                    "task-event:" + str(row["id"]),
                    "artifact.published" if row["kind"] == "published" else "task.state",
                    canonical({k: row[k] for k in ("id", "task_id", "generation", "kind", "at")}),
                    request_id=row["request_id"],
                    artifact_id=row["artifact_id"] if row["kind"] == "published" else None,
                    memory_epoch=fence["epoch"],
                    memory_revision=fence["revision"],
                    memory_enabled=fence["enabled"],
                )
            with closing(self.connect()) as db, db:
                db.execute(
                    "UPDATE memory_task_cursor SET cursor=max(cursor,?) WHERE id=1", (row["id"],)
                )

    async def recall(self, context):
        fence = self.fence(context.user_id)
        if not fence["enabled"]:
            return {
                "enabled": False,
                "available": True,
                "fence": fence,
                "honcho": {},
                "operations": [],
            }
        key = self.owner(context.user_id)
        available = True
        try:
            value = await self.client.turn_context(
                self.workspace(key, fence["epoch"]), context.thread_id
            )
        except (httpx.HTTPError, ValueError, TypeError):
            value = {}
            available = False
        self.require_fence(context.user_id, fence)
        with closing(self.connect()) as db:
            operations = [
                dict(row)
                for row in db.execute(
                    "SELECT id,source_event_id,action,content,state,receipt,plan FROM memory_operations WHERE owner=? AND epoch=? AND action!='ask' AND state IN ('pending','sending','unknown','acknowledged') ORDER BY created,id",
                    (key, fence["epoch"]),
                )
            ]
        # These are operation receipts/consistency evidence, never fixed-key
        # semantic preferences. Keep the quote until recall proves the exact ID.
        recalled_ids = {row["id"] for row in value.get("conclusions", [])}
        operations = [
            (
                {k: row[k] for k in ("id", "source_event_id", "action", "state")}
                | {
                    "conclusion_id": json.loads(row["receipt"] or "{}").get("id"),
                    "recall_verified": True,
                }
            )
            if row["state"] == "acknowledged"
            and json.loads(row["receipt"] or "{}").get("id") in recalled_ids
            else row
            for row in operations
        ]
        return {
            "enabled": True,
            "available": available,
            "fence": fence,
            "honcho": value,
            "operations": operations,
        }

    async def context(self, owner):
        from application.context import ExecutionContext

        value = await self.recall(ExecutionContext(owner, "memory-controls"))
        return {
            "enabled": value["enabled"],
            "available": value["available"],
            "context": canonical(value.get("honcho", {}).get("peer", {})),
        }

    async def ask(self, context, query, operation_id, source_event_id):
        self._source(context, source_event_id)
        key = self.owner(context.user_id)
        fence = self.fence(context.user_id)
        if not fence["enabled"]:
            raise ValueError("memory_disabled")
        identity = hashlib.sha256(canonical([key, "ask", str(operation_id)]).encode()).hexdigest()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT * FROM memory_operations WHERE id=?", (identity,)).fetchone()
            if old:
                if old["content"] != query:
                    raise ValueError("memory_query_conflict")
                return dict(old)
            db.execute(
                "INSERT INTO memory_operations(id,owner,epoch,source_event_id,action,content,targets,state,receipt,created,plan) VALUES(?,?,?,?,?,?,?,'sending',NULL,?,'[]')",
                (identity, key, fence["epoch"], source_event_id, "ask", query, "[]", time.time()),
            )
        receipt = {}
        state = "unknown"
        try:
            result = await self.client.ask(self.workspace(key, fence["epoch"]), query)
            # Return deterministic evidence references and the answer, never
            # native reasoning traces or model self-reported citations.
            receipt = {
                "content": result.get("content"),
                "evidence": {
                    k: v
                    for k, v in (result.get("evidence") or {}).items()
                    if k in {"conclusions", "messages"}
                },
            }
            self.require_fence(context.user_id, fence)
            state = "acknowledged"
        except (httpx.HTTPError, ValueError, TypeError):
            pass
        with closing(self.connect()) as db, db:
            db.execute(
                "UPDATE memory_operations SET state=?,receipt=?,lease_until=NULL WHERE id=?",
                (state, canonical(receipt), identity),
            )
            row = dict(
                db.execute("SELECT * FROM memory_operations WHERE id=?", (identity,)).fetchone()
            )
        self._operation_event(context, row)
        return row

    def corrections(self, owner):
        key = self.owner(owner)
        with closing(self.connect()) as db, db:
            user = self.user(db, key)
            rows = [
                dict(r)
                for r in db.execute(
                    "SELECT id AS request_id,content,state,created FROM memory_operations WHERE owner=? AND epoch=? ORDER BY created DESC",
                    (key, user["epoch"]),
                )
            ]
        if self.registry:
            with closing(self.registry._connect()) as source:
                for row in rows:
                    with closing(self.connect()) as records:
                        original = records.execute(
                            "SELECT source_event_id FROM memory_operations WHERE id=?",
                            (row["request_id"],),
                        ).fetchone()
                    event = (
                        source.execute(
                            "SELECT request_id FROM conversation_events WHERE event_id=? AND owner=?",
                            (original[0], owner),
                        ).fetchone()
                        if original
                        else None
                    )
                    if event:
                        row["request_id"] = event[0]
        return {"items": rows}

    def _source(self, context, source_event_id):
        self.registry.require_thread(context.user_id, context.thread_id)
        with closing(self.registry._connect()) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM conversation_events WHERE event_id=? AND owner=? AND thread_id=? AND actor='user' AND kind IN ('user.message','user.feedback')",
                (source_event_id, context.user_id, context.thread_id),
            ).fetchone()
        if row is None:
            raise ValueError("memory_user_source_required")
        return dict(row)

    async def operate(self, context, operation_id, source_event_id, action, targets=()):
        if action not in {"remember", "correct", "forget_one"}:
            raise ValueError("invalid_memory_operation")
        source = self._source(context, source_event_id)
        from hermes_runtime.honcho_memory import _SECRET

        if _SECRET.search(source["content"]):
            raise ValueError("memory_sensitive_content")
        key = self.owner(context.user_id)
        fence = self.fence(context.user_id)
        if not fence["enabled"]:
            raise ValueError("memory_disabled")
        identity = hashlib.sha256(canonical([key, str(operation_id)]).encode()).hexdigest()
        with closing(self.connect()) as db, db:
            old = db.execute("SELECT * FROM memory_operations WHERE id=?", (identity,)).fetchone()
            if old:
                if (old["source_event_id"], old["action"], old["targets"]) != (
                    source_event_id,
                    action,
                    canonical(list(targets)),
                ):
                    raise ValueError("memory_operation_conflict")
                return dict(old)
        # Removing a conclusion alone cannot retract its immutable source
        # message in this deployed API. Rotate the deletion epoch and seed only
        # surviving Honcho conclusions; old in-flight derivations stay isolated.
        survivors = []
        if action in {"correct", "forget_one"}:
            conclusions = await self.client.conclusions(self.workspace(key, fence["epoch"]))
            existing = {row["id"] for row in conclusions}
            if not targets or not set(targets) <= existing:
                raise ValueError("memory_conclusion_not_found")
            removed = set(targets)
            while True:
                derived = {
                    row["id"] for row in conclusions if set(row.get("source_ids", [])) & removed
                }
                if derived <= removed:
                    break
                removed |= derived
            survivors = [row for row in conclusions if row["id"] not in removed]
        plan = [
            {"old": row["id"], "content": row["content"], "state": "pending"} for row in survivors
        ]
        if action != "forget_one":
            plan.append(
                {
                    "content": source["content"],
                    "source_event_id": source_event_id,
                    "state": "pending",
                }
            )
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            user = self.user(db, key)
            if (user["epoch"], user["chart_revision"], bool(user["enabled"])) != (
                fence["epoch"],
                fence["revision"],
                True,
            ):
                raise ValueError("memory_context_revoked")
            if action != "remember":
                for row in db.execute(
                    "SELECT source_event_id,receipt FROM memory_operations WHERE owner=? AND epoch=?",
                    (key, user["epoch"]),
                ):
                    receipt = json.loads(row["receipt"] or "{}")
                    if receipt.get("id") in removed:
                        db.execute(
                            "INSERT OR IGNORE INTO memory_revoked_sources VALUES(?,?)",
                            (key, row["source_event_id"]),
                        )
                db.execute(
                    "UPDATE memory_users SET epoch=epoch+1,chart_revision=chart_revision+1 WHERE owner=?",
                    (key,),
                )
                db.execute(
                    "UPDATE memory_outbox SET state='cancelled' WHERE owner=? AND protocol=2 AND kind!='delete'",
                    (key,),
                )
                self._delete(db, key, user["epoch"])
                user = self.user(db, key)
            db.execute(
                "INSERT INTO memory_operations(id,owner,epoch,source_event_id,action,content,targets,state,receipt,created,plan) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    identity,
                    key,
                    user["epoch"],
                    source_event_id,
                    action,
                    source["content"],
                    canonical(list(targets)),
                    "sending",
                    None,
                    time.time(),
                    canonical(plan),
                ),
            )
            db.execute(
                "UPDATE memory_operations SET lease_until=? WHERE id=?",
                (time.time() + 300, identity),
            )
        receipt = {"withdrawn": list(removed)} if action == "forget_one" else {}
        state, receipt = await self._complete_plan(
            context, identity, key, user["epoch"], plan, receipt
        )
        with closing(self.connect()) as db, db:
            current = self.user(db, key)
            if (
                current["epoch"] != user["epoch"]
                or current["chart_revision"] != user["chart_revision"]
                or not current["enabled"]
            ):
                state = "revoked"
                if current["epoch"] != user["epoch"]:
                    self._delete(db, key, user["epoch"])
            db.execute(
                "UPDATE memory_operations SET state=?,receipt=?,lease_until=NULL WHERE id=?",
                (state, canonical(receipt), identity),
            )
            row = dict(
                db.execute("SELECT * FROM memory_operations WHERE id=?", (identity,)).fetchone()
            )
        self._operation_event(context, row)
        return row

    def _operation_event(self, context, row):
        if self.registry:
            with closing(self.registry._connect()) as db, db:
                self.registry._append_event(
                    db,
                    context,
                    row["id"],
                    "memory.operation",
                    "main",
                    canonical(
                        {k: row[k] for k in ("id", "source_event_id", "action", "state", "receipt")}
                    ),
                    "memory-operation:" + row["id"] + ":" + row["state"],
                )

    async def _complete_plan(self, context, identity, key, epoch, plan, receipt):
        try:
            for item in plan:
                with closing(self.connect()) as db, db:
                    current = self.user(db, key)
                    operation_state = db.execute(
                        "SELECT state FROM memory_operations WHERE id=?", (identity,)
                    ).fetchone()[0]
                    if (
                        current["epoch"] != epoch
                        or not current["enabled"]
                        or operation_state == "revoked"
                    ):
                        return "revoked", receipt
                    db.execute(
                        "UPDATE memory_operations SET lease_until=? WHERE id=?",
                        (time.time() + 300, identity),
                    )
                if item.get("state") == "acknowledged":
                    continue
                if item.get("state") == "sending":
                    rows = await self.client.conclusions(self.workspace(key, epoch))
                    matches = [
                        row
                        for row in rows
                        if row["content"] == item["content"]
                        and row["observer_id"] == "user"
                        and row["observed_id"] == "user"
                    ]
                    if len(matches) != 1:
                        return "unknown", receipt
                    saved = matches[0]
                else:
                    item["state"] = "sending"
                    with closing(self.connect()) as db, db:
                        db.execute(
                            "UPDATE memory_operations SET plan=? WHERE id=?",
                            (canonical(plan), identity),
                        )
                    saved = await self.client.remember(
                        self.workspace(key, epoch), context.thread_id, item["content"]
                    )
                with closing(self.connect()) as db, db:
                    current = self.user(db, key)
                    if current["epoch"] != epoch or not current["enabled"]:
                        if current["epoch"] != epoch:
                            self._delete(db, key, epoch)
                        return "revoked", receipt
                item["state"] = "acknowledged"
                item["receipt"] = saved
                if item.get("old"):
                    receipt.setdefault("survivors", []).append(
                        {"old": item["old"], "new": saved["id"]}
                    )
                else:
                    receipt.update(saved)
                with closing(self.connect()) as db, db:
                    db.execute(
                        "UPDATE memory_operations SET plan=?,receipt=? WHERE id=?",
                        (canonical(plan), canonical(receipt), identity),
                    )
            return "acknowledged", receipt
        except (httpx.HTTPError, ValueError, TypeError):
            return "unknown", receipt

    async def reconcile_operation(self, context, operation_id):
        key = self.owner(context.user_id)
        fence = self.fence(context.user_id)
        if not fence["enabled"]:
            raise ValueError("memory_disabled")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM memory_operations WHERE id=? AND owner=? AND epoch=?",
                (operation_id, key, fence["epoch"]),
            ).fetchone()
            if (
                row is not None
                and row["state"] in {"unknown", "sending"}
                and row["action"] != "ask"
            ):
                if row["state"] == "sending" and (row["lease_until"] or 0) > time.time():
                    return dict(row)
                db.execute(
                    "UPDATE memory_operations SET state='sending',lease_until=? WHERE id=?",
                    (time.time() + 300, operation_id),
                )
        if row is None:
            raise ValueError("memory_operation_not_found")
        row = dict(row)
        if row["state"] not in {"sending", "unknown"}:
            return row
        if row["action"] == "ask":
            return row  # No remote request-ID receipt exists to prove a lost chat response.
        if row["plan"] is None:
            return row
        state, receipt = await self._complete_plan(
            context,
            row["id"],
            key,
            fence["epoch"],
            json.loads(row["plan"]),
            json.loads(row["receipt"] or "{}"),
        )
        self.require_fence(context.user_id, fence)
        with closing(self.connect()) as db, db:
            db.execute(
                "UPDATE memory_operations SET state=?,receipt=?,lease_until=NULL WHERE id=? AND state IN ('sending','unknown')",
                (state, canonical(receipt), operation_id),
            )
            row = dict(
                db.execute("SELECT * FROM memory_operations WHERE id=?", (operation_id,)).fetchone()
            )
        self._operation_event(context, row)
        return row

    async def correct_async(self, owner, content, request_id, *, epoch=None, revision=None):
        from application.context import ExecutionContext

        result = self.correct(owner, content, request_id, epoch=epoch, revision=revision)
        context = ExecutionContext(owner, result.pop("thread_id"))
        row = await self.operate(context, request_id, result["source_event_id"], "remember")
        return result | {
            "state": row["state"],
            "operation_id": row["id"],
            "receipt": row["receipt"],
        }

    def correct(self, owner, content, request_id, *, epoch=None, revision=None):
        # Existing generic UI correction is user-authored; it joins the same
        # event stream and is processed as an explicit operation asynchronously.
        if not isinstance(content, str) or not content.strip():
            raise ValueError("invalid_memory_correction")
        state = self.status(owner)
        if not state["enabled"]:
            raise ValueError("memory_disabled")
        if epoch is not None and (epoch, revision) != (state["epoch"], state["revision"]):
            raise ValueError("memory_context_revoked")
        with closing(self.registry._connect()) as db, db:
            from application.context import ExecutionContext

            thread = "memory-controls"
            db.execute(
                "INSERT OR IGNORE INTO runtime_threads VALUES(?,?,?)",
                (thread + "-" + self.owner(owner), owner, time.time()),
            )
            ctx = ExecutionContext(owner, thread + "-" + self.owner(owner))
            event = self.registry._append_event(
                db,
                ctx,
                str(request_id),
                "user.message",
                "user",
                content,
                "memory-control:" + str(request_id),
            )
        return {
            "accepted": True,
            "state": "pending",
            "source_event_id": event,
            "request_id": str(request_id),
            "thread_id": ctx.thread_id,
        }

    def forget(self, owner):
        self.relay_events()
        key = self.owner(owner)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            user = self.user(db, key)
            db.execute(
                "UPDATE memory_users SET epoch=epoch+1,chart_revision=chart_revision+1,enabled=0 WHERE owner=?",
                (key,),
            )
            db.execute(
                "UPDATE memory_outbox SET state='cancelled' WHERE owner=? AND protocol=2 AND kind!='delete'",
                (key,),
            )
            db.execute("UPDATE memory_operations SET state='revoked' WHERE owner=?", (key,))
            self._delete(db, key, user["epoch"])
        return {"enabled": False, "deletion": "pending", "chat_history_deleted": False}

    async def loop(self):
        while True:
            try:
                await self.drain()
            except (sqlite3.Error, OSError, httpx.HTTPError, ValueError):
                pass
            await asyncio.sleep(1)

    def start(self):
        self._task = asyncio.create_task(self.loop())

    def admitted(self, *args):
        pass  # Acceptance already committed the real event; no second writer.

    async def aclose(self):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self.client.http.aclose()


def configured(root, registry=None):
    from hermes_runtime.autonomy_config import load_autonomy

    policy = load_autonomy(root)
    return (
        UnifiedMemoryRuntime(root, policy.memory, registry=registry)
        if policy and policy.memory.enabled
        else None
    )
