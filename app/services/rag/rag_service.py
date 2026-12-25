"""Request-scoped composition of the local CyberShield RAG pipeline.

Owns adapters and diagnostics per request, borrowing provider clients
from the application or owning them for a CLI invocation.
"""

from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any, Callable, AsyncIterator
from uuid import UUID

from sqlalchemy import text
from sqlmodel import Session

from app.services.rag.rag_schemas import RAGRequest, RAGResponse
from app.services.rag.rag_resources import (
    RAGResources, build_retrieval_config, finish_cleanup, open_rag_resources,
)


CorpusScope = dict[UUID, tuple[str, int]]


@dataclass(frozen=True, slots=True)
class RAGServiceOptions:
    published: bool = False
    no_rerank: bool = False
    retrieval_timeout: float | None = None
    rerank_timeout: float = 10.0
    cache_embeddings: bool = False
    cache_retrieval: bool = False
    cache_answers: bool = False
    cache_epoch: str = "1"

    def __post_init__(self):
        if self.retrieval_timeout is not None and not (
            0 < self.retrieval_timeout <= 120
        ):
            raise ValueError("Invalid retrieval timeout")
        if self.published and (self.cache_retrieval or self.cache_answers):
            raise ValueError(
                "Retrieval and answer caches require an evaluation snapshot"
            )
        if not self.cache_epoch.strip():
            raise ValueError("Cache epoch cannot be empty")


@dataclass(slots=True)
class CorpusState:
    scope: CorpusScope
    published_revision: int | None = None


@dataclass(slots=True)
class RAGService:
    pipeline: Any
    retrieval_config: Any
    generation_config: Any
    corpus: CorpusState
    embedding_cache: Any = None
    retrieval_cache: Any = None
    answer_cache: Any = None

    async def run(self, request: RAGRequest) -> RAGResponse:
        return await self.pipeline.run(request)

    async def run_with_trace(self, request: RAGRequest):
        trace = await self.pipeline.run_with_trace(request)
        trace.corpus_scope = {
            str(version_id): metadata
            for version_id, metadata in self.corpus.scope.items()
        }
        return trace


