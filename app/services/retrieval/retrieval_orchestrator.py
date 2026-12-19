import asyncio
import logging
import math

from time import perf_counter
from uuid import uuid4
from typing import Awaitable, Callable

from app.services.retrieval.retrieval_config import (
    RetrievalConfig,
)

from app.services.retrieval.retrieval_schemas import (
    RetrievalRequest,
    RetrievedChunk,
    RetrievalResponse,
    RetrievalDiagnostics,
    RetrievalStrategy,
    FallbackReason,
)


logger = logging.getLogger(__name__)


class RerankerUnavailable(Exception):
    """Expected external reranker failure."""


class InvalidRanking(Exception):
    """Reranker returned an invalid ranking."""


class RetrievalOrchestrator:

    def __init__(
        self,
        embed_query: Callable[
            [str],
            Awaitable[list[float]],
        ],
        dense_search: Callable[
            [list[float], int],
            Awaitable[list[RetrievedChunk]],
        ],
        rerank: Callable[
            [str, list[dict], int],
            Awaitable[dict],
        ] | None = None,
        config: RetrievalConfig | None = None,
    ):

        self.embed_query = embed_query

        self.dense_search = dense_search

        self.rerank = rerank

        self.config = config or RetrievalConfig()

        if self.config.enable_reranking and rerank is None:

            raise ValueError(
                "Reranker dependency is required "
                "when reranking is enabled"
            )

    # ========================================================
    # EMBEDDING VALIDATION
    # ========================================================

    def _validate_embedding(
        self,
        embedding: list[float],
    ):

        if len(embedding) != (
            self.config.embedding_dimension
        ):

            raise ValueError(
                "Invalid embedding dimension"
            )

        if any(
            not math.isfinite(value)
            for value in embedding
        ):

            raise ValueError(
                "Embedding contains invalid values"
            )

        if not any(embedding):

            raise ValueError(
                "Embedding cannot be a zero vector"
            )

    # ========================================================
    # CANDIDATE VALIDATION
    # ========================================================

    @staticmethod
    def _validate_candidates(
        candidates: list[RetrievedChunk],
    ):

        keys = [
            chunk.chunk_key
            for chunk in candidates
        ]

        if len(keys) != len(set(keys)):

            raise ValueError(
                "Duplicate retrieval candidates"
            )

    # ========================================================
    # APPLY RERANKING
    # ========================================================

    @staticmethod
    def _apply_ranking(
        candidates: list[RetrievedChunk],
        ranked_output: dict,
        top_k: int,
    ) -> list[RetrievedChunk]:

        candidate_map = {
            chunk.chunk_key: chunk
            for chunk in candidates
        }

        try:

            full_keys = [
                item["chunk_key"]
                for item in ranked_output["full_ranking"]
            ]

            ranked_keys = [
                item["chunk_key"]
                for item in ranked_output["ranked_chunks"]
            ]

            if any(
                not isinstance(key, str)
                for key in full_keys + ranked_keys
            ):

                raise InvalidRanking(
                    "Chunk IDs must be strings"
                )

        except (KeyError, TypeError) as exc:

            raise InvalidRanking(
                "Invalid ranking response format"
            ) from exc

        if (
            len(full_keys) != len(candidates)
            or len(set(full_keys)) != len(full_keys)
            or set(full_keys) != set(candidate_map)
        ):

            raise InvalidRanking(
                "Full ranking is not a valid permutation"
            )

        expected_count = min(
            top_k,
            len(candidates),
        )

        if len(ranked_keys) != expected_count:

            raise InvalidRanking(
                "Incorrect result count"
            )

        if ranked_keys != full_keys[:expected_count]:

            raise InvalidRanking(
                "Selected chunks do not match full ranking"
            )

        # Keep the original database content and metadata.
        # The LLM determines ordering only.

        return [
            candidate_map[key]
            for key in ranked_keys
        ]

    # ========================================================
    # MAIN RETRIEVAL PIPELINE
    # ========================================================

    async def retrieve(
        self,
        request: RetrievalRequest,
    ) -> RetrievalResponse:

        request_id = str(uuid4())

        started_at = perf_counter()

        query = request.query

        if len(query) > self.config.max_query_length:

            raise ValueError(
                "Query exceeds configured maximum length"
            )

        diagnostics = RetrievalDiagnostics()

        strategy = RetrievalStrategy.DENSE

        # ----------------------------------------------------
        # 1. Generate query embedding
        # ----------------------------------------------------

        embedding_start = perf_counter()

        embedding = await asyncio.wait_for(
            self.embed_query(query),
            timeout=(
                self.config.embedding_timeout_seconds
            ),
        )

        self._validate_embedding(embedding)

        diagnostics.embedding_latency_ms = (
            perf_counter() - embedding_start
        ) * 1000

        # ----------------------------------------------------
        # 2. Retrieve dense candidates
        # ----------------------------------------------------

        retrieval_start = perf_counter()

        candidates = await asyncio.wait_for(
            self.dense_search(
                embedding,
                self.config.candidate_k,
            ),
            timeout=(
                self.config.retrieval_timeout_seconds
            ),
        )

        candidates = candidates[
            :self.config.candidate_k
        ]

        self._validate_candidates(candidates)

        diagnostics.retrieval_latency_ms = (
            perf_counter() - retrieval_start
        ) * 1000

        diagnostics.candidate_count = len(
            candidates
        )

        # Preserve the original dense ranking.

        final_chunks = candidates[
            :self.config.final_top_k
        ]

        # ----------------------------------------------------
        # 3. Determine reranking policy
        # ----------------------------------------------------

        reranking_enabled = (
            self.config.enable_reranking
            and request.enable_reranking is not False
        )

        # ----------------------------------------------------
        # 4. Optional LLM reranking
        # ----------------------------------------------------

        if (
            reranking_enabled
            and self.rerank is not None
            and len(candidates) > 1
        ):

            diagnostics.reranking_attempted = True

            reranking_start = perf_counter()

            try:

                ranked_output = await asyncio.wait_for(
                    self.rerank(
                        query,
                        [
                            chunk.model_dump(mode="json")
                            for chunk in candidates
                        ],
                        self.config.final_top_k,
                    ),
                    timeout=(
                        self.config.reranking_timeout_seconds
                    ),
                )

                # Record available usage even if ranking
                # validation subsequently fails.

                diagnostics.input_tokens = (
                    ranked_output.get("input_tokens", 0)
                )

                diagnostics.output_tokens = (
                    ranked_output.get("output_tokens", 0)
                )

                final_chunks = self._apply_ranking(
                    candidates,
                    ranked_output,
                    self.config.final_top_k,
                )

                diagnostics.reranking_applied = True

                strategy = (
                    RetrievalStrategy.DENSE_RERANKED
                )

            except TimeoutError:

                diagnostics.fallback_reason = (
                    FallbackReason.RERANKER_TIMEOUT
                )

                strategy = RetrievalStrategy.DENSE_FALLBACK

            except RerankerUnavailable:

                diagnostics.fallback_reason = (
                    FallbackReason.RERANKER_UNAVAILABLE
                )

                strategy = RetrievalStrategy.DENSE_FALLBACK

            except InvalidRanking:

                diagnostics.fallback_reason = (
                    FallbackReason.INVALID_RANKING
                )

                strategy = RetrievalStrategy.DENSE_FALLBACK

            finally:

                diagnostics.reranking_latency_ms = (
                    perf_counter() - reranking_start
                ) * 1000

        # ----------------------------------------------------
        # 5. Assign final ranking
        # ----------------------------------------------------

        final_chunks = [
            chunk.model_copy(
                update={"final_rank": rank}
            )
            for rank, chunk in enumerate(
                final_chunks,
                start=1,
            )
        ]

        diagnostics.final_chunk_count = len(
            final_chunks
        )

        diagnostics.total_latency_ms = (
            perf_counter() - started_at
        ) * 1000

        # ----------------------------------------------------
        # 6. Structured logging
        # ----------------------------------------------------

        logger.info(
            "retrieval_completed",
            extra={
                "request_id": request_id,
                "retrieval_strategy": strategy.value,
                "retrieval_diagnostics": (
                    diagnostics.model_dump(mode="json")
                ),
            },
        )

        # ----------------------------------------------------
        # 7. Build standardized response
        # ----------------------------------------------------

        return RetrievalResponse(
            request_id=request_id,
            query=query,
            strategy=strategy,
            embedding_model=self.config.embedding_model,
            reranker_model=(
                self.config.reranker_model
                if diagnostics.reranking_attempted
                else None
            ),
            chunks=final_chunks,
            diagnostics=diagnostics,
        )