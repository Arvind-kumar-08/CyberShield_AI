import argparse
import csv
import hashlib
import inspect
import json

from pathlib import Path

from dotenv import load_dotenv
from groq import RateLimitError

from app.services.retrieval.groq_reranker import (
    GroqReranker,
    PROMPT_VERSION,
)

from scripts.evaluate_llm_reranking import (
    load_json,
    save_json,
    load_corpus,
    evaluate_question,
    summarize,
    print_rate_limit_details,
    print_progress,
)


# ============================================================
# CONFIGURATION
# ============================================================

EVAL_DIR = Path("data/evaluation/retrieval")

QUESTIONS_PATH = EVAL_DIR / "questions.json"

CORPUS_PATH = EVAL_DIR / "corpus_review.json"

DEFAULT_REPORT = (
    EVAL_DIR
    / "results"
    / "test_k10_c20_report.json"
)

OUTPUT_DIR = EVAL_DIR / "heldout"

MODEL_NAME = "openai/gpt-oss-20b"

FINAL_TOP_K = 5

CANDIDATE_K = 10

EXPECTED_TEST_QUESTIONS = 8


EXPERIMENTS = [
    ("dense_baseline", "dense", 5, False),
    ("dense_10_llm", "dense", 10, True),
]


# ============================================================
# LOAD HELD-OUT QUESTIONS
# ============================================================

def load_test_questions():

    dataset = load_json(QUESTIONS_PATH)

    if not isinstance(dataset, list):

        raise ValueError(
            "Questions dataset must be a list"
        )

    questions = {}

    for item in dataset:

        if item.get("split") != "test":

            continue

        question_id = item["id"]

        if question_id in questions:

            raise ValueError(
                f"Duplicate question ID: {question_id}"
            )

        if item.get("reviewed") is not True:

            raise ValueError(
                f"{question_id} has not been reviewed"
            )

        question = item.get("question")

        if (
            not isinstance(question, str)
            or not question.strip()
        ):

            raise ValueError(
                f"Invalid question: {question_id}"
            )

        relevance = item.get("relevant_chunks")

        if not isinstance(relevance, dict) or not relevance:

            raise ValueError(
                f"Missing relevance labels: {question_id}"
            )

        if any(
            type(grade) is not int
            or grade not in (0, 1, 2)
            for grade in relevance.values()
        ):

            raise ValueError(
                f"Invalid relevance grade: {question_id}"
            )

        if not any(
            grade > 0
            for grade in relevance.values()
        ):

            raise ValueError(
                f"No relevant chunks: {question_id}"
            )

        questions[question_id] = item

    if len(questions) != EXPECTED_TEST_QUESTIONS:

        raise ValueError(
            f"Expected {EXPECTED_TEST_QUESTIONS} "
            f"test questions, found {len(questions)}"
        )

    return questions


# ============================================================
# LOAD TEST RETRIEVAL CANDIDATES
# ============================================================

def load_test_candidates(
    report_path: Path,
    questions: dict,
    corpus: dict,
):

    report = load_json(report_path)

    if report.get("split") != "test":

        raise ValueError(
            "Expected a held-out test retrieval report"
        )

    if report.get("top_k", 0) < CANDIDATE_K:

        raise ValueError(
            "Retrieval report must contain at least "
            f"{CANDIDATE_K} retrieved chunks per query"
        )

    if report.get("candidate_k", 0) < CANDIDATE_K:

        raise ValueError(
            "Candidate depth is insufficient"
        )

    rankings = {}

    for row in report["results"]:

        # Only dense rankings are required.

        if row.get("method") != "dense":

            continue

        question_id = row["question_id"]

        if question_id not in questions:

            raise ValueError(
                f"Unexpected test question: {question_id}"
            )

        if question_id in rankings:

            raise ValueError(
                f"Duplicate ranking: {question_id}"
            )

        if (
            row.get("question")
            != questions[question_id]["question"]
        ):

            raise ValueError(
                f"Question text mismatch: {question_id}"
            )

        keys = row["retrieved_chunks"]

        if not isinstance(keys, list):

            raise ValueError(
                f"Invalid candidate list: {question_id}"
            )

        if len(keys) < CANDIDATE_K:

            raise ValueError(
                f"Insufficient candidates: {question_id}"
            )

        keys = keys[:CANDIDATE_K]

        if len(keys) != len(set(keys)):

            raise ValueError(
                f"Duplicate candidates: {question_id}"
            )

        unknown = set(keys) - set(corpus)

        if unknown:

            raise ValueError(
                f"{question_id}: Unknown chunks: {unknown}"
            )

        rankings[question_id] = {
            "dense": keys,
        }

    missing = set(questions) - set(rankings)

    if missing:

        raise ValueError(
            f"Missing rankings: {sorted(missing)}"
        )

    # Validate relevance labels against the corpus.

    for question_id, question in questions.items():

        unknown = (
            set(question["relevant_chunks"])
            - set(corpus)
        )

        if unknown:

            raise ValueError(
                f"{question_id}: Unknown relevance keys: "
                f"{unknown}"
            )

    return rankings


