import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
import os

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
from uuid import uuid4

from dotenv import load_dotenv
from scripts.rewrite_benchmark_contract import (
    config_for_mode, child_rewrite_env, validate_rewrite, file_sha, rewrite_summary, p95, page_evidence,
)


DATASET_PATH = Path(
    "data/evaluation/rag/datasets/"
    "rag_ground_truth_v1.json"
)

OUTPUT_ROOT = Path(
    "data/evaluation/rag/benchmark_runs"
)


# ---------------------------------------------------------
# Utility functions
# ---------------------------------------------------------

def utc_now() -> str:

    return datetime.now(
        timezone.utc
    ).isoformat()


def save_json(
    path: Path,
    data: dict,
) -> None:

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    temp_path = path.with_suffix(
        path.suffix + ".tmp"
    )

    temp_path.write_text(
        json.dumps(
            data,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        ),
        encoding="utf-8",
    )

    temp_path.replace(path)


# ---------------------------------------------------------
# Dataset validation
# ---------------------------------------------------------

def load_dataset(path: Path):

    raw_data = path.read_bytes()

    dataset = json.loads(raw_data)

    dataset_hash = hashlib.sha256(
        raw_data
    ).hexdigest()

    SUPPORTED_DATASET_VERSIONS={
         "rag-ground-truth-v1",
        "rag-ground-truth-v2",
    }
    if dataset.get("dataset_version") not in SUPPORTED_DATASET_VERSIONS: 
        raise ValueError(
            "Unsupported dataset version"
        )

    questions = dataset["questions"]
    sources = dataset["sources"]

    if not questions:

        raise ValueError(
            "Dataset is empty"
        )

    question_ids = set()

    for question in questions:

        question_id = question["id"]

        if not re.fullmatch(
            r"[a-zA-Z0-9_-]+",
            question_id,
        ):

            raise ValueError(
                f"Invalid question ID: {question_id}"
            )

        if question_id in question_ids:

            raise ValueError(
                f"Duplicate question ID: {question_id}"
            )

        question_ids.add(question_id)

        if question["split"] not in (
            "dev",
            "test",
        ):

            raise ValueError(
                f"Invalid split: {question_id}"
            )

        query = question["question"].strip()

        if not 1 <= len(query) <= 500:

            raise ValueError(
                f"Invalid question length: {question_id}"
            )

        if type(question["answerable"]) is not bool:

            raise ValueError(
                f"Invalid answerability: {question_id}"
            )

        facts = question["reference_facts"]
        evidence = question["evidence"]

        if question["answerable"]:

            if not facts or not evidence:

                raise ValueError(
                    f"Missing reference facts or evidence: "
                    f"{question_id}"
                )

        else:

            if facts or evidence:

                raise ValueError(
                    f"Unexpected evidence for "
                    f"unanswerable question: {question_id}"
                )

            if not question.get("abstention_reason"):

                raise ValueError(
                    f"Missing abstention reason: "
                    f"{question_id}"
                )

        for item in evidence:

            if item["source"] not in sources:

                raise ValueError(
                    f"Unknown evidence source: "
                    f"{question_id}"
                )

            if not item["pages"] or any(
                type(page) is not int or page < 1
                for page in item["pages"]
            ):

                raise ValueError(
                    f"Invalid evidence pages: "
                    f"{question_id}"
                )

    return dataset, dataset_hash


# ---------------------------------------------------------
# Evaluation trace validation
# ---------------------------------------------------------

