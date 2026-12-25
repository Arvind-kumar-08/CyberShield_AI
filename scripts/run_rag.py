import argparse
import asyncio
import logging

from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv


async def run_pipeline(args):

    load_dotenv(override=False)

    from app.services.generation.generation_schemas import GenerationStatus
    from app.services.rag.rag_schemas import RAGRequest
    from app.services.rag.rag_service import (
        RAGServiceOptions,
        open_rag_service,
    )
    from scripts.search_chunks import load_scope, verify_scope

    request = RAGRequest(
        query=args.query,

        enable_reranking=(
            False if args.no_rerank else None
        ),
    )

    options = RAGServiceOptions(
        published=args.published,
        no_rerank=args.no_rerank,
        retrieval_timeout=args.retrieval_timeout,
        rerank_timeout=args.rerank_timeout,
        cache_embeddings=args.cache_embeddings,
        cache_retrieval=args.cache_retrieval,
        cache_answers=args.cache_answers,
        cache_epoch=args.cache_epoch,
    )

    async with open_rag_service(
        options,
        load_scope=load_scope,
        verify_scope=verify_scope,
        close_shared_resources=True,
    ) as service:
        retrieval_config = service.retrieval_config
        generation_config = service.generation_config
        embedding_cache = service.embedding_cache
        retrieval_cache = service.retrieval_cache
        answer_cache = service.answer_cache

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

            evaluation_trace = await service.run_with_trace(request)

            response = evaluation_trace.response

        else:

            response = await service.run(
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
        import json
        print("Guardrails:", json.dumps(response.diagnostics.guardrails, sort_keys=True))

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

        if service.corpus.published_revision is not None:

            print(
                "Knowledge base revision:",
                service.corpus.published_revision,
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

    from app.services.guardrails.integration import GuardrailRejected
    try:
        successful = asyncio.run(run_pipeline(args))
    except GuardrailRejected as exc:
        import json
        print(json.dumps({"status": "guardrail_rejected", "error_code": exc.code,
                          "stage": exc.stage, "guardrails": exc.diagnostics,
                          "detail": str(exc)}))
        raise SystemExit(2) from None

    if not successful:

        raise SystemExit(1)


if __name__ == "__main__":

    main()
