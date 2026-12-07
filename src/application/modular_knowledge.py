"""Opt-in modular RAG client; independent from the existing knowledge backend."""

from __future__ import annotations

import hashlib
import ipaddress
import logging
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

logger = logging.getLogger(__name__)
OPERATION = "search_scat_modular_knowledge"
MAX_RESPONSE_BYTES = 262144


class ModularKnowledgeSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=1000)
    limit: int = Field(default=5, ge=1, le=10, strict=True)


class ModularEvidence(BaseModel):
    # Preserve optional source fields without altering text or nested provenance.
    model_config = ConfigDict(extra="allow")
    chunk_id: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    source_version: str = Field(min_length=1)
    text: str = Field(min_length=1)
    text_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    locator: dict[str, Any]
    section_path: list[str]
    score: float = Field(allow_inf_nan=False)

    @model_validator(mode="after")
    def verify_evidence(self):
        if not self.locator or not self.text.strip():
            raise ValueError("Missing original evidence")
        if hashlib.sha256(self.text.encode()).hexdigest() != self.text_sha256:
            raise ValueError("Evidence text hash mismatch")
        return self


class ModularSearchPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["modular-rag-search/1"]
    backend: Literal["modular_rag"]
    collection: str
    corpus_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    results: list[ModularEvidence] = Field(max_length=10)


class ModularHealthPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["modular-rag-health/1"]
    backend: Literal["modular_rag"]
    status: Literal["ready"]
    collection: str
    corpus_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    chunk_count: int = Field(gt=0, strict=True)


class ModularKnowledgeService:
    """Call a configured loopback bridge and require a pinned corpus identity."""

    def __init__(
        self, *, enabled: bool, base_url: str, collection: str,
        corpus_sha256: str | None, timeout: float = 30, http_client_factory=None,
    ):
        self.enabled = enabled
        self.base_url = base_url.rstrip("/")
        self.collection = collection
        self.corpus_sha256 = corpus_sha256
        self.timeout = timeout
        self.http_client_factory = http_client_factory or httpx.AsyncClient

    def _configured(self) -> bool:
        import re

        try:
            url = urlsplit(self.base_url)
            return bool(
                url.scheme == "http" and url.hostname
                and ipaddress.ip_address(url.hostname).is_loopback
                and url.port and not url.username and not url.password
                and not url.path and not url.query and not url.fragment
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{1,61}[A-Za-z0-9]", self.collection)
                and re.fullmatch(r"[a-f0-9]{64}", self.corpus_sha256 or "")
                and 0 < self.timeout <= 60
            )
        except ValueError:
            return False

    @staticmethod
    def _failure(status: str, operation: str) -> dict:
        return {"status": status, "operation": operation, "data": None}

    async def _request(self, operation: str, model, *, body: dict | None = None) -> dict:
        if not self.enabled or not self._configured():
            return self._failure("unavailable", operation)
        try:
            async with self.http_client_factory(
                timeout=self.timeout, trust_env=False, follow_redirects=False
            ) as client:
                response = (
                    await client.get(self.base_url + "/health") if body is None
                    else await client.post(self.base_url + "/search", json=body)
                )
                response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("modular_retrieval_failed error_type=%s", type(exc).__name__)
            return self._failure("retrieval_error", operation)
        try:
            if len(response.content) > MAX_RESPONSE_BYTES:
                raise ValueError("Response exceeds limit")
            payload = model.model_validate(response.json())
            if payload.collection != self.collection or payload.corpus_sha256 != self.corpus_sha256:
                raise ValueError("Unexpected corpus identity")
            if body is not None:
                ids = [r.chunk_id for r in payload.results]
                if len(ids) > body["limit"] or len(set(ids)) != len(ids):
                    raise ValueError("Invalid result list")
        except (ValueError, TypeError) as exc:
            logger.warning("modular_retrieval_invalid error_type=%s", type(exc).__name__)
            return self._failure("invalid_response", operation)
        return {"status": "ok", "operation": operation, "data": payload.model_dump(mode="json")}

    async def search(self, query: str, limit: int = 5) -> dict:
        value = ModularKnowledgeSearchInput(query=query, limit=limit)
        result = await self._request(OPERATION, ModularSearchPayload, body=value.model_dump())
        return {**result, "query": value.query}

    async def status(self) -> dict:
        return await self._request("get_scat_modular_knowledge_status", ModularHealthPayload)
