"""Opt-in exact-match answer caching for public local RAG queries."""

import hashlib
import json

from dataclasses import dataclass
from time import perf_counter
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from redis import Redis
from redis.exceptions import RedisError

from app.services.cache.retrieval_cache import run_sync
from app.services.generation.context_schemas import ContextBundle
from app.services.generation.generation_config import ProviderName
from app.services.generation.generation_schemas import (
    GenerationDiagnostics,
    GenerationPrompt,
    GenerationResponse,
    GenerationStatus,
)
from app.services.generation.llm_orchestrator import LLMOrchestrator


CACHE_VERSION = "v1"


@dataclass
class AnswerCacheStats:
    hits: int = 0
    misses: int = 0
    read_errors: int = 0
    write_errors: int = 0
    invalid_entries: int = 0
    writes: int = 0
    skipped_writes: int = 0


class CachedAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Only stable answer data is stored, not old request diagnostics.
    answer: str = Field(min_length=1, max_length=20000)
    provider: ProviderName
    model: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    cited_ids: list[str] = Field(min_length=1)


class CachedAnswerGenerator:
    def __init__(
        self,
        generator: LLMOrchestrator,
        cache: Redis,
        key_prefix: str,
        scope: dict[UUID, tuple[str, int]],
        ttl_seconds: int = 600,
        epoch: str = "1",
    ):
        if not scope:
            raise ValueError("Answer cache requires a fixed corpus scope")
        if ttl_seconds < 1 or not epoch.strip():
            raise ValueError("Invalid cache TTL or epoch")

        self.generator = generator
        self.cache = cache
        self.key_prefix = key_prefix.rstrip(":")
        self.ttl_seconds = ttl_seconds
        self.epoch = epoch
        self.stats = AnswerCacheStats()
        self.scope = sorted(
            (str(version_id), source_hash, count)
            for version_id, (source_hash, count) in scope.items()
        )

    def key_for(
        self,
        context: ContextBundle,
        prompt: GenerationPrompt,
    ) -> str:
        # Use exact prompt text and evidence/source mapping.
        # Do not include request-specific IDs, timings or diagnostics.
        identity = {
            "query": context.query,
            "scope": self.scope,
            "corpus_epoch": self.epoch,
            "prompt": prompt.model_dump(mode="json"),
            "context_json": context.context_json,
            "passages": [
                passage.model_dump(mode="json")
                for passage in context.passages
            ],
            "sources": {
                citation_id: source.model_dump(mode="json")
                for citation_id, source in context.sources.items()
            },
            "routes": [
                route.model_dump(mode="json")
                for route in self.generator.routes
            ],
            "max_output_tokens": self.generator.config.max_output_tokens,
        }
        canonical = json.dumps(
            identity, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return f"{self.key_prefix}:cache:answer:{CACHE_VERSION}:{digest}"

    def _read(self, key: str) -> CachedAnswer | None:
        try:
            raw = self.cache.get(key)
        except (RedisError, UnicodeError):
            self.stats.read_errors += 1
            return None

        if raw is None:
            return None

        try:
            return CachedAnswer.model_validate_json(raw)
        except (ValidationError, ValueError, TypeError):
            self.stats.invalid_entries += 1
            return None

    def _write(self, key: str, answer: CachedAnswer) -> None:
        try:
            self.cache.set(
                key, answer.model_dump_json(), ex=self.ttl_seconds
            )
            self.stats.writes += 1
        except (RedisError, UnicodeError):
            self.stats.write_errors += 1

    def _is_valid(
        self,
        cached: CachedAnswer,
        context: ContextBundle,
        prompt: GenerationPrompt,
    ) -> bool:
        primary = self.generator.routes[0]
        if (
            not cached.answer.strip()
            or cached.provider != primary.provider
            or cached.model != primary.model
            or cached.prompt_version != prompt.prompt_version
        ):
            return False

        # Citation IDs must still resolve against the current context.
        validation = self.generator.citation_validator.validate(
            answer=cached.answer,
            context=context,
            require_citations=True,
        )
        return (
            validation.valid
            and bool(validation.cited_ids)
            and validation.cited_ids == cached.cited_ids
        )

    @staticmethod
    def _elapsed_ms(started: float) -> float:
        return round((perf_counter() - started) * 1000, 3)

    async def generate(self, context: ContextBundle, *, validate_output=None) -> GenerationResponse:
        started = perf_counter()

        # Preserve the orchestrator's input validation and no-evidence policy.
        if not context.query.strip() or not context.passages:
            response = await self.generator.generate(context)
            if validate_output is not None:
                await validate_output(response)
            return response

        # Build the same prompt the orchestrator will use on a miss.
        prompt = self.generator.prompt_builder.build(context)
        key = self.key_for(context, prompt)
        cached = await run_sync(self._read, key)

        if cached is not None:
            if self._is_valid(cached, context, prompt):
                self.stats.hits += 1
                elapsed = self._elapsed_ms(started)
                response = GenerationResponse(
                    request_id=str(context.request_id),
                    status=GenerationStatus.SUCCESS,
                    answer=cached.answer,
                    provider=cached.provider,
                    model=cached.model,
                    cited_ids=cached.cited_ids,
                    diagnostics=GenerationDiagnostics(
                        attempts=[],
                        fallback_used=False,
                        fallback_level=None,
                        total_latency_ms=elapsed,
                        prompt_version=prompt.prompt_version,
                        cache_hit=True,
                        cache_lookup_ms=elapsed,
                    ),
                )
                if validate_output is not None:
                    await validate_output(response)
                return response
            self.stats.invalid_entries += 1

        self.stats.misses += 1
        lookup_ms = self._elapsed_ms(started)
        response = await self.generator.generate(context)
        response.diagnostics.cache_lookup_ms = lookup_ms
        # Approval is mandatory BEFORE any cache write when a guard is supplied.
        if validate_output is not None:
            await validate_output(response)

        # Only cache successful primary-model responses.
        # A fallback success is valid for the live request, but must not
        # replace a primary answer in Redis.
        if (
            response.status == GenerationStatus.SUCCESS
            and response.answer
            and response.provider is not None
            and response.model
            and response.cited_ids
            and response.error_code is None
            and not response.diagnostics.fallback_used
            and response.diagnostics.prompt_version == prompt.prompt_version
        ):
            candidate = CachedAnswer(
                answer=response.answer,
                provider=response.provider,
                model=response.model,
                prompt_version=response.diagnostics.prompt_version,
                cited_ids=response.cited_ids,
            )
            if self._is_valid(candidate, context, prompt):
                await run_sync(self._write, key, candidate)
            else:
                self.stats.skipped_writes += 1
        else:
            self.stats.skipped_writes += 1

        response.diagnostics.total_latency_ms = self._elapsed_ms(started)
        return response