# ============================================================
# BENCHMARK FINGERPRINT
# ============================================================

def create_fingerprint(report_path: Path):

    digest = hashlib.sha256()

    # Freeze the input data and the exact reranker source.

    reranker_path = Path(
        inspect.getfile(GroqReranker)
    )

    evaluator_path = Path(
        inspect.getfile(evaluate_question)
    )

    metric_path = Path(
        inspect.getfile(summarize)
    )

    paths = [
        report_path,
        QUESTIONS_PATH,
        CORPUS_PATH,
        reranker_path,
        evaluator_path,
        metric_path,
        Path(__file__),
    ]

    for path in paths:

        digest.update(
            hashlib.sha256(
                path.read_bytes()
            ).digest()
        )

    configuration = {
        "split": "test",
        "model": MODEL_NAME,
        "prompt_version": PROMPT_VERSION,
        "expected_questions": EXPECTED_TEST_QUESTIONS,
        "candidate_k": CANDIDATE_K,
        "final_top_k": FINAL_TOP_K,
        "experiments": EXPERIMENTS,
    }

    digest.update(
        json.dumps(
            configuration,
            sort_keys=True,
        ).encode("utf-8")
    )

    return digest.hexdigest()


# ============================================================
# CHECKPOINT MANAGEMENT
# ============================================================

def load_checkpoint(
    checkpoint_path: Path,
    fingerprint: str,
):

    if checkpoint_path.exists():

        checkpoint = load_json(checkpoint_path)

        if checkpoint["fingerprint"] != fingerprint:

            raise ValueError(
                "Held-out evaluation inputs or code changed. "
                "Existing checkpoint cannot be reused."
            )

        return checkpoint

    checkpoint = {
        "fingerprint": fingerprint,
        "results": {},
    }

    save_json(
        checkpoint_path,
        checkpoint,
    )

    return checkpoint


# ============================================================
# VALIDATE EVALUATION OUTPUT
# ============================================================

def validate_result(
    result: dict,
    ranking: dict,
    experiment: tuple,
):

    _, _, depth, use_llm = experiment

    expected_candidates = ranking["dense"][:depth]

    if result["candidate_chunks"] != expected_candidates:

        raise ValueError(
            "Candidate ranking mismatch"
        )

    final_chunks = result["final_chunks"]

    if len(final_chunks) != FINAL_TOP_K:

        raise ValueError(
            "Incorrect final context size"
        )

    if len(set(final_chunks)) != FINAL_TOP_K:

        raise ValueError(
            "Duplicate final chunk IDs"
        )

    if not set(final_chunks).issubset(
        expected_candidates
    ):

        raise ValueError(
            "Reranker returned an unknown chunk"
        )

    if use_llm:

        full_ranking = [
            row["chunk_key"]
            for row in result["ranking_details"]
        ]

        if (
            len(full_ranking) != depth
            or set(full_ranking) != set(expected_candidates)
        ):

            raise ValueError(
                "Full ranking is not a valid permutation"
            )

        if full_ranking[:FINAL_TOP_K] != final_chunks:

            raise ValueError(
                "Final chunks do not match full ranking"
            )


# ============================================================
# PAIRED QUESTION-WISE COMPARISON
# ============================================================

