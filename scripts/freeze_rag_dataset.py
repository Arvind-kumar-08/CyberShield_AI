import argparse
import hashlib
import json

from pathlib import Path

from scripts.run_rag_benchmark import load_dataset


DATASET_PATH = Path(
    "data/evaluation/rag/datasets/"
    "rag_ground_truth_v2.json"
)


def freeze_dataset(path: Path) -> None:

    # Validate using the existing benchmark loader.

    dataset, original_hash = load_dataset(path)

    if dataset.get("dataset_version") != (
        "rag-ground-truth-v2"
    ):
        raise ValueError(
            "Expected dataset version v2"
        )

    questions = dataset["questions"]

    # Ensure every question belongs to the test split.

    if any(
        question["split"] != "test"
        for question in questions
    ):
        raise ValueError(
            "Frozen dataset must contain only test questions"
        )

    # Ensure all questions have been reviewed.

    unreviewed = [
        question["id"]
        for question in questions
        if question.get("reviewed") is not True
    ]

    if unreviewed:
        raise ValueError(
            f"Unreviewed questions: {unreviewed}"
        )

    review_status = dataset.get("review_status")

    if review_status == "frozen":

        print("Dataset is already frozen.")
        print(f"SHA256: {original_hash}")
        return

    if review_status != "reviewed":

        raise ValueError(
            "Dataset must be reviewed before freezing"
        )

    # Freeze dataset without changing questions,
    # reference facts or evidence.

    dataset["review_status"] = "frozen"

    temp_path = path.with_suffix(".json.tmp")

    temp_path.write_text(
        json.dumps(
            dataset,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        ) + "\n",
        encoding="utf-8",
    )

    # Atomic file replacement.

    temp_path.replace(path)

    dataset_hash = hashlib.sha256(
        path.read_bytes()
    ).hexdigest()

    answerable_count = sum(
        question["answerable"]
        for question in questions
    )

    unanswerable_count = (
        len(questions) - answerable_count
    )

    print("=" * 65)
    print("RAG DATASET FREEZING REPORT")
    print("=" * 65)

    print(f"Dataset: {path}")
    print(f"Version: {dataset['dataset_version']}")
    print(f"Status: {dataset['review_status']}")
    print(f"Total questions: {len(questions)}")
    print(f"Answerable: {answerable_count}")
    print(f"Unanswerable: {unanswerable_count}")
    print(f"Previous SHA256: {original_hash}")
    print(f"Frozen SHA256: {dataset_hash}")

    print("\nDataset frozen successfully.")


def main():

    parser = argparse.ArgumentParser(
        description="Freeze reviewed RAG test dataset"
    )

    parser.add_argument(
        "--dataset",
        type=Path,
        default=DATASET_PATH,
    )

    parser.add_argument(
        "--confirm-reviewed",
        action="store_true",
        help="Confirm that reference facts and evidence are approved",
    )

    args = parser.parse_args()

    if not args.confirm_reviewed:
        parser.error(
            "Review the questions and evidence before "
            "passing --confirm-reviewed"
        )

    freeze_dataset(args.dataset)


if __name__ == "__main__":

    main()