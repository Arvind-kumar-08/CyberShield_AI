import argparse
import asyncio
import logging

from contextlib import AsyncExitStack
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import text
from sqlmodel import Session


async def run_pipeline(args):

    load_dotenv(override=False)

    from app.core.config import settings
    from app.db.database import engine

    from app.services.embeddings.gemini_embedder import (
        GeminiEmbedder,
        MODEL,
        DIMENSION,
    )

    from app.services.retrieval.retriever import (
        Retriever,
    )

    from app.services.retrieval.published_corpus import (
        search_published,
    )

    from app.services.retrieval.groq_reranker import (
        GroqReranker,
    )

    from app.services.retrieval.retrieval_config import (
        RetrievalConfig,
    )

    from app.services.retrieval.retrieval_orchestrator import (
        RetrievalOrchestrator,
    )

    from app.services.retrieval.retrieval_adapters import (
        AsyncEmbeddingAdapter,
        AsyncDenseSearchAdapter,
        AsyncRerankingAdapter,
    )

    from app.services.generation.generation_config import (
        GenerationConfig,
        ProviderName,
    )

    from app.services.generation.generation_schemas import (
        GenerationStatus,
    )

    from app.services.generation.providers.groq_provider import (
        GroqProvider,
    )

    from app.services.generation.providers.gemini_provider import (
        GeminiProvider,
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

    from app.services.rag.rag_schemas import (
        RAGRequest,
    )

    from scripts.search_chunks import (
        load_scope,
        verify_scope,
    )

    # -----------------------------------------------------
    # Stage 1: Environment protection
    # -----------------------------------------------------

    if str(settings.APP_ENV).lower() in (
        "production",
        "prod",
    ):

        raise RuntimeError(
            "This CLI is for local use only"
        )

    request = RAGRequest(
        query=args.query,

        enable_reranking=(
            False if args.no_rerank else None
        ),
    )

    # -----------------------------------------------------
    # Stage 2: Configuration
    # -----------------------------------------------------

    retrieval_overrides = {}
    if args.retrieval_timeout is not None:
        retrieval_overrides["retrieval_timeout_seconds"] = args.retrieval_timeout

    retrieval_config = RetrievalConfig(

        candidate_k=10,

        final_top_k=5,

        embedding_model=MODEL,

        embedding_dimension=DIMENSION,

        enable_reranking=not args.no_rerank,

        reranking_timeout_seconds=args.rerank_timeout,
        **retrieval_overrides,
    )

    generation_config = GenerationConfig()

    # -----------------------------------------------------
    # Stage 3: Select corpus mode
    # -----------------------------------------------------

    scope = (
        {}
        if args.published
        else load_scope()
    )

    published_revision = None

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
                verify_scope(session, scope)

    # -----------------------------------------------------
    # Stage 4: Synchronous PostgreSQL retrieval
    # -----------------------------------------------------

    def dense_search(
        embedding: list[float],
        top_k: int,
    ) -> list[dict]:

        nonlocal scope
        nonlocal published_revision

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

                if args.published:

                    result = search_published(
                        session=session,
                        query_embedding=embedding,
                        top_k=top_k,
                    )

                    scope = result.corpus.versions

                    published_revision = (
                        result.corpus.revision
                    )

                    return result.chunks

                verify_scope(
                    session,
                    scope,
                )

                retriever = Retriever(

                    session=session,

                    version_ids=list(scope),
                )

                return retriever.dense_search(

                    embedding,

                    top_k=top_k,
                )

    # -----------------------------------------------------
    # Stage 5: Resource lifecycle management
    # -----------------------------------------------------

    async with AsyncExitStack() as resources:

        resources.callback(
            engine.dispose
        )

        # -------------------------------------------------
        # Initialize embedding client
        # -------------------------------------------------

        embedder = GeminiEmbedder()

        resources.callback(
            embedder.close
        )

        # Redis is opt-in for trusted public knowledge queries.
        # Keep the default evaluation path uncached.

        embedding_cache = None

        retrieval_cache = None

        answer_cache = None

        if args.cache_embeddings or args.cache_retrieval or args.cache_answers:

            from app.db.redis import (
                get_redis,
                close_redis,
            )

            redis_client = get_redis()

            resources.callback(close_redis)

        if args.cache_embeddings:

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

            reranker = GroqReranker(

                model_name=(
                    retrieval_config.reranker_model
                ),
            )

            close_reranker = getattr(
                reranker,
                "close",
                None,
            )

            if callable(close_reranker):

                resources.callback(
                    close_reranker
                )

            else:

                client = getattr(
                    reranker,
                    "client",
                    None,
                )

                if callable(
                    getattr(client, "close", None)
                ):

                    resources.callback(
                        client.close
                    )

            reranking_adapter = AsyncRerankingAdapter(
                reranker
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

        if args.cache_retrieval:
            from app.services.cache.retrieval_cache import CachedRetriever

            retrieval_cache = CachedRetriever(
                retriever=retrieval_orchestrator,
                cache=redis_client,
                key_prefix=settings.REDIS_KEY_PREFIX,
                scope=scope,
                verify_snapshot=verify_cached_snapshot,
                ttl_seconds=min(settings.CACHE_TTL, 900),
                epoch=args.cache_epoch,
            )
            retrieval_orchestrator = retrieval_cache

        # -------------------------------------------------
        # Stage 7: Initialize generation providers
        # -------------------------------------------------

        providers = {}

        for route in generation_config.get_routes():

            if route.provider in providers:

                continue

            if route.provider == ProviderName.GROQ:

                provider = GroqProvider()

            elif route.provider == ProviderName.GEMINI:

                provider = GeminiProvider()

            else:

                raise RuntimeError(
                    "Unsupported generation provider"
                )

            providers[route.provider] = provider

            resources.push_async_callback(
                provider.aclose
            )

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

        if args.cache_answers:
            from app.services.cache.answer_cache import CachedAnswerGenerator

            answer_cache = CachedAnswerGenerator(
                generator=llm_orchestrator,
                cache=redis_client,
                key_prefix=settings.REDIS_KEY_PREFIX,
                scope=scope,
                ttl_seconds=min(settings.CACHE_TTL, 600),
                epoch=args.cache_epoch,
            )
            llm_orchestrator = answer_cache

        # -------------------------------------------------
        # Stage 10: Central RAG Pipeline
        # -------------------------------------------------

        pipeline = RAGPipeline(

            retrieval_orchestrator=(
                retrieval_orchestrator
            ),

            context_builder=context_builder,

            llm_orchestrator=llm_orchestrator,
        )

        print("\n" + "=" * 70)

        print("CYBERSHIELD AI — LIVE RAG PIPELINE")

        print("=" * 70)

        print(
            f"Question: {request.query}"
        )

        print(
            "Corpus mode:",
            "published"
            if args.published
            else "evaluation_snapshot",
        )

        print(
            f"Reranking enabled: "
            f"{retrieval_config.enable_reranking}"
        )

        print(
            "Embedding cache enabled:",
            args.cache_embeddings,
        )

        print(
            "Dense retrieval timeout:",
            f"{retrieval_config.retrieval_timeout_seconds} seconds",
        )
        print("Retrieval cache enabled:", args.cache_retrieval)
        print("Answer cache enabled:", args.cache_answers)

        print(
            f"Evaluation trace enabled: "
            f"{args.save_trace}"
        )

        print("\nGeneration routes:")

        for index, route in enumerate(
            generation_config.get_routes()
        ):

            print(
                f"{index}: "
                f"{route.provider.value} | {route.model}"
            )

        # -------------------------------------------------
        # Stage 11: Execute complete RAG pipeline
        # -------------------------------------------------

        evaluation_trace = None

        if args.save_trace:

            evaluation_trace = (
                await pipeline.run_with_trace(
                    request
                )
            )

            evaluation_trace.corpus_scope = {

                str(version_id): metadata

                for version_id, metadata in scope.items()
            }

            response = evaluation_trace.response

        else:

            response = await pipeline.run(
                request
            )

        # -------------------------------------------------
        # Stage 12: Print final answer
        # -------------------------------------------------

        print("\n" + "=" * 70)

        print("GENERATED ANSWER")

        print("=" * 70)

        print(
            f"\nRequest ID: {response.request_id}"
        )

        print(
            f"Status: {response.status.value}"
        )

        print(
            f"Provider: {response.generation.provider}"
        )

        print(
            f"Model: {response.generation.model}"
        )

        print("\nAnswer:\n")

        print(
            response.answer
            or "No answer generated"
        )

        # -------------------------------------------------
        # Stage 13: Print source references
        # -------------------------------------------------

        print("\n" + "=" * 70)

        print("CITED SOURCES")

        print("=" * 70)

        if not response.sources:

            print("No sources cited.")

        for source in response.sources:

            print(
                f"\n[{source.citation_id}]"
            )

            print(
                f"Document: {source.document_title}"
            )

            print(
                f"Section: {source.section_title}"
            )

            print(
                f"Pages: {source.page_numbers}"
            )

            print(
                f"Source URL: {source.source_url}"
            )

        # -------------------------------------------------
        # Stage 14: Performance metrics
        # -------------------------------------------------

        diagnostics = response.diagnostics

        print("\n" + "=" * 70)

        print("PERFORMANCE SUMMARY")

        print("=" * 70)

        if published_revision is not None:

            print(
                "Knowledge base revision:",
                published_revision,
            )

        print(
            f"Retrieval: "
            f"{diagnostics.retrieval_latency_ms:.2f} ms"
        )

        print(
            f"Context assembly: "
            f"{diagnostics.context_latency_ms:.2f} ms"
        )

        print(
            f"Generation: "
            f"{diagnostics.generation_latency_ms:.2f} ms"
        )

        print(
            f"Total pipeline: "
            f"{diagnostics.total_latency_ms:.2f} ms"
        )

        print(
            f"Retrieved chunks: "
            f"{diagnostics.retrieved_chunk_count}"
        )

        print(
            f"Context passages: "
            f"{diagnostics.context_passage_count}"
        )

        print(
            f"Cited sources: "
            f"{diagnostics.cited_source_count}"
        )

        print(
            f"Retrieval strategy: "
            f"{diagnostics.retrieval_strategy}"
        )

        print(
            f"Generation fallback used: "
            f"{response.generation.diagnostics.fallback_used}"
        )

        if embedding_cache is not None:

            stats = embedding_cache.stats

            print("\nEMBEDDING CACHE")

            print(f"Hits: {stats.hits}")
            print(f"Misses: {stats.misses}")
            print(f"Read errors: {stats.read_errors}")
            print(f"Write errors: {stats.write_errors}")
            print(f"Invalid entries: {stats.invalid_entries}")
            print(
                f"TTL: "
                f"{embedding_cache.ttl_seconds} seconds"
            )

        if retrieval_cache is not None:
            stats = retrieval_cache.stats
            print("\nRETRIEVAL CACHE")
            print(f"Hits: {stats.hits}")
            print(f"Misses: {stats.misses}")
            print(f"Read errors: {stats.read_errors}")
            print(f"Write errors: {stats.write_errors}")
            print(f"Invalid entries: {stats.invalid_entries}")
            print(f"Writes: {stats.writes}")
            print(f"Skipped writes: {stats.skipped_writes}")
            print(f"TTL: {retrieval_cache.ttl_seconds} seconds")
            print(
                "Lookup latency: "
                f"{diagnostics.retrieval_diagnostics.get('cache_lookup_ms', 0):.2f} ms"
            )
            print(
                "Reranker tokens this request:",
                diagnostics.retrieval_diagnostics.get("input_tokens", 0),
                "+",
                diagnostics.retrieval_diagnostics.get("output_tokens", 0),
            )

        if answer_cache is not None:
            stats = answer_cache.stats
            generation_diagnostics = response.generation.diagnostics
            print("\nANSWER CACHE")
            print(f"Hits: {stats.hits}")
            print(f"Misses: {stats.misses}")
            print(f"Read errors: {stats.read_errors}")
            print(f"Write errors: {stats.write_errors}")
            print(f"Invalid entries: {stats.invalid_entries}")
            print(f"Writes: {stats.writes}")
            print(f"Skipped writes: {stats.skipped_writes}")
            print(f"TTL: {answer_cache.ttl_seconds} seconds")
            print(
                "Lookup latency: "
                f"{generation_diagnostics.cache_lookup_ms:.2f} ms"
            )
            print(f"Cache hit: {generation_diagnostics.cache_hit}")
            print(
                "Generation provider attempts:",
                len(generation_diagnostics.attempts),
            )
            if generation_diagnostics.cache_hit:
                print("Generation tokens this request: 0 + 0")

        # -------------------------------------------------
        # Stage 15: Print generation attempts
        # -------------------------------------------------

        print("\n" + "=" * 70)

        print("GENERATION ATTEMPTS")

        print("=" * 70)

        if response.generation.diagnostics.cache_hit:
            print("No provider calls — answer served from cache.")

        for attempt in (
            response.generation.diagnostics.attempts
        ):

            print(
                f"\nModel: {attempt.model}"
            )

            print(
                f"Status: {attempt.status.value}"
            )

            print(
                f"Latency: {attempt.latency_ms:.2f} ms"
            )

            print(
                f"Error: {attempt.error_code}"
            )

            print(
                f"Input tokens: {attempt.usage.input_tokens}"
            )

            print(
                f"Output tokens: {attempt.usage.output_tokens}"
            )

        # -------------------------------------------------
        # Generate shared timestamp for report and trace
        # -------------------------------------------------

        timestamp = datetime.now(
            timezone.utc
        ).strftime(
            "%Y%m%d_%H%M%S_%f"
        )

        # -------------------------------------------------
        # Stage 16: Optional report generation
        # -------------------------------------------------

        if args.save_report:

            output_dir = Path(
                "data/evaluation/rag/results"
            )

            output_dir.mkdir(

                parents=True,

                exist_ok=True,
            )

            output_path = output_dir / (
                f"rag_{timestamp}.json"
            )

            output_path.write_text(

                response.model_dump_json(
                    indent=2
                ),

                encoding="utf-8",
            )

            print(
                f"\nReport saved: {output_path}"
            )

        # -------------------------------------------------
        # Stage 17: Optional evaluation trace generation
        # -------------------------------------------------

        if evaluation_trace is not None:

            if args.trace_output is not None:

                trace_path = args.trace_output.resolve()

            else:

                trace_dir = Path(
                    "data/evaluation/rag/traces"
                )

                trace_path = trace_dir / (
                    f"trace_{timestamp}.json"
                )

            trace_path.parent.mkdir(
                parents=True,
                exist_ok=True,
            )

            trace_path.write_text(

                evaluation_trace.model_dump_json(
                    indent=2
                ),

                encoding="utf-8",
            )

            print("\n" + "=" * 70)

            print("EVALUATION TRACE")

            print("=" * 70)

            print(
                f"Evaluation trace saved: {trace_path}"
            )

            print(
                f"Trace schema version: "
                f"{evaluation_trace.schema_version}"
            )

            print(
                f"Request ID: "
                f"{evaluation_trace.response.request_id}"
            )

            print(
                f"Captured context passages: "
                f"{len(evaluation_trace.context.passages)}"
            )

            print(
                f"Captured source mappings: "
                f"{len(evaluation_trace.context.sources)}"
            )

            print(
                f"Corpus versions: "
                f"{len(evaluation_trace.corpus_scope)}"
            )

            print(
                f"Answer status: "
                f"{evaluation_trace.response.status.value}"
            )

            print(
                f"Output file size: "
                f"{trace_path.stat().st_size} bytes"
            )

        # -------------------------------------------------
        # Final execution status
        # -------------------------------------------------

        return (
            response.status
            != GenerationStatus.FAILED
        )


def main():

    logging.basicConfig(

        level=logging.WARNING,

        format=(
            "%(asctime)s | "
            "%(levelname)s | "
            "%(name)s | "
            "%(message)s"
        ),
    )

    parser = argparse.ArgumentParser(

        description="Run CyberShield AI RAG pipeline"
    )

    parser.add_argument(

        "--query",

        required=True,

        help="Question to answer using the knowledge base",
    )

    parser.add_argument(

        "--no-rerank",

        action="store_true",

        help="Disable LLM-based reranking",
    )

    parser.add_argument(
        "--retrieval-timeout",
        type=float,
        default=None,
        help="Override the dense retrieval deadline in seconds (local CLI only)",
    )

    parser.add_argument(

        "--rerank-timeout",

        type=float,

        default=10.0,

        help="Reranking timeout in seconds",
    )

    parser.add_argument(

        "--save-report",

        action="store_true",

        help="Save the generated RAG response as JSON",
    )

    parser.add_argument(

        "--save-trace",

        action="store_true",

        help=(
            "Save retrieved chunks, exact context "
            "and generated response for local evaluation"
        ),
    )
    parser.add_argument(
        "--trace-output",
        type=Path,
        default=None,
        help="Custom output path for the evaluation trace",
    )

    parser.add_argument(
        "--published",
        action="store_true",
        help=(
            "Retrieve from current published "
            "knowledge base versions"
        ),
    )

    parser.add_argument(
        "--cache-embeddings",
        action="store_true",
        help=(
            "Enable Redis embedding cache for "
            "public, non-sensitive queries only"
        ),
    )

    parser.add_argument(
        "--cache-retrieval",
        action="store_true",
        help="Cache final ranked chunks for public local snapshot queries",
    )

    parser.add_argument(
        "--cache-answers",
        action="store_true",
        help="Cache successful cited primary answers for public snapshot queries",
    )

    parser.add_argument(
        "--cache-epoch",
        default="1",
        help="Change this value whenever the staged corpus is edited in place",
    )

    args = parser.parse_args()

    if args.retrieval_timeout is not None and not 0 < args.retrieval_timeout <= 120:
        parser.error("--retrieval-timeout must be greater than 0 and at most 120 seconds")

    if (args.cache_retrieval or args.cache_answers) and args.published:
        parser.error("Retrieval and answer caches are supported only for evaluation snapshots")

    if args.trace_output is not None:
        args.save_trace = True

    successful = asyncio.run(
        run_pipeline(args)
    )

    if not successful:

        raise SystemExit(1)


if __name__ == "__main__":

    main()
