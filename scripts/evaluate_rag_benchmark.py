import argparse
import csv
import hashlib
import json
import re
import time

from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from dotenv import load_dotenv
from google.genai import errors
from scripts.rewrite_benchmark_contract import validate_rewrite, verify_manifest_trace

from app.services.evaluation.gemini_judge import (
    DEFAULT_JUDGE_MODEL,
    GeminiJudge,
)

from app.services.evaluation.judge_prompt import (
    JUDGE_PROMPT_VERSION,
)

from app.services.evaluation.metrics import (
    MetricCalculator,
)


METRIC_NAMES = [
    "faithfulness",
    "answer_relevance",
    "answer_completeness",
    "citation_correctness",
    "citation_coverage",
    "context_relevance",
]

EVALUATOR_VERSION = "semantic-evaluator-v1"


def utc_now():

    return datetime.now(timezone.utc).isoformat()


def file_sha256(path: Path):

    return hashlib.sha256(
        path.read_bytes()
    ).hexdigest()


def read_json(path: Path):

    return json.loads(
        path.read_text(encoding="utf-8")
    )


def write_json(path: Path, payload):

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    temporary = path.with_suffix(".tmp")

    temporary.write_text(
        json.dumps(
            payload,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        ),
        encoding="utf-8",
    )

    temporary.replace(path)


def validate_trace(
    trace: dict,
    row: dict,
    question: dict,
    corpus_scope: dict,
    rewrite_config: dict | None = None,
):

    if trace["schema_version"] != "rag-trace-v1":
        raise ValueError(
            "Unsupported trace schema"
        )

    query = question["question"]

    if (
        trace["request"]["query"] != query
        or trace["context"]["query"] != query
        or trace["response"]["query"] != query
    ):
        raise ValueError(
            "Question mismatch in trace"
        )

    validate_rewrite(trace, query, rewrite_config)

    request_ids = [
        trace["retrieval"]["request_id"],
        trace["context"]["request_id"],
        trace["response"]["request_id"],
        trace["response"]["generation"]["request_id"],
        row["request_id"],
    ]

    if len(set(request_ids)) != 1:
        raise ValueError(
            "Request ID mismatch"
        )

    if trace["corpus_scope"] != corpus_scope:
        raise ValueError(
            "Corpus scope mismatch"
        )

    if (
        trace["response"]["status"]
        != row["actual_status"]
    ):
        raise ValueError(
            "Answer status mismatch"
        )


def build_report(
    manifest,
    records,
    configuration,
):

    evaluated = [
        row for row in records
        if row["evaluation_status"] == "evaluated"
    ]

    metric_summary = {}

    for name in METRIC_NAMES:

        values = [
            row["metrics"][name]
            for row in evaluated
            if row["metrics"].get(name) is not None
        ]

        metric_summary[name] = {
            "mean": (
                round(mean(values), 4)
                if values
                else None
            ),
            "evaluated_questions": len(values),
        }

    # Abstentions are evaluated separately from
    # successful answer quality.

    expected_unanswerable = [
        row for row in records
        if not row["expected_answerable"]
    ]

    correct_abstentions = sum(
        row["actual_status"] == "abstained"
        for row in expected_unanswerable
    )

    abstention_accuracy = (
        round(
            correct_abstentions
            / len(expected_unanswerable),
            4,
        )
        if expected_unanswerable
        else None
    )

    expected_answerable = [
        row for row in records
        if row["expected_answerable"]
    ]

    answered_expected = sum(
        row["actual_status"] == "success"
        for row in expected_answerable
    )

    answerable_success_rate = (
        round(
            answered_expected
            / len(expected_answerable),
            4,
        )
        if expected_answerable
        else None
    )

    failed = sum(
        row["evaluation_status"] == "evaluation_error"
        for row in records
    )

    pending = sum(
        row["evaluation_status"] == "pending"
        for row in records
    )

    skipped = sum(
        row["evaluation_status"] == "not_applicable"
        for row in records
    )

    judge_latencies = [
        row["judge_latency_ms"]
        for row in evaluated
    ]

    known_usage = [
        row["judge_usage"]["total_token_count"]
        for row in evaluated
        if row["judge_usage"].get(
            "total_token_count"
        ) is not None
    ]

    status = (
        "incomplete"
        if pending
        else "complete_with_errors"
        if failed
        else "complete"
    )

    return {

        "evaluator_version": EVALUATOR_VERSION,

        "benchmark_run_id": manifest["run_id"],

        "dataset_version": manifest["dataset_version"],

        "dataset_review_status": (
            manifest["dataset_review_status"]
        ),

        "split": manifest["split"],

        "completed_at": utc_now(),

        "status": status,

        "configuration": configuration,

        "pipeline_configuration": (
            manifest["configuration"]
        ),

        "summary": {

            "total_questions": len(records),

            "semantically_evaluated": len(evaluated),

            "not_applicable": skipped,

            "evaluation_errors": failed,

            "pending_questions": pending,

            "expected_unanswerable_questions": len(
                expected_unanswerable
            ),

            "correct_abstentions": correct_abstentions,

            "abstention_accuracy": abstention_accuracy,

            "answerable_success_rate": (
                answerable_success_rate
            ),

            "average_judge_latency_ms": (
                round(mean(judge_latencies), 3)
                if judge_latencies
                else None
            ),

            "known_judge_total_tokens": sum(
                known_usage
            ),

            "evaluated_with_unknown_usage": (
                len(evaluated) - len(known_usage)
            ),

            "metrics": metric_summary,
        },
    }


