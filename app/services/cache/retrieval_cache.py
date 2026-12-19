"""Opt-in cache for final retrieval rankings on a local evaluation snapshot."""
import asyncio
import hashlib
import json

from dataclasses import dataclass
from time import perf_counter
from typing import Callable
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, ValidationError
from redis import Redis
from redis.exceptions import RedisError

from app.services.embeddings.gemini_embedder import FORMAT_VERSION
from app.services.retrieval.retrieval_orchestrator import RetrievalOrchestrator
from app.services.retrieval.retrieval_schemas import (
    RetrievalDiagnostics,
    RetrievalRequest,
    RetrievalResponse,
    RetrievalStrategy,
    RetrievedChunk,
)


CACHE_VERSION = "v1"


@dataclass
class RetrievalCacheStats:
    hits: int = 0
    misses: int = 0
    read_errors: int = 0
    write_errors: int = 0
    invalid_entries: int = 0
    writes: int = 0
    skipped_writes: int = 0


class CachedRanking(BaseModel):
    # Never store a previous request ID, latency or token usage.
    strategy: RetrievalStrategy
    candidate_count: int = Field(ge=1)
    chunks: list[RetrievedChunk]


async def run_sync(function, *args):
    """Do not block the event loop or close clients during outstanding I/O."""
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


class CachedRetriever:
    def __init__(
        self,
        retriever: RetrievalOrchestrator,
        cache: Redis,
        key_prefix: str,
        scope: dict[UUID, tuple[str, int]],
        verify_snapshot: Callable[[], None],
        ttl_seconds: int = 900,
        epoch: str = "1",
    ):
        if not scope:
            raise ValueError("Retrieval cache requires a fixed corpus scope")
        if ttl_seconds < 1 or not epoch.strip():
            raise ValueError("Invalid cache TTL or epoch")

        self.retriever = retriever
        self.cache = cache
        self.key_prefix = key_prefix.rstrip(":")
        self.verify_snapshot = verify_snapshot
        self.ttl_seconds = ttl_seconds
        self.epoch = epoch
        self.config = retriever.config
        self.stats = RetrievalCacheStats()
        self.scope = sorted(
            (str(version_id), source_hash, count)
            for version_id, (source_hash, count) in scope.items()
        )

    def _reranking_enabled(self, request: RetrievalRequest) -> bool:
        return (
            self.config.enable_reranking
            and request.enable_reranking is not False
        )

    def key_for(self, request: RetrievalRequest) -> str:
        config = self.config
        reranking = self._reranking_enabled(request)
        identity = {
            "query": request.query,
            "scope": self.scope,
            "corpus_epoch": self.epoch,
            "embedding_model": config.embedding_model,
            "embedding_dimension": config.embedding_dimension,
            "embedding_input_format": FORMAT_VERSION,
            "candidate_k": config.candidate_k,
            "final_top_k": config.final_top_k,
            "reranking_enabled": reranking,
            "reranker_model": config.reranker_model if reranking else None,
        }
        canonical = json.dumps(
            identity, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return f"{self.key_prefix}:cache:retrieval:{CACHE_VERSION}:{digest}"

    def _valid_ranking(
        self, ranking: CachedRanking, request: RetrievalRequest
    ) -> bool:
        count = ranking.candidate_count
        chunks = ranking.chunks
        expected_strategy = (
            RetrievalStrategy.DENSE_RERANKED
            if self._reranking_enabled(request) and count > 1
            else RetrievalStrategy.DENSE
        )
        return (
            ranking.strategy == expected_strategy
            and 1 <= count <= self.config.candidate_k
            and len(chunks) == min(self.config.final_top_k, count)
            and len({chunk.chunk_key for chunk in chunks}) == len(chunks)
            and all(
                chunk.final_rank == rank
                and 1 <= chunk.original_rank <= count
                and bool(chunk.content.strip())
                for rank, chunk in enumerate(chunks, start=1)
            )
        )

    def _read(
        self, key: str, request: RetrievalRequest
    ) -> CachedRanking | None:
        try:
            raw = self.cache.get(key)
        except (RedisError, UnicodeError):
            self.stats.read_errors += 1
            return None

        if raw is None:
            return None

        try:
            ranking = CachedRanking.model_validate_json(raw)
            if not self._valid_ranking(ranking, request):
                raise ValueError("Invalid cached ranking")
        except (ValidationError, ValueError, TypeError):
            self.stats.invalid_entries += 1
            return None

        return ranking

    def _write(self, key: str, ranking: CachedRanking) -> None:
        try:
            self.cache.set(
                key, ranking.model_dump_json(), ex=self.ttl_seconds
            )
            self.stats.writes += 1
        except (RedisError, UnicodeError):
            self.stats.write_errors += 1

    async def retrieve(self, request: RetrievalRequest) -> RetrievalResponse:
        started = perf_counter()
        if len(request.query) > self.config.max_query_length:
            raise ValueError("Query exceeds configured maximum length")

        key = self.key_for(request)
        ranking = await run_sync(self._read, key, request)

        if ranking is not None:
            # Redis must not bypass DB eligibility checks.
            # A failed scope check is a real retrieval failure, not a cache hit.
            await run_sync(self.verify_snapshot)
            self.stats.hits += 1
            elapsed = (perf_counter() - started) * 1000
            return RetrievalResponse(
                request_id=str(uuid4()),
                query=request.query,
                strategy=ranking.strategy,
                embedding_model=self.config.embedding_model,
                reranker_model=(
                    self.config.reranker_model
                    if ranking.strategy == RetrievalStrategy.DENSE_RERANKED
                    else None
                ),
                chunks=ranking.chunks,
                diagnostics=RetrievalDiagnostics(
                    cache_hit=True,
                    cache_lookup_ms=elapsed,
                    total_latency_ms=elapsed,
                    candidate_count=ranking.candidate_count,
                    final_chunk_count=len(ranking.chunks),
                    # No embedding, dense search or reranker ran this time.
                    reranking_attempted=False,
                    reranking_applied=False,
                    input_tokens=0,
                    output_tokens=0,
                ),
            )

        self.stats.misses += 1
        lookup_ms = (perf_counter() - started) * 1000
        result = await self.retriever.retrieve(request)
        result.diagnostics.cache_lookup_ms = lookup_ms

        # Do not persist empty results or degraded fallback rankings.
        if (
            result.chunks
            and result.diagnostics.candidate_count > 0
            and result.diagnostics.fallback_reason is None
            and result.strategy != RetrievalStrategy.DENSE_FALLBACK
        ):
            ranking = CachedRanking(
                strategy=result.strategy,
                candidate_count=result.diagnostics.candidate_count,
                chunks=result.chunks,
            )
            if self._valid_ranking(ranking, request):
                await run_sync(self._write, key, ranking)
            else:
                self.stats.skipped_writes += 1
        else:
            self.stats.skipped_writes += 1

        result.diagnostics.total_latency_ms = (
            perf_counter() - started
        ) * 1000
        return result
