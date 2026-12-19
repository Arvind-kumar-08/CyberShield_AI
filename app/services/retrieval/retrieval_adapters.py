import asyncio
import logging

from typing import Callable

from groq import APIError

from app.services.retrieval.retrieval_schemas import (
    RetrievedChunk,
)

from app.services.retrieval.retrieval_orchestrator import (
    InvalidRanking,
    RerankerUnavailable,
)


logger = logging.getLogger(__name__)


# ============================================================
# BOUNDED SYNCHRONOUS WORKER
# ============================================================

class BoundedSyncRunner:

    def __init__(
        self,
        max_concurrency: int = 1,
    ):

        if max_concurrency < 1:

            raise ValueError(
                "max_concurrency must be positive"
            )

        self._semaphore = asyncio.Semaphore(
            max_concurrency
        )

        self._tasks: set[asyncio.Task] = set()

        self._closed = False

    def _on_done(
        self,
        task: asyncio.Task,
    ):

        self._tasks.discard(task)

        self._semaphore.release()

        # Retrieve background exceptions so timed-out
        # requests do not produce unhandled task errors.

        if not task.cancelled():

            task.exception()

    async def run(
        self,
        function: Callable,
        *args,
        **kwargs,
    ):

        if self._closed:

            raise RuntimeError(
                "Worker runner is closed"
            )

        await self._semaphore.acquire()

        if self._closed:

            self._semaphore.release()

            raise RuntimeError(
                "Worker runner is closed"
            )

        try:

            task = asyncio.create_task(
                asyncio.to_thread(
                    function,
                    *args,
                    **kwargs,
                )
            )

        except BaseException:

            self._semaphore.release()

            raise

        self._tasks.add(task)

        task.add_done_callback(
            self._on_done
        )

        # Cancellation of the caller must not cancel
        # the background task and release its slot early.

        return await asyncio.shield(task)

    async def close(self):

        self._closed = True

        if self._tasks:

            await asyncio.gather(
                *list(self._tasks),
                return_exceptions=True,
            )


# ============================================================
# GEMINI EMBEDDING ADAPTER
# ============================================================

class AsyncEmbeddingAdapter:

    def __init__(
        self,
        embedder,
    ):

        self.embedder = embedder

        # Existing embedder maintains mutable
        # request-rate tracking state.

        self.runner = BoundedSyncRunner(
            max_concurrency=1
        )

    async def embed_query(
        self,
        query: str,
    ) -> list[float]:

        return await self.runner.run(
            self.embedder.embed_query,
            query,
        )

    async def close(self):

        await self.runner.close()


# ============================================================
# CONVERT DATABASE ROW TO STANDARDIZED CHUNK
# ============================================================

def convert_chunk(
    row: dict,
    rank: int,
) -> RetrievedChunk:

    source_sha256 = row["source_sha256"]

    chunk_index = row["chunk_index"]

    chunk_key = (
        f"{source_sha256}:{chunk_index}"
    )

    metadata = (
        row.get("chunk_metadata") or {}
    )

    dense_score = row.get(
        "dense_score"
    )

    return RetrievedChunk(
        chunk_key=chunk_key,
        chunk_id=str(row["chunk_id"]),
        chunk_index=chunk_index,
        source_sha256=source_sha256,
        content=row["content"],
        document_title=row.get(
            "document_title"
        ),
        section_title=row.get(
            "section_title"
        ),
        source_url=row.get(
            "source_url"
        ),
        page_start=row.get(
            "page_start"
        ),
        page_end=row.get(
            "page_end"
        ),
        dense_score=(
            float(dense_score)
            if dense_score is not None
            else None
        ),
        original_rank=rank,
        metadata=metadata,
    )


# ============================================================
# DENSE RETRIEVAL ADAPTER
# ============================================================

class AsyncDenseSearchAdapter:

    def __init__(
        self,
        search_function: Callable,
        max_concurrency: int = 2,
    ):

        self.search_function = search_function

        self.runner = BoundedSyncRunner(
            max_concurrency=max_concurrency
        )

    async def search(
        self,
        embedding: list[float],
        top_k: int,
    ) -> list[RetrievedChunk]:

        results = await self.runner.run(
            self.search_function,
            embedding,
            top_k,
        )

        return [
            convert_chunk(row, rank)
            for rank, row in enumerate(
                results,
                start=1,
            )
        ]

    async def close(self):

        await self.runner.close()


# ============================================================
# GROQ RERANKING ADAPTER
# ============================================================

class AsyncRerankingAdapter:

    def __init__(
        self,
        reranker,
    ):

        self.reranker = reranker

        self.runner = BoundedSyncRunner(
            max_concurrency=1
        )

    async def rerank(
        self,
        query: str,
        candidates: list[dict],
        top_k: int,
    ) -> dict:

        try:

            result = await self.runner.run(
                self.reranker.rerank,
                query=query,
                candidates=candidates,
                top_k=min(
                    top_k,
                    len(candidates),
                ),
            )

        except APIError as exc:

            logger.warning(
                "reranker_provider_error",
                extra={
                    "error_type": type(exc).__name__,
                    "status_code": getattr(
                        exc,
                        "status_code",
                        None,
                    ),
                },
            )

            raise RerankerUnavailable(
                "Groq request failed"
            ) from exc

        except ValueError as exc:

            raise InvalidRanking(
                "Reranker validation failed"
            ) from exc

        if not isinstance(result, dict):

            raise InvalidRanking(
                "Expected a dictionary response"
            )

        return result

    async def close(self):

        await self.runner.close()