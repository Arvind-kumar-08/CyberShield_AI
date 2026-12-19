import argparse
import csv
import json

from itertools import product
from math import log2
from pathlib import Path
from statistics import mean

from scripts.weighted_rrf import weighted_rrf


EVAL_DIR = Path("data/evaluation/retrieval")

QUESTIONS_PATH = EVAL_DIR / "questions.json"

OUTPUT_DIR = EVAL_DIR / "tuning"

DENSE_WEIGHTS = [0.5, 0.6, 0.7, 0.8, 0.9]

RRF_CONSTANTS = [10, 30, 60]

CANDIDATE_SIZES = [10, 20, 40]

TOP_K_VALUES = [5, 10]


def load_json(path: Path):
    return json.loads(
        path.read_text(encoding="utf-8-sig")
    )


def load_questions():

    questions = load_json(QUESTIONS_PATH)

    dev_questions = {
        item["id"]: item
        for item in questions
        if item["split"] == "dev"
    }

    if not dev_questions:
        raise ValueError("Development dataset is empty")

    for question_id, item in dev_questions.items():

        if not item.get("reviewed"):
            raise ValueError(
                f"{question_id} has not been reviewed"
            )

        if not item.get("relevant_chunks"):
            raise ValueError(
                f"{question_id} has no relevance labels"
            )

    return dev_questions


def load_candidates(
    report_path: Path,
    questions: dict,
):

    report = load_json(report_path)

    if report["split"] != "dev":
        raise ValueError(
            "Hyperparameter tuning must use dev data"
        )

    required_depth = max(CANDIDATE_SIZES)

    if report["top_k"] < required_depth:

        raise ValueError(
            "Report does not contain enough candidates. "
            f"Required depth: {required_depth}"
        )

    if report["candidate_k"] < required_depth:

        raise ValueError(
            "Candidate pool is too small"
        )

    candidates = {}

    for result in report["results"]:

        question_id = result["question_id"]

        method = result["method"]

        if method not in ("dense", "sparse"):
            continue

        if question_id not in questions:
            raise ValueError(
                f"Unexpected question: {question_id}"
            )

        if result["question"] != questions[
            question_id
        ]["question"]:

            raise ValueError(
                f"Question text mismatch: {question_id}"
            )

        rankings = result["retrieved_chunks"]

        if len(rankings) != len(set(rankings)):
            raise ValueError(
                f"Duplicate chunk IDs: {question_id}"
            )

        question_candidates = candidates.setdefault(
            question_id,
            {}
        )

        if method in question_candidates:
            raise ValueError(
                f"Duplicate result: {question_id}/{method}"
            )

        question_candidates[method] = rankings

    for question_id in questions:

        rankings = candidates.get(question_id, {})

        if not {"dense", "sparse"}.issubset(rankings):
            raise ValueError(
                f"Missing rankings: {question_id}"
            )

        if len(rankings["dense"]) < required_depth:
            raise ValueError(
                f"Insufficient dense results: {question_id}"
            )

    return candidates


def evaluate_ranking(
    retrieved: list[str],
    relevance: dict,
    top_k: int,
):

    retrieved = retrieved[:top_k]

    grades = [
        relevance.get(chunk_key, 0)
        for chunk_key in retrieved
    ]

    relevant_count = sum(
        grade > 0
        for grade in grades
    )

    total_relevant = sum(
        grade > 0
        for grade in relevance.values()
    )

    precision = relevant_count / top_k

    recall = (
        relevant_count / total_relevant
        if total_relevant
        else 0.0
    )

    reciprocal_rank = 0.0

    for rank, grade in enumerate(grades, start=1):

        if grade > 0:

            reciprocal_rank = 1 / rank

            break

    dcg = sum(
        (2 ** grade - 1) / log2(rank + 1)
        for rank, grade in enumerate(grades, start=1)
    )

    ideal_grades = sorted(
        relevance.values(),
        reverse=True
    )[:top_k]

    idcg = sum(
        (2 ** grade - 1) / log2(rank + 1)
        for rank, grade in enumerate(
            ideal_grades,
            start=1
        )
    )

    ndcg = dcg / idcg if idcg else 0.0

    return {
        "precision": precision,
        "recall": recall,
        "mrr": reciprocal_rank,
        "ndcg": ndcg,
        "hit_rate": float(relevant_count > 0),
        "direct_hit_rate": float(
            any(grade == 2 for grade in grades)
        ),
    }


