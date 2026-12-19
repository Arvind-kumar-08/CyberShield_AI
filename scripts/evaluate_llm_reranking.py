import argparse
import csv
import hashlib
import json

from pathlib import Path
from statistics import mean, median, quantiles

from dotenv import load_dotenv
from groq import RateLimitError

from app.services.retrieval.groq_reranker import (
    GroqReranker,
    PROMPT_VERSION,
)

from scripts.tune_retrieval import (
    load_questions,
    load_candidates,
    evaluate_ranking,
)

from scripts.weighted_rrf import weighted_rrf


# ============================================================
# CONFIGURATION
# ============================================================

EVAL_DIR = Path("data/evaluation/retrieval")

CORPUS_PATH = EVAL_DIR / "corpus_review.json"

QUESTIONS_PATH = EVAL_DIR / "questions.json"

DEFAULT_REPORT = (
    EVAL_DIR / "results" / "dev_k40_c40_report.json"
)

OUTPUT_DIR = EVAL_DIR / "llm_reranking"

FINAL_TOP_K = 5

DENSE_WEIGHT = 0.9
SPARSE_WEIGHT = 0.1
RRF_K = 10
CANDIDATE_K = 20


EXPERIMENTS = [
    ("dense_baseline", "dense", 5, False),
    ("hybrid_baseline", "hybrid", 5, False),
    ("dense_10_llm", "dense", 10, True),
    ("dense_20_llm", "dense", 20, True),
    ("hybrid_10_llm", "hybrid", 10, True),
    ("hybrid_20_llm", "hybrid", 20, True),
]


# ============================================================
# JSON UTILITIES
# ============================================================

def load_json(path: Path):

    return json.loads(
        path.read_text(encoding="utf-8-sig")
    )


def save_json(path: Path, data):

    temporary = path.with_suffix(".tmp")

    temporary.write_text(
        json.dumps(
            data,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        ),
        encoding="utf-8",
    )

    temporary.replace(path)


# ============================================================
# RATE LIMIT DIAGNOSTICS
# ============================================================

def print_rate_limit_details(exc):

    response = getattr(exc, "response", None)

    headers = (
        response.headers
        if response is not None
        else {}
    )

    retry_after = headers.get("retry-after")

    retry_after_ms = headers.get("retry-after-ms")

    remaining_requests = headers.get(
        "x-ratelimit-remaining-requests"
    )

    remaining_tokens = headers.get(
        "x-ratelimit-remaining-tokens"
    )

    request_limit = headers.get(
        "x-ratelimit-limit-requests"
    )

    token_limit = headers.get(
        "x-ratelimit-limit-tokens"
    )

    request_reset = headers.get(
        "x-ratelimit-reset-requests"
    )

    token_reset = headers.get(
        "x-ratelimit-reset-tokens"
    )

    print("\n" + "=" * 60)
    print("GROQ RATE LIMIT DETAILS")
    print("=" * 60)

    if retry_after is not None:

        print(
            f"Retry-After: {retry_after} seconds"
        )

    elif retry_after_ms is not None:

        try:

            seconds = float(retry_after_ms) / 1000

            print(
                f"Retry-After: {seconds:.2f} seconds"
            )

        except (ValueError, TypeError):

            print(
                f"Retry-After-MS: {retry_after_ms}"
            )

    else:

        print("Retry-After: Not provided")

    print(
        "Daily request limit:",
        request_limit or "Unavailable",
    )

    print(
        "Remaining daily requests:",
        remaining_requests or "Unavailable",
    )

    print(
        "Tokens per minute limit:",
        token_limit or "Unavailable",
    )

    print(
        "Remaining tokens:",
        remaining_tokens or "Unavailable",
    )

    print(
        "Request limit reset:",
        request_reset or "Unavailable",
    )

    print(
        "Token limit reset:",
        token_reset or "Unavailable",
    )

    # Print Groq's actual error message when available.

    error_body = getattr(exc, "body", None)

    if isinstance(error_body, dict):

        error_details = error_body.get(
            "error",
            error_body,
        )

        if isinstance(error_details, dict):

            message = error_details.get("message")
            error_code = error_details.get("code")

            if message:
                print("\nGroq message:", message)

            if error_code:
                print("Groq error code:", error_code)

    print("=" * 60)


# ============================================================
# PROGRESS TRACKING
# ============================================================