def compare_questions(results: list[dict]):

    baseline = {
        row["question_id"]: row
        for row in results
        if row["experiment"] == "dense_baseline"
    }

    reranked = {
        row["question_id"]: row
        for row in results
        if row["experiment"] == "dense_10_llm"
    }

    if set(baseline) != set(reranked):

        raise ValueError(
            "Baseline and reranker questions differ"
        )

    comparison = []

    tolerance = 1e-9

    for question_id, base in baseline.items():

        improved = reranked[question_id]

        delta = improved["ndcg"] - base["ndcg"]

        if delta > tolerance:

            outcome = "improved"

        elif delta < -tolerance:

            outcome = "degraded"

        else:

            outcome = "unchanged"

        comparison.append({
            "question_id": question_id,
            "question": base["question"],
            "baseline_ndcg": base["ndcg"],
            "reranked_ndcg": improved["ndcg"],
            "ndcg_delta": delta,
            "baseline_precision": base["precision"],
            "reranked_precision": improved["precision"],
            "baseline_recall": base["recall"],
            "reranked_recall": improved["recall"],
            "reranking_latency_ms": (
                improved["api_latency_ms"]
            ),
            "outcome": outcome,
        })

    return comparison


# ============================================================
# CSV EXPORT
# ============================================================

def save_csv(path: Path, rows: list[dict]):

    if not rows:

        raise ValueError(
            "Cannot export empty results"
        )

    with path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=list(rows[0].keys()),
        )

        writer.writeheader()

        writer.writerows(rows)


# ============================================================
# MAIN EVALUATION
# ============================================================