def validate_trace(
    trace: dict,
    question: dict,
    expected_hashes: set[str],
    expected_scope: dict | None,
    rewrite_config: dict | None = None,
):

    if trace["schema_version"] != "rag-trace-v1":

        raise ValueError(
            "Unsupported trace schema"
        )

    response = trace["response"]
    retrieval = trace["retrieval"]
    context = trace["context"]

    if trace["request"]["query"] != (
        question["question"].strip()
    ):

        raise ValueError(
            "Trace question mismatch"
        )

    if response["query"] != trace["request"]["query"]:

        raise ValueError(
            "Response query mismatch"
        )

    validate_rewrite(trace, question["question"].strip(), rewrite_config)

    request_ids = {

        response["request_id"],

        retrieval["request_id"],

        context["request_id"],

        response["generation"]["request_id"],
    }

    if len(request_ids) != 1:

        raise ValueError(
            "Inconsistent request IDs"
        )

    scope = trace["corpus_scope"]

    actual_hashes = {

        metadata[0]

        for metadata in scope.values()
    }

    if actual_hashes != expected_hashes:

        raise ValueError(
            "Corpus hashes do not match benchmark dataset"
        )

    if expected_scope is not None:

        if scope != expected_scope:

            raise ValueError(
                "Corpus scope changed during benchmark"
            )

    cited_ids = set(
        response["generation"]["cited_ids"]
    )

    available_ids = set(
        context["sources"]
    )

    if not cited_ids.issubset(available_ids):

        raise ValueError(
            "Unknown citation found in trace"
        )

    if response["status"] not in (
        "success",
        "abstained",
        "failed",
    ):

        raise ValueError(
            "Unknown response status"
        )

    return scope


# ---------------------------------------------------------
# Execute single benchmark question
# ---------------------------------------------------------

def execute_question(
    question: dict,
    trace_path: Path,
    args,
):

    command = [
        sys.executable,
        "-m",
        "scripts.run_rag",
        "--query",
        question["question"],
        "--save-trace",
        "--trace-output",
        str(trace_path.resolve()),
        "--rerank-timeout",
        str(args.rerank_timeout),
        "--retrieval-timeout",
        str(args.retrieval_timeout),
    ]

    if args.no_rerank:
        command.append("--no-rerank")

    env = os.environ.copy()

    env.update(child_rewrite_env(args.rewrite_config))

    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    started = time.perf_counter()

    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=args.question_timeout,
        check=False,
    )

    wall_time_ms = round(
        (time.perf_counter() - started) * 1000,
        3,
    )

    logs_dir = trace_path.parent.parent / "logs"

    logs_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    log_path = logs_dir / f"{question['id']}.log"

    log_path.write_text(
        f"Exit code: {completed.returncode}\n\n"
        f"STDOUT:\n{completed.stdout}\n\n"
        f"STDERR:\n{completed.stderr}",
        encoding="utf-8",
    )

    print(f"Subprocess exit code: {completed.returncode}")
    print(f"Execution log: {log_path}")

    if not trace_path.exists():

        raise RuntimeError(
            f"No trace generated. Check {log_path}"
        )

    trace = json.loads(
        trace_path.read_text(encoding="utf-8")
    )

    if (
        completed.returncode != 0
        and trace["response"]["status"] != "failed"
    ):

        raise RuntimeError(
            f"Unexpected subprocess failure. Check {log_path}"
        )

    return (
        trace,
        completed.returncode,
        wall_time_ms,
    )



# ---------------------------------------------------------
# Calculate operational result
# ---------------------------------------------------------