def print_progress(checkpoint, total_evaluations):

    completed = len(checkpoint["results"])

    remaining = total_evaluations - completed

    percentage = (
        completed / total_evaluations * 100
        if total_evaluations
        else 0
    )

    print("\n" + "-" * 60)
    print("EVALUATION PROGRESS")
    print("-" * 60)

    print(f"Total evaluations: {total_evaluations}")
    print(f"Completed: {completed}")
    print(f"Remaining: {remaining}")
    print(f"Progress: {percentage:.2f}%")

    print("-" * 60)


# ============================================================
# CORPUS LOADING
# ============================================================

def load_corpus():

    chunks = load_json(CORPUS_PATH)

    corpus = {}

    for chunk in chunks:

        key = chunk["chunk_key"]

        if key in corpus:

            raise ValueError(
                f"Duplicate corpus key: {key}"
            )

        if (
            not isinstance(chunk.get("content"), str)
            or not chunk["content"].strip()
        ):

            raise ValueError(
                f"Invalid chunk content: {key}"
            )

        corpus[key] = chunk

    return corpus


# ============================================================
# CHECKPOINT FINGERPRINT
# ============================================================

def create_fingerprint(
    report_path: Path,
    model_name: str,
):

    digest = hashlib.sha256()

    for path in [
        report_path,
        CORPUS_PATH,
        QUESTIONS_PATH,
    ]:

        digest.update(
            hashlib.sha256(
                path.read_bytes()
            ).digest()
        )

    configuration = {
        "model": model_name,
        "prompt_version": PROMPT_VERSION,
        "reasoning_effort": "low",
        "experiments": EXPERIMENTS,
        "top_k": FINAL_TOP_K,
        "dense_weight": DENSE_WEIGHT,
        "sparse_weight": SPARSE_WEIGHT,
        "rrf_k": RRF_K,
        "candidate_k": CANDIDATE_K,
    }

    digest.update(
        json.dumps(
            configuration,
            sort_keys=True,
        ).encode("utf-8")
    )

    return digest.hexdigest()


# ============================================================
# CANDIDATE SELECTION
# ============================================================

def select_candidates(
    rankings: dict,
    method: str,
    depth: int,
):

    if method == "dense":

        return rankings["dense"][:depth]

    if method == "hybrid":

        return weighted_rrf(
            dense_results=rankings["dense"][
                :CANDIDATE_K
            ],
            sparse_results=rankings["sparse"][
                :CANDIDATE_K
            ],
            dense_weight=DENSE_WEIGHT,
            sparse_weight=SPARSE_WEIGHT,
            rrf_k=RRF_K,
            top_k=depth,
        )

    raise ValueError(
        f"Unknown method: {method}"
    )


# ============================================================
# ESTIMATED API COST
# ============================================================

def estimate_cost(
    model_name: str,
    input_tokens: int,
    output_tokens: int,
):

    if model_name != "openai/gpt-oss-20b":

        return None

    input_cost = (
        input_tokens / 1_000_000
    ) * 0.17

    output_cost = (
        output_tokens / 1_000_000
    ) * 0.36

    return input_cost + output_cost


# ============================================================
# SINGLE QUESTION EVALUATION
# ============================================================

def evaluate_question(
    experiment,
    question_id,
    question,
    rankings,
    corpus,
    reranker,
):

    name, method, depth, use_llm = experiment

    candidate_keys = select_candidates(
        rankings,
        method,
        depth,
    )

    candidates = [
        corpus[key]
        for key in candidate_keys
    ]

    relevance = question["relevant_chunks"]

    candidate_metrics = evaluate_ranking(
        retrieved=candidate_keys,
        relevance=relevance,
        top_k=depth,
    )

    latency_ms = None

    input_tokens = 0
    output_tokens = 0

    ranking_details = []

    if use_llm:

        output = reranker.rerank(
            query=question["question"],
            candidates=candidates,
            top_k=FINAL_TOP_K,
        )

        final_keys = [
            item["chunk_key"]
            for item in output["ranked_chunks"]
        ]

        ranking_details = output["full_ranking"]

        latency_ms = output["latency_ms"]

        input_tokens = output["input_tokens"]

        output_tokens = output["output_tokens"]

    else:

        final_keys = candidate_keys[
            :FINAL_TOP_K
        ]

    metrics = evaluate_ranking(
        retrieved=final_keys,
        relevance=relevance,
        top_k=FINAL_TOP_K,
    )

    return {
        "experiment": name,
        "method": method,
        "question_id": question_id,
        "question": question["question"],
        "candidate_count": len(candidate_keys),
        "candidate_recall": candidate_metrics["recall"],
        "candidate_chunks": candidate_keys,
        "final_chunks": final_keys,
        "ranking_details": ranking_details,
        "api_latency_ms": latency_ms,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "estimated_cost_usd": estimate_cost(
            reranker.model_name,
            input_tokens,
            output_tokens,
        ),
        **metrics,
    }