def main():

    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Held-out retrieval evaluation"
    )

    parser.add_argument(
        "--report",
        type=Path,
        default=DEFAULT_REPORT,
    )

    args = parser.parse_args()

    # --------------------------------------------------------
    # Load test data
    # --------------------------------------------------------

    questions = load_test_questions()

    corpus = load_corpus()

    rankings = load_test_candidates(
        args.report,
        questions,
        corpus,
    )

    total_evaluations = (
        len(questions) * len(EXPERIMENTS)
    )

    # --------------------------------------------------------
    # Initialize the selected model
    # --------------------------------------------------------

    reranker = GroqReranker(
        model_name=MODEL_NAME,
    )

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    checkpoint_path = (
        OUTPUT_DIR
        / "heldout_checkpoint.json"
    )

    fingerprint = create_fingerprint(
        args.report
    )

    checkpoint = load_checkpoint(
        checkpoint_path,
        fingerprint,
    )

    expected_keys = {
        f"{experiment[0]}:{question_id}"
        for experiment in EXPERIMENTS
        for question_id in questions
    }

    if set(checkpoint["results"]) - expected_keys:

        raise ValueError(
            "Checkpoint contains unexpected evaluations"
        )

    print("=" * 70)

    print("HELD-OUT RETRIEVAL EVALUATION")

    print("=" * 70)

    print(f"Model: {MODEL_NAME}")
    print(f"Test questions: {len(questions)}")
    print(f"Corpus chunks: {len(corpus)}")
    print(f"Final Top-K: {FINAL_TOP_K}")

    print_progress(
        checkpoint,
        total_evaluations,
    )

    # --------------------------------------------------------
    # Execute the fixed experiments
    # --------------------------------------------------------

    for experiment in EXPERIMENTS:

        name = experiment[0]

        print(f"\nRunning: {name}")

        for question_id, question in questions.items():

            result_key = (
                f"{name}:{question_id}"
            )

            if result_key in checkpoint["results"]:

                validate_result(
                    checkpoint["results"][result_key],
                    rankings[question_id],
                    experiment,
                )

                print(
                    f"{question_id}: already completed"
                )

                continue

            try:

                result = evaluate_question(
                    experiment=experiment,
                    question_id=question_id,
                    question=question,
                    rankings=rankings[question_id],
                    corpus=corpus,
                    reranker=reranker,
                )

                validate_result(
                    result,
                    rankings[question_id],
                    experiment,
                )

            except Exception as exc:

                print(f"\nFailed: {result_key}")

                print(
                    "Error type:",
                    type(exc).__name__,
                )

                status_code = getattr(
                    exc,
                    "status_code",
                    None,
                )

                if status_code is not None:

                    print(
                        "HTTP status:",
                        status_code,
                    )

                if isinstance(exc, ValueError):

                    print(
                        "Validation error:",
                        str(exc),
                    )

                if (
                    isinstance(exc, RateLimitError)
                    or status_code == 429
                ):

                    print_rate_limit_details(exc)

                print_progress(
                    checkpoint,
                    total_evaluations,
                )

                print("Completed results are saved.")
                print("Run the same command to resume.")

                raise SystemExit(1) from None

            checkpoint["results"][
                result_key
            ] = result

            save_json(
                checkpoint_path,
                checkpoint,
            )

            completed = len(checkpoint["results"])

            print(
                f"{question_id} | "
                f"nDCG={result['ndcg']:.4f} | "
                f"Recall={result['recall']:.4f} | "
                f"Progress={completed}/{total_evaluations}"
            )

    # --------------------------------------------------------
    # Verify completeness
    # --------------------------------------------------------

    if set(checkpoint["results"]) != expected_keys:

        raise RuntimeError(
            "Held-out evaluation is incomplete"
        )

    results = list(
        checkpoint["results"].values()
    )

    # --------------------------------------------------------
    # Aggregate metrics
    # --------------------------------------------------------

    summaries = []

    for experiment in EXPERIMENTS:

        name = experiment[0]

        rows = [
            row
            for row in results
            if row["experiment"] == name
        ]

        summaries.append(
            summarize(name, rows)
        )

    baseline = next(
        row
        for row in summaries
        if row["experiment"] == "dense_baseline"
    )

    reranked = next(
        row
        for row in summaries
        if row["experiment"] == "dense_10_llm"
    )

    ndcg_delta = (
        reranked["ndcg"] - baseline["ndcg"]
    )

    relative_improvement = (
        ndcg_delta / baseline["ndcg"] * 100
        if baseline["ndcg"] > 0
        else None
    )

    for row in summaries:

        row["ndcg_delta_vs_dense"] = (
            row["ndcg"] - baseline["ndcg"]
        )

    # --------------------------------------------------------
    # Question-wise comparison
    # --------------------------------------------------------

    comparison = compare_questions(
        results
    )

    outcome_counts = {
        status: sum(
            row["outcome"] == status
            for row in comparison
        )
        for status in [
            "improved",
            "degraded",
            "unchanged",
        ]
    }

    # --------------------------------------------------------
    # Save final reports
    # --------------------------------------------------------

    json_path = (
        OUTPUT_DIR
        / "heldout_report.json"
    )

    summary_csv = (
        OUTPUT_DIR
        / "heldout_summary.csv"
    )

    comparison_csv = (
        OUTPUT_DIR
        / "heldout_question_comparison.csv"
    )

    save_json(
        json_path,
        {
            "split": "test",
            "model": MODEL_NAME,
            "prompt_version": PROMPT_VERSION,
            "dataset_fingerprint": fingerprint,
            "questions": len(questions),
            "corpus_chunks": len(corpus),
            "candidate_k": CANDIDATE_K,
            "final_top_k": FINAL_TOP_K,
            "selected_configuration": "dense_10_llm",
            "ndcg_delta": ndcg_delta,
            "relative_ndcg_improvement_pct": (
                relative_improvement
            ),
            "question_outcomes": outcome_counts,
            "summary": summaries,
            "question_comparison": comparison,
            "results": results,
        },
    )

    save_csv(
        summary_csv,
        summaries,
    )

    save_csv(
        comparison_csv,
        comparison,
    )

    # --------------------------------------------------------
    # Display final metrics
    # --------------------------------------------------------

    print("\n")
    print("=" * 70)
    print("HELD-OUT EVALUATION COMPLETE")
    print("=" * 70)

    for row in summaries:

        latency = row["mean_api_latency_ms"]

        latency_text = (
            f"{latency / 1000:.2f}s"
            if latency is not None
            else "N/A"
        )

        print(
            f"{row['experiment']:20} | "
            f"nDCG={row['ndcg']:.4f} | "
            f"Recall={row['recall']:.4f} | "
            f"Precision={row['precision']:.4f} | "
            f"MRR={row['mrr']:.4f} | "
            f"Latency={latency_text}"
        )

    print("\nComparison")

    print(f"nDCG change: {ndcg_delta:+.4f}")

    if relative_improvement is not None:

        print(
            "Relative improvement:",
            f"{relative_improvement:+.2f}%",
        )

    print(
        "Improved questions:",
        outcome_counts["improved"],
    )

    print(
        "Degraded questions:",
        outcome_counts["degraded"],
    )

    print(
        "Unchanged questions:",
        outcome_counts["unchanged"],
    )

    print("\nGenerated reports:")

    print(f"JSON: {json_path}")
    print(f"Summary CSV: {summary_csv}")
    print(f"Question CSV: {comparison_csv}")


if __name__ == "__main__":

    main()