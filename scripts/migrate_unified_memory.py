"""Report or explicitly apply a source-verified legacy memory migration on the server."""

import argparse
import asyncio
import json
import os
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main():
    from hermes_runtime.autonomy_config import load_autonomy, private_text
    from hermes_runtime.memory_migration import apply, readonly, report, summary
    from hermes_runtime.registry import RunRegistry
    from hermes_runtime.skills import checked_path
    from hermes_runtime.unified_memory import UnifiedMemoryRuntime

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--policy", default="var/deploy/autonomy/config.json")
    parser.add_argument("--bindings", default="var/deploy/h7b/shared/state/bindings.sqlite")
    parser.add_argument("--tasks", default="var/deploy/h7b/shared/state/tasks.sqlite")
    parser.add_argument("--report-to", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--writers-stopped", action="store_true")
    parser.add_argument("--approved-sha")
    args = parser.parse_args()
    root = args.root.resolve()
    policy = load_autonomy(root, args.policy)
    if policy is None:
        raise ValueError("migration_memory_not_configured")
    bindings, tasks, memory_path = [
        checked_path(root, p) for p in (args.bindings, args.tasks, policy.memory.state)
    ]
    plan = report(bindings, tasks, memory_path, private_text(root, policy.memory.identity_key))
    target = checked_path(root, args.report_to)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    target.chmod(0o600)
    if args.apply:
        if not args.writers_stopped or args.approved_sha != plan["sha256"] or plan["unresolved"]:
            raise ValueError("migration_requires_stopped_writers_and_approved_plan")
        with closing(readonly(bindings)) as db:
            if db.execute("SELECT count(*) FROM runtime_admissions").fetchone()[0]:
                raise ValueError("migration_active_conversation")
        with closing(readonly(tasks)) as db:
            for table in ("skill_jobs", "visualization_jobs", "model_tasks"):
                if db.execute(
                    "SELECT count(*) FROM "
                    + table
                    + " WHERE state IN ('queued','running','cancel_requested')"
                ).fetchone()[0]:
                    raise ValueError("migration_active_tasks")
            if db.execute(
                "SELECT count(*) FROM visualization_provider_calls WHERE state IN ('reserved','sending')"
            ).fetchone()[0]:
                raise ValueError("migration_active_provider_call")
        registry = RunRegistry(bindings, workspace_root=root)
        memory = UnifiedMemoryRuntime(root, policy.memory, registry=registry)

        async def execute():
            try:
                return await apply(plan, registry, memory)
            finally:
                await memory.aclose()

        result = asyncio.run(execute())
    else:
        result = summary(plan)
    print(json.dumps({**result, "applied": args.apply}))


if __name__ == "__main__":
    os.umask(0o077)
    main()
