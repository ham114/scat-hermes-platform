"""Private run-bound Honcho operations. No caller-supplied owner or workspace."""

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


async def invoke(payload):
    from core import settings
    from hermes_runtime.registry import RunRegistry
    from hermes_runtime.skills import checked_path
    from hermes_runtime.turn_context import TurnContextRuntime, digest
    from hermes_runtime.unified_memory import configured

    registry = RunRegistry(checked_path(ROOT, settings.HERMES_STATE_FILE), workspace_root=ROOT)
    context = registry.require_control_scope(payload["scope"], payload["source_run_id"])
    request = registry.request_for_run(context, payload["source_run_id"])
    memory = configured(ROOT, registry)
    if memory is None:
        raise ValueError("memory_not_configured")
    try:
        runtime = TurnContextRuntime(registry, memory)
        snapshot = runtime.load(context, request)
        args = payload["arguments"]
        operation = args["operation"]
        if set(args) - {
            "operation",
            "source_event_id",
            "targets",
            "query",
            "before",
            "operation_id",
        }:
            raise ValueError("invalid_memory_arguments")
        if operation == "read_events":
            return {"status": "ok", "data": runtime.read_events(context, args.get("before"))}
        if operation == "ask":
            data = await memory.ask(
                context,
                args["query"],
                digest([snapshot["user_event_id"], args["query"]]),
                snapshot["user_event_id"],
            )
        elif operation == "reconcile":
            data = await memory.reconcile_operation(context, args["operation_id"])
        else:
            if args.get("source_event_id") != snapshot["user_event_id"]:
                raise ValueError("current_user_source_required")
            identity = digest([snapshot["user_event_id"], operation, args.get("targets", [])])
            data = await memory.operate(
                context, identity, snapshot["user_event_id"], operation, args.get("targets", [])
            )
        updated = await runtime.build(
            context,
            snapshot["user_message"],
            request,
            refresh=True,
            extra=data if operation == "ask" else None,
        )
        return {
            "status": "ok",
            "data": data,
            "context_id": updated["context_id"],
            "context_revision": updated["revision"],
        }
    finally:
        await memory.aclose()


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--schemas"]:
            from hermes_runtime.memory_bridge import MemoryBridge

            result = MemoryBridge("", "", env={}).schemas()
        else:
            result = asyncio.run(invoke(json.loads(sys.stdin.read())))
    except Exception:
        result = {"status": "rejected", "error": "memory_operation_unavailable"}
    print(json.dumps(result, ensure_ascii=False))