# ============================================================
# AGGREGATE METRICS
# ============================================================

def summarize(
    experiment_name: str,
    rows: list[dict],
):

    metric_names = [
        "precision",
        "recall",
        "mrr",
        "ndcg",
        "hit_rate",
        "direct_hit_rate",
        "candidate_recall",
    ]

    summary = {
        "experiment": experiment_name,
        "questions": len(rows),
    }

    for metric in metric_names:

        summary[metric] = mean(
            row[metric]
            for row in rows
        )

    latencies = [
        row["api_latency_ms"]
        for row in rows
        if row["api_latency_ms"] is not None
    ]

    summary["successful_api_evaluations"] = (
        len(latencies)
    )

    summary["mean_api_latency_ms"] = (
        mean(latencies)
        if latencies
        else None
    )

    summary["median_api_latency_ms"] = (
        median(latencies)
        if latencies
        else None
    )

    summary["p95_api_latency_ms"] = (
        quantiles(
            latencies,
            n=100,
            method="inclusive",
        )[94]
        if len(latencies) > 1
        else latencies[0]
        if latencies
        else None
    )

    summary["input_tokens"] = sum(
        row["input_tokens"]
        for row in rows
    )

    summary["output_tokens"] = sum(
        row["output_tokens"]
        for row in rows
    )

    costs = [
        row["estimated_cost_usd"]
        for row in rows
    ]

    summary["estimated_cost_usd"] = (
        sum(costs)
        if all(cost is not None for cost in costs)
        else None
    )

    return summary


# ============================================================
# MAIN EVALUATION PIPELINE
# ============================================================