def build_result(
    question: dict,
    trace: dict,
    trace_path: Path,
    exit_code: int,
    wall_time_ms: float,
):

    response = trace["response"]

    generation = response["generation"]

    diagnostics = response["diagnostics"]

    generation_diagnostics = generation["diagnostics"]

    retrieval_diagnostics = (
        diagnostics["retrieval_diagnostics"]
    )

    status = response["status"]

    expected_status = (
        "success"
        if question["answerable"]
        else "abstained"
    )

    input_tokens = 0
    output_tokens = 0

    unknown_usage_count = 0

    for attempt in generation_diagnostics["attempts"]:

        usage = attempt.get("usage") or {}

        attempt_input = usage.get("input_tokens")
        attempt_output = usage.get("output_tokens")

        if attempt_input is None or attempt_output is None:

            unknown_usage_count += 1

        input_tokens += attempt_input or 0
        output_tokens += attempt_output or 0

    return {

        "question_id": question["id"],

        "split": question["split"],

        "category": question["category"],

        "question": question["question"],

        "expected_answerable": question["answerable"],

        "expected_status": expected_status,

        "actual_status": status,

        "status_matches_expectation": (
            status == expected_status
        ),

        "request_id": response["request_id"],

        "provider": generation["provider"],

        "model": generation["model"],

        "retrieval_strategy": (
            diagnostics["retrieval_strategy"]
        ),

        "generation_fallback_used": (
            generation_diagnostics["fallback_used"]
        ),

        "retrieval_latency_ms": (
            diagnostics["retrieval_latency_ms"]
        ),

        "context_latency_ms": (
            diagnostics["context_latency_ms"]
        ),

        "generation_latency_ms": (
            diagnostics["generation_latency_ms"]
        ),

        "total_latency_ms": (
            diagnostics["total_latency_ms"]
        ),

        "wall_time_ms": wall_time_ms,

        "retrieved_chunks": (
            diagnostics["retrieved_chunk_count"]
        ),

        "context_passages": (
            diagnostics["context_passage_count"]
        ),

        "cited_sources": (
            diagnostics["cited_source_count"]
        ),

        "reranker_input_tokens": (
            retrieval_diagnostics.get(
                "input_tokens"
            )
        ),

        "reranker_output_tokens": (
            retrieval_diagnostics.get(
                "output_tokens"
            )
        ),

        "known_generation_input_tokens": input_tokens,

        "known_generation_output_tokens": output_tokens,

        "generation_attempts_with_unknown_usage": (
            unknown_usage_count
        ),

        "exit_code": exit_code,

        "trace_file": str(trace_path),

        "error_code": generation.get("error_code"),
    }


# ---------------------------------------------------------
# Aggregate benchmark results
# ---------------------------------------------------------

def summarize(rows: list[dict]):

    statuses = Counter(

        row["actual_status"]

        for row in rows
    )

    completed = [

        row

        for row in rows

        if row["actual_status"] in (
            "success",
            "abstained",
        )
    ]

    matched = sum(

        row.get(
            "status_matches_expectation",
            False,
        )

        for row in rows
    )

    latencies = [

        row["total_latency_ms"]

        for row in completed
    ]

    return {

        "attempted_questions": len(rows),

        "answered_questions": statuses["success"],

        "abstained_questions": statuses["abstained"],

        "failed_questions": statuses["failed"],

        "execution_errors": statuses["execution_error"],

        "expected_status_matches": matched,

        "status_match_rate": (
            round(matched / len(rows), 4)
            if rows
            else None
        ),

        "mean_pipeline_latency_ms": (
            round(mean(latencies), 3)
            if latencies
            else None
        ),

        "max_pipeline_latency_ms": (
            max(latencies)
            if latencies
            else None
        ),

        "known_generation_input_tokens": sum(

            row.get(
                "known_generation_input_tokens",
                0,
            )

            for row in rows
        ),

        "known_generation_output_tokens": sum(

            row.get(
                "known_generation_output_tokens",
                0,
            )

            for row in rows
        ),

        "generation_attempts_with_unknown_usage": sum(

            row.get(
                "generation_attempts_with_unknown_usage",
                0,
            )

            for row in rows
        ),

        "semantic_quality_evaluated": False,
        "query_rewriting": rewrite_summary(rows),
        "p95_pipeline_latency_ms": p95(latencies),
    }


# ---------------------------------------------------------
# Main benchmark execution
# ---------------------------------------------------------

