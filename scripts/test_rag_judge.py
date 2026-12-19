import argparse
import json

from pathlib import Path

from dotenv import load_dotenv

from app.services.evaluation.gemini_judge import (
    DEFAULT_JUDGE_MODEL,
    GeminiJudge,
)

from app.services.evaluation.metrics import (
    MetricCalculator,
)


def main():

    load_dotenv(override=False)

    parser = argparse.ArgumentParser(
        description="Test RAG answer evaluation"
    )

    parser.add_argument(
        "--trace",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--question-id",
        required=True,
    )

    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path(
            "data/evaluation/rag/datasets/"
            "rag_ground_truth_v1.json"
        ),
    )

    parser.add_argument(
        "--model",
        default=DEFAULT_JUDGE_MODEL,
    )

    args = parser.parse_args()

    # --------------------------------------------
    # Load evaluation trace and ground truth
    # --------------------------------------------

    trace = json.loads(
        args.trace.read_text(
            encoding="utf-8"
        )
    )

    dataset = json.loads(
        args.dataset.read_text(
            encoding="utf-8"
        )
    )

    if trace["schema_version"] != "rag-trace-v1":
        raise ValueError(
            "Unsupported trace schema"
        )

    question = next(
        (
            item
            for item in dataset["questions"]
            if item["id"] == args.question_id
        ),
        None,
    )

    if question is None:
        raise ValueError(
            "Question not found in dataset"
        )

    if question["question"] != trace["request"]["query"]:
        raise ValueError(
            "Dataset question and trace query differ"
        )

    if not question["answerable"]:
        raise ValueError(
            "Use an answerable question for this test"
        )

    if trace["response"]["status"] != "success":
        raise ValueError(
            "Only successful answers are evaluated "
            "by this test"
        )

    # --------------------------------------------
    # Initialize judge
    # --------------------------------------------

    judge = GeminiJudge(
        model=args.model,
    )

    try:

        print("=" * 65)
        print("CYBERSHIELD AI - RAG JUDGE TEST")
        print("=" * 65)

        print("Judge model:", args.model)

        print(
            "Question:",
            question["question"],
        )

        print(
            "Generator:",
            trace["response"]["generation"]["model"],
        )

        print(
            "\nGenerated answer:\n",
            trace["response"]["answer"],
        )

        # ----------------------------------------
        # Judge the saved answer
        # ----------------------------------------

        evaluation = judge.evaluate(
            question=question["question"],
            answer=trace["response"]["answer"],
            reference_facts=question["reference_facts"],
            passages=trace["context"]["passages"],
        )

        metrics = MetricCalculator.calculate(
            evaluation.result
        )

        # ----------------------------------------
        # Print semantic assessments
        # ----------------------------------------

        print("\n" + "=" * 65)
        print("JUDGE ASSESSMENTS")
        print("=" * 65)

        print(
            evaluation.result.model_dump_json(
                indent=2
            )
        )

        # ----------------------------------------
        # Print metrics
        # ----------------------------------------

        print("\n" + "=" * 65)
        print("EVALUATION METRICS")
        print("=" * 65)

        print(
            metrics.model_dump_json(
                indent=2
            )
        )

        print("\nJUDGE DIAGNOSTICS")

        print(
            json.dumps(
                {
                    "model": evaluation.model,
                    "prompt_version": (
                        evaluation.prompt_version
                    ),
                    "latency_ms": evaluation.latency_ms,
                    "usage": evaluation.usage,
                    "dataset_review_status": (
                        dataset.get("review_status")
                    ),
                },
                indent=2,
            )
        )

    finally:
        judge.close()


if __name__ == "__main__":
    main()