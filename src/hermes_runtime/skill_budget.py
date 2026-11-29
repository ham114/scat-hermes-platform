"""Persistent per-run usage observation; legacy table/receipts stay readable."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from threading import RLock
from uuid import uuid4

import httpx

from hermes_runtime.skill_policy import Budget


class BudgetExhausted(RuntimeError):
    pass


class RunBudget:
    def __init__(self, path, scope, run_id, limits: Budget, policy_sha256, *, clock=time.time):
        self.path, self.scope, self.run_id = path, scope, run_id
        self.limits, self.clock = limits, clock
        self.lock = RLock()
        self.campaign = None  # Retired aggregate admission; historical tables remain readable.
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS skill_run_budgets (
                scope TEXT NOT NULL, run_id TEXT NOT NULL, started_at REAL NOT NULL,
                policy_sha256 TEXT NOT NULL, limits_json TEXT NOT NULL,
                llm_calls INTEGER NOT NULL DEFAULT 0, tool_calls INTEGER NOT NULL DEFAULT 0,
                charged_tokens INTEGER NOT NULL DEFAULT 0,
                provider_input_tokens INTEGER NOT NULL DEFAULT 0,
                provider_output_tokens INTEGER NOT NULL DEFAULT 0,
                provider_cached_tokens INTEGER NOT NULL DEFAULT 0,
                exhausted TEXT, finished_at REAL, PRIMARY KEY(scope,run_id))""")
            db.execute(
                "INSERT OR IGNORE INTO skill_run_budgets "
                "(scope,run_id,started_at,policy_sha256,limits_json) VALUES(?,?,?,?,?)",
                (scope, run_id, clock(), policy_sha256, json.dumps(limits.model_dump())),
            )
            db.execute("""CREATE TABLE IF NOT EXISTS skill_model_calls(
                id TEXT PRIMARY KEY,scope TEXT NOT NULL,run_id TEXT NOT NULL,
                request_sha TEXT NOT NULL,state TEXT NOT NULL,created REAL NOT NULL,
                usage TEXT,finished REAL)""")
            row = db.execute(
                "SELECT policy_sha256,limits_json FROM skill_run_budgets WHERE scope=? AND run_id=?",
                (scope, run_id),
            ).fetchone()
            if row[0] != policy_sha256 or Budget.model_validate_json(row[1]) != limits:
                raise ValueError("run_budget_snapshot_mismatch")

    def _row(self, db):
        db.row_factory = sqlite3.Row
        return dict(
            db.execute(
                "SELECT * FROM skill_run_budgets WHERE scope=? AND run_id=?",
                (self.scope, self.run_id),
            ).fetchone()
        )

    def _update(self, db, **fields):
        db.execute(
            "UPDATE skill_run_budgets SET "
            + ",".join(name + "=?" for name in fields)
            + " WHERE scope=? AND run_id=?",
            (*fields.values(), self.scope, self.run_id),
        )

    def _check(self, row):
        # Finished/historical terminal runs are immutable; cumulative usage is
        # observation only. New requests always receive a distinct run ID.
        if row["finished_at"] is not None or row["exhausted"]:
            return "run_closed"
        return None

    def admit_tool(self):
        with self.lock, closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self._row(db)
            if self._check(row):
                raise BudgetExhausted("run_closed")
            self._update(db, tool_calls=row["tool_calls"] + 1)

    def reserve_llm(self, kwargs):
        estimate = len(json.dumps(kwargs, ensure_ascii=False, default=str).encode("utf-8"))
        maximum = next(
            (
                kwargs[key]
                for key in ("max_tokens", "max_completion_tokens", "max_output_tokens")
                if kwargs.get(key) is not None
            ),
            0,
        )
        with self.lock, closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self._row(db)
            if self._check(row):
                raise BudgetExhausted("run_closed")
            self._update(
                db,
                llm_calls=row["llm_calls"] + 1,
                charged_tokens=row["charged_tokens"] + estimate + maximum,
            )
        return estimate, maximum, None

    def settle_llm(self, reservation, usage):
        if hasattr(usage, "model_dump"):
            usage = usage.model_dump()
        if not isinstance(usage, dict) or any(
            type(usage.get(k)) is not int or usage[k] < 0
            for k in ("prompt_tokens", "completion_tokens")
        ):
            return
        details = usage.get("prompt_tokens_details") or {}
        cached = max(
            0, int(usage.get("prompt_cache_hit_tokens") or details.get("cached_tokens") or 0)
        )
        with self.lock, closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self._row(db)
            self._update(
                db,
                provider_input_tokens=row["provider_input_tokens"] + usage["prompt_tokens"],
                provider_output_tokens=row["provider_output_tokens"] + usage["completion_tokens"],
                provider_cached_tokens=row["provider_cached_tokens"] + cached,
            )

    def _start_call(self, kwargs):
        fingerprint = hashlib.sha256(
            json.dumps(kwargs, sort_keys=True, ensure_ascii=False, default=str).encode()
        ).hexdigest()
        identity = uuid4().hex
        with self.lock, closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM skill_model_calls WHERE scope=? AND run_id=? AND request_sha=? AND state IN ('sending','unknown')",
                (self.scope, self.run_id, fingerprint),
            ).fetchone():
                raise BudgetExhausted("provider_outcome_unknown")
            db.execute(
                "INSERT INTO skill_model_calls VALUES(?,?,?,?,?,?,NULL,NULL)",
                (identity, self.scope, self.run_id, fingerprint, "sending", self.clock()),
            )
        return identity

    def _finish_call(self, identity, state, usage=None):
        if hasattr(usage, "model_dump"):
            usage = usage.model_dump()
        with self.lock, closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "UPDATE skill_model_calls SET state=?,usage=?,finished=? WHERE id=? AND state='sending'",
                (state, json.dumps(usage) if usage is not None else None, self.clock(), identity),
            )

    def wrap_create(self, create):
        def invoke(**kwargs):
            identity = self._start_call(kwargs)
            try:
                reservation = self.reserve_llm(kwargs)
                if kwargs.get("stream"):
                    kwargs = kwargs | {
                        "stream_options": {
                            **(kwargs.get("stream_options") or {}),
                            "include_usage": True,
                        }
                    }
                result = create(**kwargs)
            except Exception as error:
                cause = error
                while cause.__cause__ is not None:
                    cause = cause.__cause__
                state = (
                    "aborted"
                    if isinstance(error, BudgetExhausted)
                    else "connect_failed"
                    if isinstance(cause, (httpx.ConnectError, httpx.ConnectTimeout))
                    else "failed"
                    if getattr(error, "status_code", None) is not None
                    else "unknown"
                )
                self._finish_call(identity, state)
                raise
            if kwargs.get("stream"):
                return _BudgetStream(result, self, reservation, identity)
            usage = getattr(result, "usage", None)
            self.settle_llm(reservation, usage)
            self._finish_call(identity, "succeeded", usage)
            return result

        return invoke

    def snapshot(self):
        with closing(sqlite3.connect(self.path)) as db:
            row = self._row(db)
        return {
            key: row[key]
            for key in [
                "policy_sha256",
                "limits_json",
                "llm_calls",
                "tool_calls",
                "charged_tokens",
                "provider_input_tokens",
                "provider_output_tokens",
                "provider_cached_tokens",
                "exhausted",
                "finished_at",
                "started_at",
            ]
        }

    def finish(self):
        with self.lock, closing(sqlite3.connect(self.path)) as db, db:
            self._update(db, finished_at=self.clock())

    def exhaust(self, reason):
        with self.lock, closing(sqlite3.connect(self.path)) as db, db:
            self._update(db, exhausted=reason)


class _BudgetStream:
    def __init__(self, stream, budget, reservation, identity):
        self.stream, self.budget, self.reservation = stream, budget, reservation
        self.usage, self.settled = None, False
        self.identity, self.completed = identity, False

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def __iter__(self):
        try:
            for chunk in self.stream:
                self.usage = getattr(chunk, "usage", None) or self.usage
                yield chunk
            self.completed = True
        finally:
            self.close()

    def close(self):
        if not self.settled:
            self.settled = True
            self.budget.settle_llm(self.reservation, self.usage)
            self.budget._finish_call(
                self.identity, "succeeded" if self.completed else "unknown", self.usage
            )
            if hasattr(self.stream, "close"):
                self.stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
