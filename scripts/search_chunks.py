import argparse
import time

from dotenv import load_dotenv
from sqlalchemy import text
from sqlmodel import Session

from app.core.config import settings
from app.db.database import engine

from app.services.embeddings.gemini_embedder import (
    GeminiEmbedder,
)

from app.services.retrieval.retriever import (
    Retriever,
)

from app.services.retrieval.rank_fusion import (
    reciprocal_rank_fusion,
)


# Retain these imports for existing benchmark scripts.
from app.services.retrieval.snapshot_corpus import (
    REPORT_PATH,
    load_scope,
    verify_scope,
)


def print_results(name, results):

    print(f"\n{'=' * 65}")
    print(name.upper())
    print("=" * 65)

    if not results:
        print("No results found.")
        return

    for rank, result in enumerate(
        results, start=1
    ):

        score = result.get(
            "rrf_score",
            result.get(
                "dense_score",
                result.get("sparse_score", 0)
            )
        )

        pages = result["chunk_metadata"].get(
            "page_numbers",
            [
                result["page_start"],
                result["page_end"],
            ],
        )

        print(
            f"\nRank: {rank} | Score: {score:.6f}"
        )

        print(
            f"Document: {result['document_title']}"
        )

        print(f"Pages: {pages}")
        print(
            f"Chunk index: {result['chunk_index']}"
        )

        print(
            f"Section: {result['section_title']}"
        )

        print(
            f"Content: {result['content'][:500]}"
        )


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--query",
        required=True,
    )

    parser.add_argument(
        "--mode",
        choices=[
            "dense",
            "sparse",
            "hybrid",
            "all",
        ],
        default="all",
    )

    parser.add_argument(
        "--top-k",
        type=int,
        default=5,
    )

    parser.add_argument(
        "--candidate-k",
        type=int,
        default=20,
    )

    args = parser.parse_args()

    query = args.query.strip()

    if not 1 <= len(query) <= 500:
        parser.error("Query must have 1–500 characters")

    if not 1 <= args.top_k <= args.candidate_k <= 100:
        parser.error("Invalid top-k or candidate-k")

    if settings.APP_ENV == "production":
        raise RuntimeError(
            "Staged retrieval is for local evaluation only"
        )

    load_dotenv(override=False)

    scope = load_scope()
    query_embedding = None

    if args.mode != "sparse":

        embedder = GeminiEmbedder()

        try:
            start = time.perf_counter()

            query_embedding = (
                embedder.embed_query(query)
            )

            print(
                "Query embedding latency: "
                f"{time.perf_counter() - start:.3f}s"
            )

        finally:
            embedder.close()

    try:
        with Session(engine) as session:
            with session.begin():

                session.execute(text("""
                    SET TRANSACTION
                    ISOLATION LEVEL REPEATABLE READ,
                    READ ONLY
                """))

                verify_scope(session, scope)

                retriever = Retriever(
                    session=session,
                    version_ids=list(scope),
                )

                dense = []
                sparse = []

                if args.mode in (
                    "dense", "hybrid", "all"
                ):
                    start = time.perf_counter()

                    dense = retriever.dense_search(
                        query_embedding,
                        top_k=args.candidate_k,
                    )

                    print(
                        "Dense retrieval latency: "
                        f"{time.perf_counter() - start:.4f}s"
                    )

                if args.mode in (
                    "sparse", "hybrid", "all"
                ):
                    start = time.perf_counter()

                    sparse = retriever.sparse_search(
                        query,
                        top_k=args.candidate_k,
                    )

                    print(
                        "Sparse retrieval latency: "
                        f"{time.perf_counter() - start:.4f}s"
                    )

                if args.mode in ("dense", "all"):
                    print_results(
                        "Dense",
                        dense[:args.top_k],
                    )

                if args.mode in ("sparse", "all"):
                    print_results(
                        "Sparse",
                        sparse[:args.top_k],
                    )

                if args.mode in ("hybrid", "all"):

                    start = time.perf_counter()

                    hybrid = reciprocal_rank_fusion(
                        [dense, sparse],
                        k=60,
                        top_k=args.top_k,
                    )

                    print(
                        "Fusion latency: "
                        f"{time.perf_counter() - start:.4f}s"
                    )

                    print_results("Hybrid", hybrid)

    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
