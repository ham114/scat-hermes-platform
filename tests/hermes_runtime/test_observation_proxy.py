"""The actual private proxy observes every role and fences unknown delivery."""

import json
import sqlite3

import httpx
import pytest


@pytest.mark.asyncio
async def test_proxy_all_roles_cross_retired_limits_and_unknown_is_not_replayed(
    tmp_path, monkeypatch
):
    from scripts import run_autonomy_proxy as module

    directory = tmp_path / "var/deploy/autonomy/secrets"
    directory.mkdir(parents=True)
    for role in ("memory", "author", "trial"):
        key = directory / (role + ".key")
        key.write_text((role + "-synthetic-") * 5)
        key.chmod(0o600)
    key_file = tmp_path / "var/deploy/honcho/secrets/honcho.env"
    key_file.parent.mkdir(parents=True)
    key_file.write_text("LLM_OPENAI_API_KEY=synthetic-local-test-only")
    # Retired configuration cannot gate startup or requests.
    (directory.parent / "proxy.json").write_text(
        json.dumps(
            {"daily_requests": 1, "daily_units": 1, "lifetime_requests": 1, "lifetime_units": 1}
        )
    )
    monkeypatch.setenv("SCAT_MODEL_CAMPAIGN_FILE", "missing-retired-campaign.json")
    monkeypatch.setenv("SCAT_VALIDATION_PROXY_SCOPE_FILE", "missing-retired-proxy.json")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    seen = []

    def upstream(request):
        assert str(request.url) == "https://api.deepseek.com/chat/completions"
        body = json.loads(request.content)
        seen.append(body)
        if body["messages"][0]["content"] == "lose-receipt":
            raise httpx.ReadTimeout("synthetic ambiguous delivery", request=request)
        assert body.get("max_tokens", 100000) == 100000
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "synthetic response"}}],
                "usage": {"prompt_tokens": 2000001, "completion_tokens": 4},
            },
        )

    original = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: original(**kw, transport=httpx.MockTransport(upstream))
    )
    ledger = tmp_path / "isolated-usage.sqlite"
    app = module.create_app(ledger_path=ledger)
    async with original(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for role in ("memory", "author", "trial"):
            headers = {"authorization": "Bearer " + (directory / (role + ".key")).read_text()}
            for i in range(2):
                response = await client.post(
                    "/v1/chat/completions",
                    headers=headers,
                    json={
                        "messages": [{"role": "user", "content": role + str(i)}],
                        **({"max_tokens": 100000} if i == 0 else {}),
                    },
                )
                assert response.status_code == 200
        headers = {"authorization": "Bearer " + (directory / "memory.key").read_text()}
        payload = {"messages": [{"role": "user", "content": "lose-receipt"}]}
        assert (
            await client.post("/v1/chat/completions", headers=headers, json=payload)
        ).status_code == 503
        before = len(seen)
        assert (
            await client.post("/v1/chat/completions", headers=headers, json=payload)
        ).status_code == 503
        assert len(seen) == before
        assert (await client.post("/v1/chat/completions", json=payload)).status_code == 401
        assert (await client.get("/health")).json()["usage_mode"] == "observation_only"
    assert all(
        "max_tokens" not in row for row in seen if row["messages"][0]["content"].endswith("1")
    )
    with sqlite3.connect(ledger) as db:
        assert db.execute("SELECT count(*) FROM model_calls WHERE state='ok'").fetchone()[0] == 6
        assert (
            db.execute(
                "SELECT count(*) FROM model_calls WHERE state='unknown' AND usage_reported=0"
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT sum(input_tokens) FROM model_calls WHERE usage_reported=1"
            ).fetchone()[0]
            == 6 * 2000001
        )
