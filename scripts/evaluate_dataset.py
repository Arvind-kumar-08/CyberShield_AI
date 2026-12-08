import argparse
import json
from pathlib import Path

from scripts.evaluate_ocr import evaluate


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--manifest",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--engine",
        required=True,
    )

    parser.add_argument(
        "--predictions-dir",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    manifest = json.loads(
        args.manifest.read_text(encoding="utf-8")
    )

    results = []

    total_character_errors = 0
    total_word_errors = 0
    total_reference_characters = 0
    total_reference_words = 0

    for case in manifest["cases"]:
        page = case["page_number"]

        reference_path = (
            args.manifest.parent / case["reference"]
        )

        prediction_path = (
            args.predictions_dir
            / f"page_{page:04d}.ocr.json"
        )

        reference = reference_path.read_text(
            encoding="utf-8"
        )

        prediction = json.loads(
            prediction_path.read_text(encoding="utf-8")
        )

        if prediction["source_content_hash"] != manifest["source_content_hash"]:
            raise ValueError(
                f"Document hash mismatch: page {page}"
            )

        result = prediction["result"]

        if result["page_number"] != page:
            raise ValueError(
                f"Page number mismatch: page {page}"
            )

        critical_fields = case.get(
            "critical_fields", []
        )

        metrics = evaluate(
            reference,
            result["extracted_text"],
            critical_fields,
        )

        results.append({
            "page_number": page,
            "content_type": case["content_type"],
            "metrics": metrics,
            "mean_confidence": result.get(
                "mean_confidence"
            ),
            "processing_time_ms": result.get(
                "processing_time_ms"
            ),
        })

        total_character_errors += sum(
            metrics["character_errors"].values()
        )

        total_word_errors += sum(
            metrics["word_errors"].values()
        )

        total_reference_characters += metrics[
            "reference_characters"
        ]

        total_reference_words += metrics[
            "reference_words"
        ]

        print(
            f"Page {page}: "
            f"CER={metrics['cer']:.2%}, "
            f"WER={metrics['wer']:.2%}"
        )

    report = {
        "engine": args.engine,
        "source_content_hash": manifest[
            "source_content_hash"
        ],
        "evaluated_pages": len(results),
        "aggregate_cer": (
            total_character_errors
            / total_reference_characters
        ),
        "aggregate_wer": (
            total_word_errors
            / total_reference_words
        ),
        "pages": results,
    }

    output_dir = args.manifest.parent / "results"
    output_dir.mkdir(parents=True, exist_ok=True)

    output_path = (
        output_dir / f"{args.engine}_evaluation.json"
    )

    output_path.write_text(
        json.dumps(report, indent=2),
        encoding="utf-8",
    )

    print("\nDATASET EVALUATION")
    print(f"Engine: {args.engine}")
    print(f"Pages: {len(results)}")
    print(f"CER: {report['aggregate_cer']:.2%}")
    print(f"WER: {report['aggregate_wer']:.2%}")
    print(f"Report: {output_path}")


if __name__ == "__main__":
    main()