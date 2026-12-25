"""Application-owned clients; request-local orchestration borrows a lease."""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Awaitable


class RAGResourceBusy(RuntimeError):
    """A request could not acquire the single pipeline slot in time."""


class RAGResourcesClosed(RuntimeError):
    """The resource owner is shutting down or has closed."""


async def finish_cleanup(awaitable: Awaitable[Any]) -> Any:
    """Drain cleanup even when its caller receives cancellation again.

    Do not release a lease while a shielded synchronous worker is active.
    """
    task = asyncio.ensure_future(awaitable)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


@dataclass(slots=True)
class RAGResources:
    embedder: Any
    reranker: Any
    reranker_model: str | None
    generation_config: Any
    providers: dict
    guardrails: Any = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    _closing: bool = field(default=False, init=False)

    @property
    def is_accepting(self) -> bool:
        """Local lifecycle state; an occupied lease is still available."""
        return not self._closing

    @asynccontextmanager
    async def lease(self, timeout_seconds: float = 30.0):
        if timeout_seconds <= 0:
            raise ValueError("Lease timeout must be positive")
        if self._closing:
            raise RAGResourcesClosed("RAG resources are closing")
        try:
            async with asyncio.timeout(timeout_seconds):
                await self._lock.acquire()
        except TimeoutError as exc:
            raise RAGResourceBusy("RAG pipeline is busy") from exc
        try:
            if self._closing:
                raise RAGResourcesClosed("RAG resources are closing")
            yield self
        finally:
            self._lock.release()

    async def stop_accepting(self):
        self._closing = True
        # Wait until the active service has drained its adapters.
        async with self._lock:
            pass


def build_retrieval_config(options):
    from app.services.embeddings.gemini_embedder import MODEL, DIMENSION
    from app.services.retrieval.retrieval_config import RetrievalConfig
    overrides = {}
    if options.retrieval_timeout is not None:
        overrides["retrieval_timeout_seconds"] = options.retrieval_timeout
    return RetrievalConfig(
        candidate_k=10,
        final_top_k=5,
        embedding_model=MODEL,
        embedding_dimension=DIMENSION,
        enable_reranking=not options.no_rerank,
        reranking_timeout_seconds=options.rerank_timeout,
        **overrides,
    )


@asynccontextmanager
async def open_rag_resources(retrieval_config, generation_config=None):
    """Own clients only; never close the global DB or Redis pools."""
    from app.services.embeddings.gemini_embedder import GeminiEmbedder
    from app.services.retrieval.groq_reranker import GroqReranker
    from app.services.generation.generation_config import (
        GenerationConfig, ProviderName,
    )
    from app.services.generation.providers.groq_provider import GroqProvider
    from app.services.generation.providers.gemini_provider import GeminiProvider

    config = generation_config if generation_config is not None else GenerationConfig()
    stack = AsyncExitStack()
    owner = None
    try:
        embedder = GeminiEmbedder()
        stack.callback(embedder.close)
        reranker = None
        reranker_model = None
        if retrieval_config.enable_reranking:
            reranker_model = retrieval_config.reranker_model
            reranker = GroqReranker(model_name=reranker_model)
            close = getattr(reranker, "close", None)
            if not callable(close):
                close = getattr(getattr(reranker, "client", None), "close", None)
            if callable(close):
                stack.callback(close)

        providers = {}
        for route in config.get_routes():
            if route.provider in providers:
                continue
            if route.provider == ProviderName.GROQ:
                provider = GroqProvider()
            elif route.provider == ProviderName.GEMINI:
                provider = GeminiProvider()
            else:
                raise RuntimeError("Unsupported generation provider")
            stack.push_async_callback(provider.aclose)
            providers[route.provider] = provider

        from app.services.guardrails.integration import build_guardrails

        guardrails = build_guardrails()
        owner = RAGResources(
            embedder=embedder,
            reranker=reranker,
            reranker_model=reranker_model,
            generation_config=config,
            providers=providers,
            guardrails=guardrails,
        )
        yield owner
    finally:
        async def shutdown():
            try:
                if owner is not None:
                    await owner.stop_accepting()
            finally:
                await stack.aclose()

        await finish_cleanup(shutdown())
