"""Additive, authenticated modular knowledge routes; disabled by default."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from application.modular_knowledge import ModularKnowledgeSearchInput, ModularKnowledgeService
from core import settings
from core.settings import AnalysisIdentityMode
from service.auth import verify_bearer
from service.identity import get_analysis_owner_id


def modular_knowledge_owner(
    request: Request,
    value: Annotated[str | None, Header(alias="X-Authenticated-User")] = None,
) -> str:
    if (
        settings.ANALYSIS_IDENTITY_MODE == AnalysisIdentityMode.TRUSTED_PROXY
        and not settings.PORTAL_SIGNING_KEY_FILE
    ):
        raise HTTPException(503, "Verified portal identity is not configured")
    return get_analysis_owner_id(value, request)


router = APIRouter(
    prefix="/api/v1/knowledge/modular", tags=["Modular knowledge"],
    dependencies=[Depends(verify_bearer), Depends(modular_knowledge_owner)],
)


def get_modular_knowledge_service() -> ModularKnowledgeService:
    return ModularKnowledgeService(
        enabled=settings.SCAT_MODULAR_RAG_ENABLED,
        base_url=settings.SCAT_MODULAR_RAG_URL,
        collection=settings.SCAT_MODULAR_RAG_COLLECTION,
        corpus_sha256=settings.SCAT_MODULAR_RAG_CORPUS_SHA256,
        timeout=settings.SCAT_MODULAR_RAG_TIMEOUT_SECONDS,
    )


Service = Annotated[ModularKnowledgeService, Depends(get_modular_knowledge_service)]


def respond(result: dict):
    code = {"ok": 200, "unavailable": 503, "retrieval_error": 502, "invalid_response": 502}
    return JSONResponse(result, status_code=code[result["status"]])


@router.post("/search")
async def search(body: ModularKnowledgeSearchInput, service: Service):
    """Return source evidence from the separately configured modular RAG backend."""
    return respond(await service.search(body.query, body.limit))


@router.get("/status")
async def status(service: Service):
    """Probe the pinned corpus without invoking a generation model."""
    return respond(await service.status())