def run_benchmark(args):

    load_dotenv(override=False)
    args.rewrite_config = config_for_mode(args.rewrite_mode)

    dataset, dataset_hash = load_dataset(
        args.dataset
    )

    questions = [

        question

        for question in dataset["questions"]

        if question["split"] == args.split
    ]
    if args.split == "test" and args.limit is not None:
        raise ValueError("Held-out comparison requires the complete test split")
    if args.limit is not None:
        questions = questions[:args.limit]

    if not questions:

        raise ValueError(
            "No questions found for selected split"
        )

    if dataset.get("review_status") not in {"draft", "reviewed", "frozen"}:
        raise ValueError("Invalid dataset review status")
    if args.split == "dev" and dataset["review_status"] == "draft" and not args.allow_draft:
        raise ValueError("Draft dev data requires --allow-draft")

    # Never accidentally benchmark unreviewed test labels
    # as finalized ground truth.

    unreviewed = [

        question["id"]

        for question in questions

        if question.get("reviewed") is not True
    ]

    if unreviewed:

        if args.split == "test" or not args.allow_draft:

            raise ValueError(
                "Unreviewed questions: "
                + ", ".join(unreviewed)
            )

    if args.split == "test":

        if dataset.get("review_status") != "frozen":

            raise ValueError(
                "Test evaluation requires a frozen dataset"
            )

    expected_hashes = {

        source["sha256"]

        for source in dataset["sources"].values()
    }

    run_id = (

        datetime.now(timezone.utc).strftime(
            "%Y%m%d_%H%M%S"
        )

        + "_"

        + uuid4().hex[:8]
    )

    run_dir = OUTPUT_ROOT / run_id

    traces_dir = run_dir / "traces"

    traces_dir.mkdir(
        parents=True,
        exist_ok=False,
    )

    manifest_path = run_dir / "manifest.json"

    manifest = {

        "run_id": run_id,

        "started_at": utc_now(),

        "completed_at": None,

        "status": "running",

        "dataset_path": str(args.dataset),

        "dataset_version": dataset["dataset_version"],

        "dataset_sha256": dataset_hash,

        "dataset_review_status": dataset["review_status"],

        "split": args.split,

        "draft_run": (
            bool(unreviewed)
            or dataset["review_status"] != "frozen"
        ),

        "configuration": {

            "reranking_enabled": not args.no_rerank,

            "rerank_timeout_seconds": args.rerank_timeout,

            "question_timeout_seconds": args.question_timeout,

            "delay_seconds": args.delay,
            "retrieval_timeout_seconds": args.retrieval_timeout,
            "query_rewriting": args.rewrite_config,
            "cache_embeddings": False,
            "cache_retrieval": False,
            "cache_answers": False,
        },

        "planned_questions": len(questions),

        "corpus_scope": None,

        "results": [],
    }

    save_json(
        manifest_path,
        manifest,
    )

    print("=" * 70)

    print("CYBERSHIELD AI — RAG BENCHMARK")

    print("=" * 70)

    print(f"Run ID: {run_id}")
    print(f"Split: {args.split}")
    print(f"Questions: {len(questions)}")
    print(f"Draft run: {manifest['draft_run']}")
    print(f"Reranking: {not args.no_rerank}")

    try:

        for index, question in enumerate(
            questions,
            start=1,
        ):

            question_id = question["id"]

            trace_path = traces_dir / (
                f"{question_id}.json"
            )

            print(
                f"\n[{index}/{len(questions)}] "
                f"{question_id}"
            )

            print(question["question"])

            try:

                trace, exit_code, wall_time_ms = (
                    execute_question(
                        question,
                        trace_path,
                        args,
                    )
                )

                scope = validate_trace(

                    trace=trace,

                    question=question,

                    expected_hashes=expected_hashes,

                    expected_scope=manifest["corpus_scope"],
                    rewrite_config=args.rewrite_config,
                )

                if manifest["corpus_scope"] is None:

                    manifest["corpus_scope"] = scope

                result = build_result(

                    question=question,

                    trace=trace,

                    trace_path=trace_path,

                    exit_code=exit_code,

                    wall_time_ms=wall_time_ms,
                )

                result["query_rewriting"] = validate_rewrite(
                    trace, question["question"].strip(), args.rewrite_config
                )
                result["trace_sha256"] = file_sha(trace_path)
                result["retrieval_page_evidence"] = page_evidence(trace, question, dataset["sources"])

                print(
                    f"Status: {result['actual_status']} | "
                    f"Expected: {result['expected_status']} | "
                    f"Latency: {result['total_latency_ms']:.2f} ms"
                )

            except Exception as exc:

                result = {

                    "question_id": question_id,

                    "split": question["split"],

                    "question": question["question"],

                    "actual_status": "execution_error",

                    "status_matches_expectation": False,

                    "error_type": type(exc).__name__,
                }

                print(
                    f"Execution error: "
                    f"{type(exc).__name__}"
                )

            manifest["results"].append(result)

            manifest["summary"] = summarize(
                manifest["results"]
            )

            # Preserve progress after every question.

            save_json(
                manifest_path,
                manifest,
            )

            if index < len(questions) and args.delay > 0:

                print(
                    f"Waiting {args.delay}s "
                    "before next question..."
                )

                time.sleep(args.delay)

        summary = summarize(
            manifest["results"]
        )

        manifest["status"] = (

            "complete_with_errors"

            if (
                summary["failed_questions"]
                or summary["execution_errors"]
            )

            else "complete"
        )

    except KeyboardInterrupt:

        manifest["status"] = "interrupted"

        print("\nBenchmark interrupted.")

    finally:

        manifest["completed_at"] = utc_now()

        manifest["summary"] = summarize(
            manifest["results"]
        )

        save_json(
            manifest_path,
            manifest,
        )

    print("\n" + "=" * 70)

    print("BENCHMARK SUMMARY")

    print("=" * 70)

    print(
        json.dumps(
            manifest["summary"],
            indent=2,
        )
    )

    print(
        f"\nManifest saved: {manifest_path}"
    )

    return manifest["status"] == "complete"


