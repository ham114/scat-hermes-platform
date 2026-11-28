import json
from uuid import uuid4

import httpx
import pytest

from hermes_runtime.run_failures import public_failure
from tests.hermes_runtime.test_platform_api import api as _api

api = _api


@pytest.mark.parametrize("error", ["PRIVATE key/path", {"api_key": "PRIVATE"}, None, []])
def test_unknown_upstream_errors_are_not_exposed(error):
    result = public_failure({"status": "failed", "error": error, "error_message": "PRIVATE"})
    assert result["error_code"] == "run_failed" and "PRIVATE" not in json.dumps(result)
    assert public_failure({"status": "completed", "error": error}) == {}


@pytest.mark.asyncio
async def test_failure_survives_get_sse_and_persistent_history_without_retry(api):
    client, native, registry, app = api
    thread = (await client.post("/api/v1/hermes/threads", json={})).json()["thread_id"]
    run = (
        await client.post(
            f"/api/v1/hermes/threads/{thread}/runs",
            json={
                "request_id": str(uuid4()),
                "message": "查询全部轨迹",
            },
        )
    ).json()["run_id"]
    code = "budget_exhausted:max_llm_tokens"
    path = f"/api/v1/hermes/threads/{thread}/runs/{run}"
    native.frames = [
        {"event": "message.delta", "delta": "已读取部分数据"},
        {
            "event": "run.failed",
            "completed": False,
            "error": code,
            "private": "PRIVATE",
        },
    ]
    original = native.__call__

    def handler(request):
        if request.method == "GET" and request.url.path == "/v1/runs/" + run:
            return httpx.Response(200, json=native.runs[run] | {"error": code, "stack": "PRIVATE"})
        return original(request)

    app.state.hermes_runtime._client._transport = httpx.MockTransport(handler)
    events = await client.get(path + "/events")
    assert code in events.text and "PRIVATE" not in events.text
    native.runs[run].update(status="failed", completed=False)
    response = (await client.get(path)).json()
    assert response["error_code"] == code and "预算已达上限" in response["error_message"]
    assert "error" not in response and "stack" not in response
    history = (await client.get(f"/api/v1/hermes/threads/{thread}/messages")).json()["items"][0]
    assert history["error_code"] == code and history["output"] == "已读取部分数据"
    # A late generic state cannot erase a more precise saved cause or partial output.
    context = registry.require_thread("owner-one", thread)
    registry.save_turn(context, {"run_id": run, "status": "failed"})
    assert registry.history_turns(context)["items"][0]["error_code"] == code
    assert len([r for r in native.requests if r.method == "POST"]) == 1


@pytest.mark.asyncio
async def test_sse_without_cause_reads_existing_run_to_recover_cause(api):
    client, native, _registry, app = api
    thread = (await client.post("/api/v1/hermes/threads", json={})).json()["thread_id"]
    run = (
        await client.post(
            f"/api/v1/hermes/threads/{thread}/runs",
            json={
                "request_id": str(uuid4()),
                "message": "查询",
            },
        )
    ).json()["run_id"]
    native.frames = [{"event": "run.failed", "completed": False}]
    original = native.__call__

    def handler(request):
        if request.method == "GET" and request.url.path == "/v1/runs/" + run:
            return httpx.Response(
                200,
                json={"run_id": run, "status": "failed", "error": "budget_exhausted:wall_seconds"},
            )
        return original(request)

    app.state.hermes_runtime._client._transport = httpx.MockTransport(handler)
    assert (
        "budget_exhausted:wall_seconds"
        in (await client.get(f"/api/v1/hermes/threads/{thread}/runs/{run}/events")).text
    )


@pytest.mark.asyncio
async def test_old_failed_history_recovers_cause_without_reposting_or_losing_output(api):
    client, native, registry, app = api
    thread = (await client.post("/api/v1/hermes/threads", json={})).json()["thread_id"]
    run = (
        await client.post(
            f"/api/v1/hermes/threads/{thread}/runs",
            json={"request_id": str(uuid4()), "message": "查询全部轨迹"},
        )
    ).json()["run_id"]
    context = registry.require_thread("owner-one", thread)
    registry.save_turn(context, {"run_id": run, "status": "failed", "output": "已读取250点"})
    gets = []
    original = native.__call__

    def handler(request):
        if request.method == "GET" and request.url.path == "/v1/runs/" + run:
            gets.append(request)
            return httpx.Response(
                200,
                json={"run_id": run, "status": "failed", "error": "budget_exhausted:max_llm_tokens"},
            )
        return original(request)

    app.state.hermes_runtime._client._transport = httpx.MockTransport(handler)
    path = f"/api/v1/hermes/threads/{thread}/messages"
    item = (await client.get(path)).json()["items"][0]
    assert item["error_code"] == "budget_exhausted:max_llm_tokens"
    assert item["output"] == "已读取250点"
    assert (await client.get(path)).json()["items"][0] == item
    assert len(gets) == 1
    assert len([r for r in native.requests if r.method == "POST"]) == 1