def write_csv(
    path: Path,
    records: list[dict],
):

    fields = [
        "question_id",
        "question",
        "expected_answerable",
        "actual_status",
        "evaluation_status",
        "retrieval_strategy",
        "generator_model",
        "judge_model",
        "pipeline_latency_ms",
        "judge_latency_ms",
        *METRIC_NAMES,
        "claim_count",
        "supported_claim_count",
        "unsupported_claim_count",
        "contradicted_claim_count",
        "error_type",
    ]

    temporary = path.with_suffix(".tmp")

    with temporary.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=fields,
        )

        writer.writeheader()

        for record in records:

            combined = {
                **record,
                **(record.get("metrics") or {}),
            }

            writer.writerow({
                key: combined.get(key)
                for key in fields
            })

    temporary.replace(path)


def main():

    load_dotenv(override=False)

    parser = argparse.ArgumentParser(
        description="Evaluate saved RAG benchmark answers"
    )

    parser.add_argument(
        "--run-dir",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--model",
        default=DEFAULT_JUDGE_MODEL,
    )

    parser.add_argument(
        "--delay",
        type=float,
        default=30.0,
    )

    parser.add_argument(
        "--allow-draft",
        action="store_true",
    )

    args = parser.parse_args()

    if args.delay < 0:
        parser.error("Delay cannot be negative")

    if not re.fullmatch(
        r"[a-zA-Z0-9._-]+",
        args.model,
    ):
        parser.error("Invalid model name")

    # --------------------------------------------
    # 1. Load benchmark manifest
    # --------------------------------------------

    run_dir = args.run_dir.resolve()

    manifest_path = run_dir / "manifest.json"

    manifest = read_json(manifest_path)

    if manifest["status"] not in {
        "complete",
        "complete_with_errors",
    }:
        raise RuntimeError(
            "Benchmark run has not finished"
        )

    dataset_path = Path(
        manifest["dataset_path"]
    ).resolve()

    if file_sha256(dataset_path) != (
        manifest["dataset_sha256"]
    ):
        raise RuntimeError(
            "Dataset changed after benchmark execution"
        )

    dataset = read_json(dataset_path)

    if (
        dataset["dataset_version"]
        != manifest["dataset_version"]
    ):
        raise RuntimeError(
            "Dataset version mismatch"
        )

    # --------------------------------------------
    # Validate dataset lifecycle and evaluation split
    # --------------------------------------------

    review_status = dataset.get("review_status")
    evaluation_split = manifest["split"]

    if review_status not in {"draft", "reviewed", "frozen"}:
        raise RuntimeError(
            f"Unsupported dataset review status: {review_status}"
        )

    if evaluation_split not in {"dev", "test"}:
        raise RuntimeError(
            f"Unsupported evaluation split: {evaluation_split}"
        )

    if review_status != manifest["dataset_review_status"]:
        raise RuntimeError(
            "Dataset review status does not match benchmark manifest"
        )

    selected_questions = [
        question
        for question in dataset["questions"]
        if question["split"] == evaluation_split
    ]

    if not selected_questions:
        raise RuntimeError(
            "No questions found for evaluation split"
        )

    unreviewed_questions = [
        question["id"]
        for question in selected_questions
        if question.get("reviewed") is not True
    ]

    if evaluation_split == "test":

        if review_status != "frozen":
            raise RuntimeError(
                "Test evaluation requires a frozen dataset"
            )

        if manifest.get("draft_run") is not False:
            raise RuntimeError(
                "Draft benchmark runs cannot be used "
                "for held-out test evaluation"
            )

        if unreviewed_questions:
            raise RuntimeError(
                "Test dataset contains unreviewed questions: "
                + ", ".join(unreviewed_questions)
            )

    elif (
        review_status == "draft"
        or unreviewed_questions
    ) and not args.allow_draft:
        raise RuntimeError(
            "Draft datasets and unreviewed questions "
            "require explicitly allowed dev evaluation"
        )

    questions = {
        question["id"]: question
        for question in dataset["questions"]
    }

    # --------------------------------------------
    # 2. Configure evaluation output location
    # --------------------------------------------

    output_dir = (
        run_dir
        / "semantic_evaluation"
        / f"{args.model}-{JUDGE_PROMPT_VERSION}"
    )

    assessment_dir = output_dir / "assessments"

    assessment_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    configuration = {

        "judge_model": args.model,

        "judge_prompt_version": JUDGE_PROMPT_VERSION,

        "evaluator_version": EVALUATOR_VERSION,

        "temperature": 0.0,

        "dataset_sha256": manifest["dataset_sha256"],

        "benchmark_manifest_sha256": file_sha256(
            manifest_path
        ),
    }

    config_path = output_dir / "configuration.json"

    if config_path.exists():

        if read_json(config_path) != configuration:
            raise RuntimeError(
                "Existing evaluation configuration "
                "does not match this run"
            )

    else:

        write_json(
            config_path,
            configuration,
        )

    records = []

    seen_question_ids = set()

    # --------------------------------------------
    # 3. Validate benchmark inputs
    # --------------------------------------------

    rewrite_config = manifest["configuration"].get("query_rewriting")

    for row in manifest["results"]:

        question_id = row["question_id"]

        if not re.fullmatch(
            r"[a-zA-Z0-9_-]+",
            question_id,
        ):
            raise ValueError(
                "Invalid question ID"
            )

        if question_id in seen_question_ids:
            raise ValueError(
                "Duplicate question ID"
            )

        seen_question_ids.add(question_id)

        question = questions[question_id]

        if (
            question["question"] != row["question"]
            or question["split"] != manifest["split"]
        ):
            raise ValueError(
                "Dataset and benchmark mismatch"
            )

        record = {

            "question_id": question_id,

            "question": question["question"],

            "expected_answerable": question["answerable"],

            "actual_status": row["actual_status"],

            "retrieval_strategy": row.get(
                "retrieval_strategy"
            ),

            "generator_model": row.get("model"),

            "judge_model": args.model,

            "pipeline_latency_ms": row.get(
                "total_latency_ms"
            ),

            "evaluation_status": "pending",

            "metrics": None,

            "trace_sha256": None,
        }

        if row["actual_status"] in {
            "success",
            "abstained",
        }:

            trace_path = Path(
                row["trace_file"]
            ).resolve()

            if not trace_path.is_relative_to(
                (run_dir / "traces").resolve()
            ):
                raise RuntimeError(
                    "Trace is outside the benchmark run"
                )

            trace = read_json(trace_path)

            validate_trace(
                trace=trace,
                row=row,
                question=question,
                corpus_scope=manifest["corpus_scope"],
                rewrite_config=rewrite_config,
            )

            verify_manifest_trace(trace, row, question["question"], rewrite_config, trace_path)
            record["trace_file"] = str(trace_path)

            record["trace_sha256"] = file_sha256(
                trace_path
            )

        # ----------------------------------------
        # Resume previous successful assessments
        # ----------------------------------------

        assessment_path = (
            assessment_dir / f"{question_id}.json"
        )

        if assessment_path.exists():

            saved = read_json(
                assessment_path
            )

            if (
                saved["trace_sha256"]
                != record["trace_sha256"]
            ):
                raise RuntimeError(
                    f"Trace changed for {question_id}"
                )

            if saved["evaluation_status"] in {
                "evaluated",
                "not_applicable",
            }:

                record = saved

        records.append(record)

    print("=" * 65)
    print("RAG SEMANTIC BENCHMARK")
    print("=" * 65)

    print("Benchmark:", manifest["run_id"])
    print("Judge:", args.model)
    print("Questions:", len(records))

    # --------------------------------------------
    # 4. Execute judge
    # --------------------------------------------

    judge = None

    previous_call_started = None

    try:

        for record in records:

            question_id = record["question_id"]

            assessment_path = (
                assessment_dir / f"{question_id}.json"
            )

            if record["evaluation_status"] in {
                "evaluated",
                "not_applicable",
            }:

                print(
                    f"{question_id}: resumed"
                )

                continue

            if record["actual_status"] != "success":

                record["evaluation_status"] = (
                    "not_applicable"
                )

                record["skip_reason"] = (
                    "No successful answer to evaluate"
                )

                write_json(
                    assessment_path,
                    record,
                )

                print(
                    f"{question_id}: "
                    f"{record['actual_status']}"
                )

                continue

            question = questions[question_id]

            trace_path = Path(
                record["trace_file"]
            )

            if (
                file_sha256(trace_path)
                != record["trace_sha256"]
            ):
                raise RuntimeError(
                    "Trace changed during evaluation"
                )

            trace = read_json(trace_path)

            # Respect a minimum interval between
            # judge API calls.

            if previous_call_started is not None:

                elapsed = (
                    time.monotonic()
                    - previous_call_started
                )

                time.sleep(
                    max(
                        0.0,
                        args.delay - elapsed,
                    )
                )

            if judge is None:

                judge = GeminiJudge(
                    model=args.model,
                )

            stop_run = True

            try:

                previous_call_started = (
                    time.monotonic()
                )

                evaluation = judge.evaluate(

                    question=question["question"],

                    answer=trace["response"]["answer"],

                    reference_facts=question[
                        "reference_facts"
                    ],

                    passages=trace["context"][
                        "passages"
                    ],
                )

                metrics = MetricCalculator.calculate(
                    evaluation.result
                )

                record.update({

                    "evaluation_status": "evaluated",

                    "metrics": metrics.model_dump(
                        mode="json"
                    ),

                    "judge_assessment": (
                        evaluation.result.model_dump(
                            mode="json"
                        )
                    ),

                    "judge_latency_ms": (
                        evaluation.latency_ms
                    ),

                    "judge_usage": evaluation.usage,

                    "raw_judge_response": (
                        evaluation.raw_response
                    ),

                    "evaluated_at": utc_now(),
                })

                print(
                    f"{question_id}: "
                    f"faithfulness={metrics.faithfulness} | "
                    f"completeness={metrics.answer_completeness}"
                )

            except errors.APIError as exc:

                record.update({

                    "evaluation_status": (
                        "evaluation_error"
                    ),

                    "error_type": type(exc).__name__,

                    "http_status": exc.code,
                })

                print(
                    f"{question_id}: HTTP {exc.code}"
                )

                # Avoid repeatedly calling an unavailable
                # or improperly configured provider.

                stop_run = exc.code in {
                400,
                401,
                403,
                404,
                429,
                    }

            except Exception as exc:

                record.update({

                    "evaluation_status": (
                        "evaluation_error"
                    ),

                    "error_type": type(exc).__name__,
                })

                print(
                    f"{question_id}: "
                    f"{type(exc).__name__}"
                )

            # Save immediately after each evaluation.

            write_json(
                assessment_path,
                record,
            )

            report = build_report(
                manifest,
                records,
                configuration,
            )

            write_json(
                output_dir / "evaluation_report.json",
                report,
            )

            write_csv(
                output_dir / "scores.csv",
                records,
            )

            if stop_run:
                print(
                    "Evaluation paused. "
                    "Run the same command to resume."
                )
                break

    finally:

        if judge is not None:
            judge.close()

        report = build_report(
            manifest,
            records,
            configuration,
        )

        write_json(
            output_dir / "evaluation_report.json",
            report,
        )

        write_csv(
            output_dir / "scores.csv",
            records,
        )

    print("\n" + "=" * 65)
    print("EVALUATION SUMMARY")
    print("=" * 65)

    print(
        json.dumps(
            report["summary"],
            indent=2,
        )
    )

    print("\nStatus:", report["status"])
    print("Results:", output_dir)


if __name__ == "__main__":
    main()