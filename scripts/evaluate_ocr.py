import argparse
import json
import unicodedata

from pathlib import Path

from jiwer import (
    process_characters,
    process_words,
)


OUTPUT_DIR = Path(
    "data/evaluation/ocr/results"
)


def normalize_text(text: str) -> str:

    text = unicodedata.normalize(
        "NFC",
        text,
    )

    return " ".join(
        text.split()
    )


def evaluate_critical_fields(
    prediction: str,
    critical_fields: list[str],
) -> dict:

    prediction = normalize_text(
        prediction
    )

    results = []

    for field in critical_fields:

        normalized_field = normalize_text(
            field
        )

        if not normalized_field:
            continue

        matched = (
            normalized_field in prediction
        )

        results.append({
            "expected_text": field,
            "matched": matched,
        })

    total = len(results)

    correct = sum(
        result["matched"]
        for result in results
    )

    return {
        "total_fields": total,
        "correct_fields": correct,
        "accuracy": (
            correct / total
            if total
            else None
        ),
        "fields": results,
    }


def evaluate(
    reference: str,
    prediction: str,
    critical_fields: list[str] | None = None,
) -> dict:

    reference = normalize_text(
        reference
    )

    prediction = normalize_text(
        prediction
    )

    if not reference:

        raise ValueError(
            "Ground truth cannot be empty"
        )

    character_result = process_characters(
        reference,
        prediction,
    )

    word_result = process_words(
        reference,
        prediction,
    )

    return {
        "cer": character_result.cer,

        "wer": word_result.wer,

        "character_errors": {
            "substitutions": (
                character_result.substitutions
            ),
            "deletions": (
                character_result.deletions
            ),
            "insertions": (
                character_result.insertions
            ),
        },

        "word_errors": {
            "substitutions": (
                word_result.substitutions
            ),
            "deletions": (
                word_result.deletions
            ),
            "insertions": (
                word_result.insertions
            ),
        },

        "reference_characters": len(
            reference
        ),

        "predicted_characters": len(
            prediction
        ),

        "reference_words": len(
            reference.split()
        ),

        "predicted_words": len(
            prediction.split()
        ),

        "critical_text": (
            evaluate_critical_fields(
                prediction,
                critical_fields or [],
            )
        ),
    }


def evaluate_prediction(
    prediction_path: Path,
    reference: str,
    critical_fields: list[str],
) -> dict:

    output = json.loads(
        prediction_path.read_text(
            encoding="utf-8"
        )
    )

    result = output["result"]

    metrics = evaluate(
        reference=reference,
        prediction=result["extracted_text"],
        critical_fields=critical_fields,
    )

    return {
        "source_file": output["source_file"],

        "source_content_hash": (
            output["source_content_hash"]
        ),

        "page_number": result["page_number"],

        "device": result["device"],

        "dpi": output["dpi"],

        "engine_version": (
            result["engine_version"]
        ),

        "runtime_version": (
            result["runtime_version"]
        ),

        "mean_confidence": (
            result["mean_confidence"]
        ),

        "ocr_latency_ms": (
            result["processing_time_ms"]
        ),

        "prediction_path": (
            prediction_path.as_posix()
        ),

        "metrics": metrics,
    }


def main() -> None:

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--reference",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--prediction",
        type=Path,
        required=True,
        action="append",
    )

    parser.add_argument(
        "--critical-fields",
        type=Path,
    )

    args = parser.parse_args()

    reference = args.reference.read_text(
        encoding="utf-8"
    )

    critical_fields = []

    if args.critical_fields:

        critical_fields = [
            line.strip()
            for line in (
                args.critical_fields.read_text(
                    encoding="utf-8"
                ).splitlines()
            )
            if line.strip()
        ]

    evaluations = []

    for prediction_path in args.prediction:

        result = evaluate_prediction(
            prediction_path=prediction_path,
            reference=reference,
            critical_fields=critical_fields,
        )

        evaluations.append(result)

    # All predictions must represent the same
    # source document and physical page.

    source_pages = {
        (
            item["source_content_hash"],
            item["page_number"],
        )
        for item in evaluations
    }

    if len(source_pages) != 1:

        raise ValueError(
            "Predictions refer to different "
            "documents or pages"
        )

    report = {
        "reference": args.reference.as_posix(),
        "evaluations": evaluations,
    }

    if len(evaluations) == 2:

        first, second = evaluations

        first_latency = first[
            "ocr_latency_ms"
        ]

        second_latency = second[
            "ocr_latency_ms"
        ]

        report["comparison"] = {
            "first_device": first["device"],

            "second_device": second["device"],

            "latency_ratio": (
                first_latency / second_latency
                if second_latency > 0
                else None
            ),

            "cer_difference": (
                second["metrics"]["cer"]
                - first["metrics"]["cer"]
            ),

            "wer_difference": (
                second["metrics"]["wer"]
                - first["metrics"]["wer"]
            ),
        }

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    first_result = evaluations[0]

    output_path = OUTPUT_DIR / (
        f"evaluation_"
        f"{first_result['source_content_hash'][:12]}_"
        f"page_{first_result['page_number']:04d}.json"
    )

    output_path.write_text(
        json.dumps(
            report,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print("\n" + "=" * 60)

    print("OCR ACCURACY EVALUATION")

    for item in evaluations:

        metrics = item["metrics"]

        print(
            f"\nDevice: {item['device']}"
        )

        print(
            f"CER: {metrics['cer']:.2%}"
        )

        print(
            f"WER: {metrics['wer']:.2%}"
        )

        print(
            f"OCR latency: "
            f"{item['ocr_latency_ms']:.2f} ms"
        )

        critical_accuracy = metrics[
            "critical_text"
        ]["accuracy"]

        if critical_accuracy is not None:

            print(
                f"Critical text accuracy: "
                f"{critical_accuracy:.2%}"
            )

    print(
        f"\nEvaluation saved: {output_path}"
    )


if __name__ == "__main__":

    main()