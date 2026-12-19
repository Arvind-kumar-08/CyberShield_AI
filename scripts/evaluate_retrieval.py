import argparse
import csv
import json
import time

from pathlib import Path
from statistics import mean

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

from app.services.retrieval.metrics import (
    evaluate_ranking,
)

from scripts.search_chunks import (
    load_scope,
    verify_scope,
)

from scripts.prepare_retrieval_eval import (
    export_corpus,
    chunk_key,
)


EVAL_DIR = Path("data/evaluation/retrieval")


def result_keys(results):

    return [
        chunk_key(
            result["source_sha256"],
            result["chunk_index"],
        )
        for result in results
    ]


def validate_dataset(dataset, corpus):

    known_keys = {
        chunk["chunk_key"]
        for chunk in corpus
    }

    if not dataset:
        raise ValueError("Empty evaluation dataset")

    question_ids = set()

    for question in dataset:

        if question["id"] in question_ids:
            raise ValueError("Duplicate question ID")

        question_ids.add(question["id"])

        if not question["reviewed"]:
            raise ValueError(
                f"{question['id']} has not been reviewed"
            )

        grades = question["relevant_chunks"]

        if not grades or 2 not in grades.values():
            raise ValueError(
                f"{question['id']} lacks direct evidence"
            )

        for key, grade in grades.items():

            if key not in known_keys:
                raise ValueError(
                    f"Unknown chunk key: {key}"
                )

            if type(grade) is not int or grade not in (1, 2):
                raise ValueError(
                    f"Invalid relevance grade: {grade}"
                )


def evaluate_question(
    question,
    query_embedding,
    scope,
    top_k,
    candidate_k,
):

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

            start = time.perf_counter()

            dense = retriever.dense_search(
                query_embedding,
                top_k=candidate_k,
            )

            dense_ms = (
                time.perf_counter() - start
            ) * 1000

            start = time.perf_counter()

            sparse = retriever.sparse_search(
                question["question"],
                top_k=candidate_k,
            )

            sparse_ms = (
                time.perf_counter() - start
            ) * 1000

            start = time.perf_counter()

            hybrid = reciprocal_rank_fusion(
                [dense, sparse],
                k=60,
                top_k=top_k,
            )

            fusion_ms = (
                time.perf_counter() - start
            ) * 1000

    methods = {
        "dense": (dense[:top_k], dense_ms),
        "sparse": (sparse[:top_k], sparse_ms),
        "hybrid": (
            hybrid,
            dense_ms + sparse_ms + fusion_ms,
        ),
    }

    rows = []

    for method, (results, latency) in methods.items():

        keys = result_keys(results)

        metrics = evaluate_ranking(
            retrieved=keys,
            relevant=question["relevant_chunks"],
            k=top_k,
        )

        rows.append({
            "question_id": question["id"],
            "question": question["question"],
            "category": question["category"],
            "method": method,
            "top_k": top_k,
            **metrics,
            "retrieval_latency_ms": latency,
            "retrieved_chunks": keys,
        })

    return rows


def generate_summary(rows):

    summary = {}

    for method in ("dense", "sparse", "hybrid"):

        items = [
            row for row in rows
            if row["method"] == method
        ]

        summary[method] = {
            "questions": len(items),
            "precision": mean(
                r["precision"] for r in items
            ),
            "recall": mean(
                r["recall"] for r in items
            ),
            "mrr": mean(
                r["reciprocal_rank"] for r in items
            ),
            "ndcg": mean(
                r["ndcg"] for r in items
            ),
            "avg_retrieval_latency_ms": mean(
                r["retrieval_latency_ms"]
                for r in items
            ),
        }

    return summary


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--split",
        choices=["dev", "test"],
        default="dev",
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

    if not 1 <= args.top_k <= args.candidate_k <= 100:
        parser.error("Invalid retrieval limits")

    if settings.APP_ENV == "production":
        raise RuntimeError(
            "Evaluation must run outside production"
        )

    dataset = json.loads(
        (EVAL_DIR / "questions.json").read_text(
            encoding="utf-8"
        )
    )

    corpus = json.loads(
        (EVAL_DIR / "corpus_review.json").read_text(
            encoding="utf-8"
        )
    )

    selected = [
        question
        for question in dataset
        if question["split"] == args.split
    ]

    validate_dataset(selected, corpus)

    scope = load_scope()

    # Verify that the live staged corpus matches
    # the corpus used for manual annotation.
    with Session(engine) as session:
        with session.begin():

            session.execute(text("""
                SET TRANSACTION
                ISOLATION LEVEL REPEATABLE READ,
                READ ONLY
            """))

            verify_scope(session, scope)

            if export_corpus(session, scope) != corpus:
                raise ValueError(
                    "Corpus changed after annotation. "
                    "Review the dataset before evaluation."
                )

    load_dotenv(override=False)

    embedder = GeminiEmbedder()
    all_results = []

    try:

        for index, question in enumerate(
            selected, start=1
        ):

            print(
                f"[{index}/{len(selected)}] "
                f"{question['id']}"
            )

            start = time.perf_counter()

            query_embedding = embedder.embed_query(
                question["question"]
            )

            embedding_ms = (
                time.perf_counter() - start
            ) * 1000

            rows = evaluate_question(
                question,
                query_embedding,
                scope,
                top_k=args.top_k,
                candidate_k=args.candidate_k,
            )

            for row in rows:

                row["query_embedding_ms"] = (
                    0.0
                    if row["method"] == "sparse"
                    else embedding_ms
                )

            all_results.extend(rows)

    finally:
        embedder.close()
        engine.dispose()

    summary = generate_summary(all_results)

    output_dir = EVAL_DIR / "results"

    output_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    name = (
        f"{args.split}_k{args.top_k}"
        f"_c{args.candidate_k}"
    )

    report = {
        "split": args.split,
        "top_k": args.top_k,
        "candidate_k": args.candidate_k,
        "rrf_k": 60,
        "summary": summary,
        "results": all_results,
    }

    (output_dir / f"{name}_report.json").write_text(
        json.dumps(report, indent=2),
        encoding="utf-8",
    )

    csv_path = output_dir / f"{name}_scores.csv"

    with csv_path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=list(all_results[0]),
        )

        writer.writeheader()

        for row in all_results:
            writer.writerow({
                **row,
                "retrieved_chunks": json.dumps(
                    row["retrieved_chunks"]
                ),
            })

    print("\nEVALUATION SUMMARY")

    print(
        json.dumps(
            summary,
            indent=2,
        )
    )

    print(f"\nCSV report: {csv_path}")


if __name__ == "__main__":
    main()