def evaluate_configuration(
    questions: dict,
    candidates: dict,
    method: str,
    dense_weight: float,
    rrf_k: int,
    candidate_k: int,
    top_k: int,
):

    metrics = []

    sparse_weight = round(
        1 - dense_weight,
        2
    )

    for question_id, question in questions.items():

        rankings = candidates[question_id]

        dense = rankings["dense"][:candidate_k]

        sparse = rankings["sparse"][:candidate_k]

        if method == "dense":

            retrieved = dense[:top_k]

        elif method == "sparse":

            retrieved = sparse[:top_k]

        else:

            retrieved = weighted_rrf(
                dense_results=dense,
                sparse_results=sparse,
                dense_weight=dense_weight,
                sparse_weight=sparse_weight,
                rrf_k=rrf_k,
                top_k=top_k,
            )

        result = evaluate_ranking(
            retrieved=retrieved,
            relevance=question["relevant_chunks"],
            top_k=top_k,
        )

        metrics.append(result)

    averages = {
        key: mean(row[key] for row in metrics)
        for key in metrics[0]
    }

    return {
        "method": method,
        "dense_weight": dense_weight,
        "sparse_weight": sparse_weight,
        "rrf_k": rrf_k,
        "candidate_k": candidate_k,
        "top_k": top_k,
        **averages,
    }


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--report",
        type=Path,
        required=True
    )

    args = parser.parse_args()

    questions = load_questions()

    candidates = load_candidates(
        args.report,
        questions
    )

    results = []

    # Dense and sparse baselines

    for top_k in TOP_K_VALUES:

        for method, weight in [
            ("dense", 1.0),
            ("sparse", 0.0),
        ]:

            result = evaluate_configuration(
                questions=questions,
                candidates=candidates,
                method=method,
                dense_weight=weight,
                rrf_k=60,
                candidate_k=40,
                top_k=top_k,
            )

            results.append(result)

    # Weighted RRF grid search

    configurations = product(
        DENSE_WEIGHTS,
        RRF_CONSTANTS,
        CANDIDATE_SIZES,
        TOP_K_VALUES,
    )

    for weight, rrf_k, candidate_k, top_k in configurations:

        result = evaluate_configuration(
            questions=questions,
            candidates=candidates,
            method="hybrid",
            dense_weight=weight,
            rrf_k=rrf_k,
            candidate_k=candidate_k,
            top_k=top_k,
        )

        results.append(result)

    # Compare configurations separately for each top_k

    best_configurations = {}

    for top_k in TOP_K_VALUES:

        ranked = sorted(
            [
                row
                for row in results
                if row["top_k"] == top_k
            ],
            key=lambda row: (
                -row["ndcg"],
                -row["recall"],
                -row["precision"],
                row["method"] == "hybrid",
                row["candidate_k"],
            ),
        )

        best_configurations[str(top_k)] = {
            "best_overall": ranked[0],
            "best_hybrid": next(
                row for row in ranked
                if row["method"] == "hybrid"
            ),
            "dense_baseline": next(
                row for row in ranked
                if row["method"] == "dense"
            ),
        }

        print(f"\nTOP-{top_k} RESULTS")
        print("=" * 70)

        for row in ranked[:10]:

            print(
                f"{row['method']:8} | "
                f"dense={row['dense_weight']:.2f} | "
                f"rrf={row['rrf_k']:2} | "
                f"candidates={row['candidate_k']:2} | "
                f"nDCG={row['ndcg']:.4f} | "
                f"Recall={row['recall']:.4f}"
            )

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    json_path = OUTPUT_DIR / "tuning_results.json"

    json_path.write_text(
        json.dumps(
            {
                "split": "dev",
                "questions": len(questions),
                "candidate_report": str(args.report),
                "total_configurations": len(results),
                "best_configurations": best_configurations,
                "results": results,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    csv_path = OUTPUT_DIR / "tuning_results.csv"

    with csv_path.open(
        "w",
        newline="",
        encoding="utf-8"
    ) as csv_file:

        writer = csv.DictWriter(
            csv_file,
            fieldnames=list(results[0].keys()),
        )

        writer.writeheader()

        writer.writerows(results)

    print("\nTUNING COMPLETE")

    print(f"Configurations evaluated: {len(results)}")

    print(f"JSON: {json_path}")

    print(f"CSV: {csv_path}")


if __name__ == "__main__":
    main()