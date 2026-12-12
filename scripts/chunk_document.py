import argparse
import json

from pathlib import Path

from app.services.ingestion.document_chunker import (
    DocumentChunker,
)


def main():

    parser = argparse.ArgumentParser(
        description="Chunk an extracted PDF"
    )

    parser.add_argument(
        "--document-dir",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--max-tokens",
        type=int,
        default=384,
    )

    parser.add_argument(
        "--output-dir",
        type=Path,
    )

    args = parser.parse_args()

    output_dir = args.output_dir or (
        args.document_dir
        / "chunking"
        / f"hybrid-{args.max_tokens}"
    )

    print(
        "Loading tokenizer and chunking document...",
        flush=True,
    )

    chunker = DocumentChunker(
        max_tokens=args.max_tokens
    )

    report = chunker.process(
        document_dir=args.document_dir,
        output_dir=output_dir,
    )

    print(
        f"Output: {output_dir.resolve()}"
    )

    print(
        json.dumps(report, indent=2)
    )

    if not report["quality_gate_passed"]:

        raise SystemExit(
            "Chunking requires review. "
            "See the report and rejected.jsonl."
        )


if __name__ == "__main__":
    main()