# ---------------------------------------------------------
# CLI
# ---------------------------------------------------------

def main():

    parser = argparse.ArgumentParser(

        description=(
            "Run CyberShield AI RAG benchmark"
        )
    )

    parser.add_argument(
        "--dataset",
        type=Path,
        default=DATASET_PATH,
    )

    parser.add_argument(
        "--split",
        choices=["dev", "test"],
        default="dev",
    )

    parser.add_argument(
        "--allow-draft",
        action="store_true",
        help="Allow unreviewed development questions",
    )

    parser.add_argument(
        "--no-rerank",
        action="store_true",
    )

    parser.add_argument(
        "--delay",
        type=float,
        default=30.0,
    )

    parser.add_argument(
        "--rerank-timeout",
        type=float,
        default=10.0,
    )

    parser.add_argument(
        "--question-timeout",
        type=float,
        default=180.0,
    )
    parser.add_argument(
    "--limit",
    type=int,
    default=None,
    help="Maximum number of questions to execute",
)
    parser.add_argument("--rewrite-mode", choices=["off", "conditional", "always"],
                        default="off", help="Explicit rewrite experiment mode; ignores .env mode")
    parser.add_argument("--retrieval-timeout", type=float, default=20.0)

    args = parser.parse_args()
    if not 0 < args.retrieval_timeout <= 180:
        parser.error("--retrieval-timeout must be >0 and <=180")
    if args.limit is not None and args.limit <= 0:
     parser.error("--limit must be positive")

    if args.delay < 0:

        parser.error(
            "--delay must be non-negative"
        )

    if args.rerank_timeout <= 0:

        parser.error(
            "--rerank-timeout must be positive"
        )

    if args.question_timeout <= 0:

        parser.error(
            "--question-timeout must be positive"
        )

    successful = run_benchmark(args)

    if not successful:

        raise SystemExit(1)


if __name__ == "__main__":

    main()