def main():

    load_dotenv()

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--report",
        type=Path,
        default=DEFAULT_REPORT,
    )

    parser.add_argument(
        "--model",
        default=None,
    )

    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Discard previous checkpoint and rerun",
    )

    args = parser.parse_args()

    # --------------------------------------------------------
    # Load evaluation datasets
    # --------------------------------------------------------

    questions = load_questions()

    rankings = load_candidates(
        args.report,
        questions,
    )

    corpus = load_corpus()

    total_evaluations = (
        len(EXPERIMENTS) * len(questions)
    )

    # --------------------------------------------------------
    # Validate corpus and relevance labels
    # --------------------------------------------------------

    for question_id, methods in rankings.items():

        for method, keys in methods.items():

            unknown = set(keys) - set(corpus)

            if unknown:

                raise ValueError(
                    f"{question_id}/{method}: "
                    f"Unknown chunks: {unknown}"
                )

        relevant_keys = set(
            questions[question_id]["relevant_chunks"]
        )

        if relevant_keys - set(corpus):

            raise ValueError(
                f"Invalid qrels: {question_id}"
            )

    # --------------------------------------------------------
    # Initialize Groq reranker
    # --------------------------------------------------------

    reranker = GroqReranker(
        model_name=args.model,
    )

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    model_slug = reranker.model_name.replace(
        "/", "_"
    )

    checkpoint_path = (
        OUTPUT_DIR
        / f"{model_slug}_checkpoint.json"
    )

    fingerprint = create_fingerprint(
        args.report,
        reranker.model_name,
    )

    # --------------------------------------------------------
    # Load or create checkpoint
    # --------------------------------------------------------

    if checkpoint_path.exists() and not args.fresh:

        checkpoint = load_json(
            checkpoint_path
        )

        if checkpoint["fingerprint"] != fingerprint:

            raise ValueError(
                "Dataset or configuration changed. "
                "Use --fresh to start a new benchmark."
            )

    else:

        if args.fresh:

            for extension in ("json", "csv"):

                old_report = (
                    OUTPUT_DIR
                    / f"dev_{model_slug}.{extension}"
                )

                old_report.unlink(
                    missing_ok=True
                )

        checkpoint = {
            "fingerprint": fingerprint,
            "results": {},
        }

        save_json(
            checkpoint_path,
            checkpoint,
        )

    # --------------------------------------------------------
    # Initial progress
    # --------------------------------------------------------

    print(f"Model: {reranker.model_name}")
    print(f"Questions: {len(questions)}")
    print(f"Corpus: {len(corpus)}")

    print(
        "Previously completed rows:",
        len(checkpoint["results"]),
    )

    print_progress(
        checkpoint,
        total_evaluations,
    )

    # --------------------------------------------------------
    # Execute experiments
    # --------------------------------------------------------

    for experiment in EXPERIMENTS:

        name = experiment[0]

        print(f"\nRunning: {name}")

        for question_id, question in questions.items():

            result_key = (
                f"{name}:{question_id}"
            )

            # Skip previously completed evaluations.

            if result_key in checkpoint["results"]:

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

            # ------------------------------------------------
            # Error handling
            # ------------------------------------------------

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

                # Ranking validation errors.

                if isinstance(exc, ValueError):

                    print(
                        "Validation error:",
                        str(exc),
                    )

                # Groq HTTP 429 errors.

                if (
                    isinstance(exc, RateLimitError)
                    or status_code == 429
                ):

                    print_rate_limit_details(exc)

                # Show current checkpoint progress.

                print_progress(
                    checkpoint,
                    total_evaluations,
                )

                print(
                    "\nCompleted results are saved."
                )

                print(
                    "Run the same command to resume."
                )

                raise SystemExit(1) from None

            # ------------------------------------------------
            # Save successful evaluation
            # ------------------------------------------------

            checkpoint["results"][
                result_key
            ] = result

            save_json(
                checkpoint_path,
                checkpoint,
            )

            completed = len(
                checkpoint["results"]
            )

            print(
                f"{question_id} | "
                f"nDCG={result['ndcg']:.4f} | "
                f"input={result['input_tokens']} | "
                f"output={result['output_tokens']} | "
                f"Progress={completed}/{total_evaluations}"
            )

    # --------------------------------------------------------
    # Aggregate all results
    # --------------------------------------------------------

    all_results = list(
        checkpoint["results"].values()
    )

    summaries = []

    for experiment in EXPERIMENTS:

        name = experiment[0]

        rows = [
            row
            for row in all_results
            if row["experiment"] == name
        ]

        if len(rows) != len(questions):

            raise RuntimeError(
                f"Incomplete experiment: {name}"
            )

        summaries.append(
            summarize(name, rows)
        )

    summaries.sort(
        key=lambda row: row["ndcg"],
        reverse=True,
    )

    baseline_ndcg = next(
        row["ndcg"]
        for row in summaries
        if row["experiment"] == "dense_baseline"
    )

    for row in summaries:

        row["ndcg_delta_vs_dense"] = (
            row["ndcg"] - baseline_ndcg
        )

    # --------------------------------------------------------
    # Generate final reports
    # --------------------------------------------------------

    json_path = (
        OUTPUT_DIR
        / f"dev_{model_slug}.json"
    )

    csv_path = (
        OUTPUT_DIR
        / f"dev_{model_slug}.csv"
    )

    save_json(
        json_path,
        {
            "split": "dev",
            "model": reranker.model_name,
            "prompt_version": PROMPT_VERSION,
            "dataset_fingerprint": fingerprint,
            "questions": len(questions),
            "best_configuration": summaries[0],
            "summary": summaries,
            "results": all_results,
        },
    )

    with csv_path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=list(
                summaries[0].keys()
            ),
        )

        writer.writeheader()

        writer.writerows(summaries)

    # --------------------------------------------------------
    # Display final results
    # --------------------------------------------------------

    print("\nLLM RERANKING EVALUATION COMPLETE")

    print("=" * 70)

    for row in summaries:

        latency = row["mean_api_latency_ms"]

        latency_text = (
            f"{latency:.2f} ms"
            if latency is not None
            else "N/A"
        )

        print(
            f"{row['experiment']:20} | "
            f"nDCG={row['ndcg']:.4f} | "
            f"Recall={row['recall']:.4f} | "
            f"Latency={latency_text}"
        )

    print(
        "\nBest:",
        summaries[0]["experiment"],
    )

    print(f"JSON: {json_path}")
    print(f"CSV: {csv_path}")

    print_progress(
        checkpoint,
        total_evaluations,
    )


if __name__ == "__main__":

    main()