import argparse
import asyncio
import json
import logging

from contextlib import ExitStack

from dotenv import load_dotenv
from sqlalchemy import text
from sqlmodel import Session

from app.services.retrieval.retrieval_config import (
    RetrievalConfig,
)

from app.services.retrieval.retrieval_schemas import (
    RetrievalRequest,
)

from app.services.retrieval.retrieval_orchestrator import (
    RetrievalOrchestrator,
)

from app.services.retrieval.retrieval_adapters import (
    AsyncEmbeddingAdapter,
    AsyncDenseSearchAdapter,
    AsyncRerankingAdapter,
)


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

    from app.services.retrieval.groq_reranker import (
        GroqReranker,
    )

    from scripts.search_chunks import (
        load_scope,
        verify_scope,
    )

    # --------------------------------------------------------
    # Prevent staged retrieval in production.
    # --------------------------------------------------------

    if settings.APP_ENV == "production":

        raise RuntimeError(
            "Staged retrieval is for local evaluation only"
        )

    config = RetrievalConfig(
        candidate_k=10,
        final_top_k=5,
        embedding_model=MODEL,
        embedding_dimension=DIMENSION,
        enable_reranking=not args.no_rerank,
        reranking_timeout_seconds=args.rerank_timeout,
    )

    scope = load_scope()

    # --------------------------------------------------------
    # Synchronous dense search operation
    # --------------------------------------------------------

    def dense_search(
        embedding: list[float],
        top_k: int,
    ) -> list[dict]:

        # Session created in the same worker
        # thread that uses it.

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

    # --------------------------------------------------------
    # Initialize and own external clients
    # --------------------------------------------------------

    with ExitStack() as resources:

        resources.callback(engine.dispose)

        embedder = GeminiEmbedder()

        resources.callback(embedder.close)

        embedding_adapter = (
            AsyncEmbeddingAdapter(embedder)
        )

        dense_adapter = AsyncDenseSearchAdapter(
            search_function=dense_search,
        )

        reranking_adapter = None

        try:

            if config.enable_reranking:

                reranker = GroqReranker(
                    model_name=config.reranker_model,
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

                reranking_adapter = (
                    AsyncRerankingAdapter(
                        reranker
                    )
                )

            # ------------------------------------------------
            # Dependency injection
            # ------------------------------------------------

            orchestrator = RetrievalOrchestrator(
                embed_query=(
                    embedding_adapter.embed_query
                ),
                dense_search=dense_adapter.search,
                rerank=(
                    reranking_adapter.rerank
                    if reranking_adapter is not None
                    else None
                ),
                config=config,
            )

            request = RetrievalRequest(
                query=args.query,
            )

            # ------------------------------------------------
            # Execute retrieval
            # ------------------------------------------------

            result = await orchestrator.retrieve(
                request
            )

            print("\n" + "=" * 70)
            print("RETRIEVAL PIPELINE RESULT")
            print("=" * 70)

            print(
                result.model_dump_json(
                    indent=2
                )
            )

            print("\n" + "=" * 70)
            print("RETRIEVAL SUMMARY")
            print("=" * 70)

            print(
                "Request ID:",
                result.request_id,
            )

            print(
                "Strategy:",
                result.strategy.value,
            )

            print(
                "Candidates:",
                result.diagnostics.candidate_count,
            )

            print(
                "Final chunks:",
                result.diagnostics.final_chunk_count,
            )

            print(
                "Reranking applied:",
                result.diagnostics.reranking_applied,
            )

            print(
                "Fallback:",
                result.diagnostics.fallback_reason,
            )

            print(
                "Total latency:",
                round(
                    result.diagnostics.total_latency_ms,
                    2,
                ),
                "ms",
            )

            print("\nRetrieved sources:")

            for chunk in result.chunks:

                print(
                    f"Rank {chunk.final_rank}: "
                    f"{chunk.document_title} | "
                    f"Pages {chunk.page_start}"
                    f"-{chunk.page_end}"
                )

        finally:

            # Wait for outstanding synchronous work
            # before closing clients and database engine.

            adapters = [
                embedding_adapter,
                dense_adapter,
            ]

            if reranking_adapter is not None:

                adapters.append(
                    reranking_adapter
                )

            await asyncio.gather(
                *[
                    adapter.close()
                    for adapter in adapters
                ]
            )


def main():

    logging.basicConfig(
        level=logging.INFO,
        format=(
            "%(asctime)s | "
            "%(levelname)s | "
            "%(name)s | "
            "%(message)s"
        ),
    )

    parser = argparse.ArgumentParser(
        description="Test retrieval orchestrator"
    )

    parser.add_argument(
        "--query",
        required=True,
    )

    parser.add_argument(
        "--no-rerank",
        action="store_true",
    )

    parser.add_argument(
        "--rerank-timeout",
        type=float,
        default=10.0,
    )

    args = parser.parse_args()

    asyncio.run(
        run_pipeline(args)
    )


if __name__ == "__main__":

    main()