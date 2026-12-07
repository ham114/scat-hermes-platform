from __future__ import annotations

import copy
import hashlib
import json
import threading
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from application.modular_knowledge import ModularKnowledgeService
from core import settings
from core.settings import AnalysisIdentityMode
from modular_rag_gateway.server import create_server
from service.modular_knowledge_api import get_modular_knowledge_service, router

SHA = "a" * 64
COLLECTION = "test-ready-corpus"
BASE = "/api/v1/knowledge/modular"


def evidence():
    text = " Original SCAT evidence.\n"
    return {"chunk_id": "kc-original", "source_id": "manual", "source_version": "v1",
            "text": text, "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "section_path": ["Chapter", "Section"],
            "locator": {"page": 2, "doc_item_refs": ["#/texts/1"]}, "score": .1}


def payload():
    return {"schema_version": "modular-rag-search/1", "backend": "modular_rag",
            "collection": COLLECTION, "corpus_sha256": SHA, "results": [evidence()]}


def service(handler, **overrides):
    def factory(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)
    options = dict(enabled=True, base_url="http://127.0.0.1:18503", collection=COLLECTION,
                   corpus_sha256=SHA, http_client_factory=factory)
    return ModularKnowledgeService(**(options | overrides))


@pytest.mark.asyncio
async def test_new_client_preserves_original_text_and_nested_provenance():
    def handle(request):
        assert request.url.path == "/search"
        assert json.loads(request.content) == {"query": "SCAT", "limit": 3}
        return httpx.Response(200, json=payload())
    result = await service(handle).search(" SCAT ", 3)
    assert result["status"] == "ok"
    assert result["operation"] == "search_scat_modular_knowledge"
    assert result["data"]["results"][0] == evidence()


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"enabled": False}, {"corpus_sha256": None}, {"collection": ""},
    {"base_url": "http://example.com:18503"},
    {"base_url": "http://user:secret@127.0.0.1:18503"},
    {"base_url": "http://127.0.0.1:18503/unexpected"},
])
async def test_disabled_or_unconfigured_does_not_contact_backend(overrides):
    def forbidden(_):
        raise AssertionError("Unexpected backend request")
    assert (await service(forbidden, **overrides).search("SCAT"))["status"] == "unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", [
    lambda p: p.update(corpus_sha256="b" * 64),
    lambda p: p.update(collection="other"),
    lambda p: p["results"][0].update(text="changed"),
    lambda p: p["results"][0].update(locator={}),
    lambda p: p["results"][0].pop("source_version"),
    lambda p: p["results"].append(copy.deepcopy(p["results"][0])),
])
async def test_wrong_snapshot_or_evidence_is_rejected(mutation):
    value = payload()
    mutation(value)
    result = await service(lambda _: httpx.Response(200, json=value)).search("SCAT")
    assert result["status"] == "invalid_response" and result["data"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    httpx.Response(200, content=b"not JSON"),
    httpx.Response(200, content=b"x" * 262145),
])
async def test_invalid_or_oversized_wire_response(response):
    assert (await service(lambda _: response).search("SCAT"))["status"] == "invalid_response"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["timeout", "redirect", "http_error"])
async def test_backend_failures_are_sanitized(kind, caplog):
    def handle(request):
        if kind == "timeout":
            raise httpx.ReadTimeout("private-secret", request=request)
        if kind == "redirect":
            return httpx.Response(302, headers={"Location": "http://private-secret"})
        return httpx.Response(500, content="private-secret")
    result = await service(handle).search("SCAT")
    assert result["status"] == "retrieval_error"
    assert "private-secret" not in json.dumps(result) + caplog.text