@asynccontextmanager
async def open_rag_service(
    options: RAGServiceOptions,
    *,
    load_scope: Callable[[], CorpusScope],
    verify_scope: Callable[[Session, CorpusScope], None],
    close_shared_resources: bool = False,
    shared_resources: RAGResources | None = None,
    lease_timeout_seconds: float = 30.0,
) -> AsyncIterator[RAGService]:
    """Build one isolated pipeline context, with deterministic cleanup."""
    from app.core.config import settings
    from app.db.database import engine

    from app.services.retrieval.retriever import (
        Retriever,
    )

    from app.services.retrieval.published_corpus import (
        search_published,
    )

    from app.services.retrieval.retrieval_orchestrator import (
        RetrievalOrchestrator,
    )

    from app.services.retrieval.retrieval_adapters import (
        AsyncEmbeddingAdapter,
        AsyncDenseSearchAdapter,
        AsyncRerankingAdapter,
    )

    from app.services.generation.context_builder import (
        ContextBuilder,
    )

    from app.services.generation.llm_orchestrator import (
        LLMOrchestrator,
    )

    from app.services.rag.rag_pipeline import (
        RAGPipeline,
    )

    # -----------------------------------------------------
    # Stage 1: Environment protection
    # -----------------------------------------------------

    if str(settings.APP_ENV).lower() in (
        "production",
        "prod",
    ):

        raise RuntimeError(
            "Evaluation RAG service is for local use only"
        )

    # -----------------------------------------------------
    # Stage 2: Configuration
    # -----------------------------------------------------

    if shared_resources is not None and close_shared_resources:
        raise ValueError("Borrowed resources must not close shared pools")

    retrieval_config = build_retrieval_config(options)

    # -----------------------------------------------------
    # Stage 3: Select corpus mode
    # -----------------------------------------------------

    scope = (
        {}
        if options.published
        else dict(load_scope())
    )

    corpus = CorpusState(scope=scope)

    def verify_cached_snapshot():
        with Session(engine) as session:
            with session.begin():
                session.execute(text("""
                    SET TRANSACTION
                    ISOLATION LEVEL REPEATABLE READ,
                    READ ONLY
                """))
                session.execute(
                    text("SELECT set_config('statement_timeout', :timeout, true)"),
                    {"timeout": "4000ms"},
                )
                verify_scope(session, corpus.scope)

    # -----------------------------------------------------
    # Stage 4: Synchronous PostgreSQL retrieval
    # -----------------------------------------------------

    def dense_search(
        embedding: list[float],
        top_k: int,
    ) -> list[dict]:

        with Session(engine) as session:

            with session.begin():

                session.execute(text("""
                    SET TRANSACTION
                    ISOLATION LEVEL REPEATABLE READ,
                    READ ONLY
                """))

                session.execute(
                    text("""
                        SELECT set_config(
                            'statement_timeout',
                            :timeout,
                            true
                        )
                    """),
                    {
                        "timeout": "4000ms",
                    },
                )

                if options.published:

                    result = search_published(
                        session=session,
                        query_embedding=embedding,
                        top_k=top_k,
                    )

                    corpus.scope = result.corpus.versions

                    corpus.published_revision = (
                        result.corpus.revision
                    )

                    return result.chunks

                verify_scope(
                    session,
                    corpus.scope,
                )

                retriever = Retriever(

                    session=session,

                    version_ids=list(corpus.scope),
                )

                return retriever.dense_search(

                    embedding,

                    top_k=top_k,
                )

    # -----------------------------------------------------
    # Stage 5: Resource lifecycle management
    # -----------------------------------------------------

    # The outer stack owns the lease (and CLI-only pools). Inner
    # callbacks drain request adapters before releasing the lease.
    async with AsyncExitStack() as owner_stack:
        if close_shared_resources:
            owner_stack.callback(engine.dispose)
            if options.cache_embeddings or options.cache_retrieval or options.cache_answers:
                from app.db.redis import close_redis
                owner_stack.callback(close_redis)

        owner = shared_resources
        if owner is None:
            owner = await owner_stack.enter_async_context(
                open_rag_resources(retrieval_config)
            )
        await owner_stack.enter_async_context(
            owner.lease(lease_timeout_seconds)
        )
        if retrieval_config.enable_reranking and (
            owner.reranker is None
            or owner.reranker_model != retrieval_config.reranker_model
        ):
            raise RuntimeError("Shared reranker configuration mismatch")

        generation_config = owner.generation_config.model_copy(deep=True)
        embedder = owner.embedder

        resources = AsyncExitStack()
        try:
            # Redis is opt-in for trusted public knowledge queries.
            # Keep the default evaluation path uncached.

            embedding_cache = None

            retrieval_cache = None

            answer_cache = None

            if options.cache_embeddings or options.cache_retrieval or options.cache_answers:

                from app.db.redis import (
                    get_redis,
                )

                redis_client = get_redis()


            if options.cache_embeddings:

                from app.services.cache.embedding_cache import (
                    CachedQueryEmbedder,
                )

                embedding_cache = CachedQueryEmbedder(
                    embedder=embedder,
                    cache=redis_client,
                    key_prefix=settings.REDIS_KEY_PREFIX,
                    ttl_seconds=settings.CACHE_TTL,
                )

            embedding_adapter = AsyncEmbeddingAdapter(
                embedding_cache
                if embedding_cache is not None
                else embedder
            )

            resources.push_async_callback(
                embedding_adapter.close
            )

            # -------------------------------------------------
            # Initialize dense retrieval adapter
            # -------------------------------------------------

            dense_adapter = AsyncDenseSearchAdapter(

                search_function=dense_search,
            )

            resources.push_async_callback(
                dense_adapter.close
            )

            # -------------------------------------------------
            # Initialize optional reranker
            # -------------------------------------------------

            reranking_adapter = None

            if retrieval_config.enable_reranking:

                reranking_adapter = AsyncRerankingAdapter(
                    owner.reranker
                )

                resources.push_async_callback(
                    reranking_adapter.close
                )

            # -------------------------------------------------
            # Stage 6: Retrieval Orchestrator
            # -------------------------------------------------

            retrieval_orchestrator = RetrievalOrchestrator(

                embed_query=(
                    embedding_adapter.embed_query
                ),

                dense_search=(
                    dense_adapter.search
                ),

                rerank=(
                    reranking_adapter.rerank
                    if reranking_adapter is not None
                    else None
                ),

                config=retrieval_config,
            )

            if options.cache_retrieval:
                from app.services.cache.retrieval_cache import CachedRetriever

                retrieval_cache = CachedRetriever(
                    retriever=retrieval_orchestrator,
                    cache=redis_client,
                    key_prefix=settings.REDIS_KEY_PREFIX,
                    scope=corpus.scope,
                    verify_snapshot=verify_cached_snapshot,
                    ttl_seconds=min(settings.CACHE_TTL, 900),
                    epoch=options.cache_epoch,
                )
                retrieval_orchestrator = retrieval_cache

            # -------------------------------------------------
            # Stage 7: Initialize generation providers
            # -------------------------------------------------

            providers = dict(owner.providers)

            # -------------------------------------------------
            # Stage 8: Context Builder
            # -------------------------------------------------

            context_builder = ContextBuilder()

            # -------------------------------------------------
            # Stage 9: LLM Orchestrator
            # -------------------------------------------------

            llm_orchestrator = LLMOrchestrator(

                config=generation_config,

                providers=providers,
            )

            if options.cache_answers:
                from app.services.cache.answer_cache import CachedAnswerGenerator

                answer_cache = CachedAnswerGenerator(
                    generator=llm_orchestrator,
                    cache=redis_client,
                    key_prefix=settings.REDIS_KEY_PREFIX,
                    scope=corpus.scope,
                    ttl_seconds=min(settings.CACHE_TTL, 600),
                    epoch=options.cache_epoch,
                )
                llm_orchestrator = answer_cache

            # -------------------------------------------------
            # Stage 10: Central RAG Pipeline
            # -------------------------------------------------

            from app.services.query_rewriting.query_rewriter import (
                QueryRewriter, RewriteSettings, open_query_rewriter,
            )

            rewrite_config = RewriteSettings()
            query_rewriter = None
            if rewrite_config.mode != "off":
                try:
                    query_rewriter = await resources.enter_async_context(
                        open_query_rewriter(rewrite_config)
                    )
                except Exception:
                    # Provider setup failure: preserve normal retrieval; no
                    # credentials or provider error details in the logs.
                    query_rewriter = QueryRewriter(rewrite_config)

            if getattr(owner, "guardrails", None) is None:
                raise RuntimeError("RAG guardrails are not initialized")
            pipeline = RAGPipeline(
                guardrails=owner.guardrails,
                answer_cache_enabled=answer_cache is not None,

                query_rewriter=query_rewriter,

                retrieval_orchestrator=(
                    retrieval_orchestrator
                ),

                context_builder=context_builder,

                llm_orchestrator=llm_orchestrator,
            )

            yield RAGService(
                pipeline=pipeline,
                retrieval_config=retrieval_config,
                generation_config=generation_config,
                corpus=corpus,
                embedding_cache=embedding_cache,
                retrieval_cache=retrieval_cache,
                answer_cache=answer_cache,
            )
        finally:
            await finish_cleanup(resources.aclose())
