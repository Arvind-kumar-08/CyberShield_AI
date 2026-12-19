import argparse
import json
import time

from pathlib import Path
from uuid import UUID

from dotenv import load_dotenv
from sqlalchemy import text, bindparam
from sqlmodel import Session

from app.core.config import settings
from app.db.database import engine

from app.services.embeddings.gemini_embedder import (
    GeminiEmbedder,
    MODEL,
    FORMAT_VERSION,
)

from app.services.retrieval.retriever import (
    Retriever,
)

from app.services.retrieval.rank_fusion import (
    reciprocal_rank_fusion,
)


REPORT_PATH = Path(
    "data/evaluation/ingestion/ingestion_report.json"
)


def load_scope():

    report = json.loads(
        REPORT_PATH.read_text(encoding="utf-8")
    )

    if report["status"] != "complete":
        raise RuntimeError("Ingestion is incomplete")

    documents = report["documents"]

    if not documents:
        raise RuntimeError("Empty ingestion report")

    versions = {}

    for document in documents:
        version_id = UUID(document["version_id"])

        if version_id in versions:
            raise RuntimeError("Duplicate version ID")

        versions[version_id] = (
            document["source_sha256"],
            document["verified_chunks"],
        )

    total = sum(
        count for _, count in versions.values()
    )

    if total != report["total_verified_chunks"]:
        raise RuntimeError(
            "Ingestion report count mismatch"
        )

    return versions


def verify_scope(session, expected):

    statement = text("""
        SELECT
            dv.id AS version_id,
            dv.content_hash,
            COUNT(dc.id) AS total_chunks,
            COUNT(dc.id) FILTER (
                WHERE dc.embedding IS NOT NULL
                  AND dc.embedding_model = :model
                  AND dc.metadata #>>
                      '{embedding,input_format}'
                      = :input_format
            ) AS compatible_chunks
        FROM document_versions dv
        JOIN documents d
            ON dv.document_id = d.id
        JOIN knowledge_sources ks
            ON d.source_id = ks.id
        LEFT JOIN document_chunks dc
            ON dc.version_id = dv.id
        WHERE dv.id IN :version_ids
          AND dv.status = 'ready'
          AND dv.is_current = false
          AND d.is_active = true
          AND ks.is_active = true
        GROUP BY dv.id, dv.content_hash
    """).bindparams(
        bindparam("version_ids", expanding=True)
    )

    rows = session.execute(
        statement,
        {
            "version_ids": list(expected),
            "model": MODEL,
            "input_format": FORMAT_VERSION,
        },
    ).mappings().all()

    if len(rows) != len(expected):
        raise RuntimeError(
            "Some staged versions are unavailable"
        )

    for row in rows:

        expected_hash, expected_count = expected[
            UUID(str(row["version_id"]))
        ]

        if (
            row["content_hash"] != expected_hash
            or row["total_chunks"] != expected_count
            or row["compatible_chunks"] != expected_count
        ):
            raise RuntimeError(
                "Staged corpus does not match "
                "the ingestion report"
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