@pytest.mark.asyncio
async def test_status_pins_collection_and_corpus():
    def handle(request):
        assert request.url.path == "/health"
        return httpx.Response(200, json={"schema_version": "modular-rag-health/1",
            "backend": "modular_rag", "status": "ready", "collection": COLLECTION,
            "corpus_sha256": SHA, "chunk_count": 149})
    assert (await service(handle).status())["data"]["chunk_count"] == 149


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_SECRET", SecretStr("test-secret"))
    monkeypatch.setattr(settings, "ANALYSIS_IDENTITY_MODE", AnalysisIdentityMode.SINGLE_USER)
    monkeypatch.setattr(settings, "ANALYSIS_SINGLE_USER_ID", "test-owner")
    monkeypatch.setattr(settings, "PORTAL_SIGNING_KEY_FILE", "")
    application = FastAPI()
    application.include_router(router)
    application.dependency_overrides[get_modular_knowledge_service] = lambda: service(
        lambda _: httpx.Response(200, json=payload()))
    return application


@pytest.mark.asyncio
async def test_route_requires_existing_auth_and_accepts_valid_request(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(BASE + "/search", json={"query": "SCAT"})).status_code == 401
        result = await client.post(BASE + "/search", json={"query": "SCAT"},
                                   headers={"Authorization": "Bearer test-secret"})
        assert result.status_code == 200
        assert result.json()["data"]["results"][0]["chunk_id"] == "kc-original"


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{"collection": "other"}, {"user_id": "other"},
                                   {"backend_url": "http://private"}, {"limit": 11},
                                   {"limit": True}, {"query": " "}])
async def test_route_rejects_backend_selection_and_invalid_inputs(app, extra):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(BASE + "/search", json={"query": "SCAT", **extra},
                                     headers={"Authorization": "Bearer test-secret"})
        assert response.status_code == 422


@pytest.mark.asyncio
async def test_route_disabled_and_unverified_identity_are_explicit(app, monkeypatch):
    app.dependency_overrides[get_modular_knowledge_service] = lambda: service(None, enabled=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"Authorization": "Bearer test-secret"}) as client:
        assert (await client.post(BASE + "/search", json={"query": "SCAT"})).status_code == 503
        monkeypatch.setattr(settings, "ANALYSIS_IDENTITY_MODE", AnalysisIdentityMode.TRUSTED_PROXY)
        response = await client.get(BASE + "/status", headers={"X-Authenticated-User": "forged"})
        assert response.status_code == 503
        assert "Verified portal identity" in response.text


def test_private_bridge_contract_and_sanitized_errors():
    def search(query, limit):
        if query == "fail":
            raise RuntimeError("private-secret")
        return [evidence()]
    server = create_server(SimpleNamespace(search=search), collection=COLLECTION,
                           corpus_sha256=SHA, chunk_count=149, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False) as client:
            assert client.get("/health").json()["chunk_count"] == 149
            assert client.post("/search", json={"query": "SCAT", "limit": 3}).json() == payload()
            assert client.post("/search", json={"query": "SCAT", "collection": "other"}).status_code == 400
            assert client.post("/search", json={"query": "SCAT", "limit": True}).status_code == 400
            assert client.post("/search", content="invalid").status_code == 400
            assert client.post("/ingest", json={}).status_code == 404
            failed = client.post("/search", json={"query": "fail"})
            assert failed.status_code == 503 and "private-secret" not in failed.text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_bridge_cannot_bind_public_interface():
    with pytest.raises(ValueError, match="loopback"):
        create_server(None, collection=COLLECTION, corpus_sha256=SHA, chunk_count=149,
                      host="0.0.0.0", port=0)


def test_modular_tool_and_legacy_tool_are_both_published():
    from pathlib import Path

    from application.readonly import READ_ONLY_TOOLS
    from application.readonly_extensions import ALL_READ_ONLY_TOOLS
    from hermes_runtime.skills import SkillRelease

    root = Path(__file__).resolve().parents[2]
    release = SkillRelease(root, root / "services/hermes/skills.lock.json")
    operations = release.entries["aviation-knowledge"]["allowed_operations"]
    assert "search_scat_knowledge" in READ_ONLY_TOOLS
    assert "search_scat_knowledge" in ALL_READ_ONLY_TOOLS
    assert "search_scat_modular_knowledge" in ALL_READ_ONLY_TOOLS
    assert "mcp__scat__search_scat_knowledge" in operations
    assert "mcp__scat__search_scat_modular_knowledge" in operations
