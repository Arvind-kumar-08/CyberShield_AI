import argparse

from pathlib import Path

from app.services.ingestion.docling_extractor import (
    DoclingExtractor,
)


def main() -> None:

    parser = argparse.ArgumentParser(
        description="Extract PDF text and layout"
    )

    parser.add_argument(
        "--file",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--mode",
        choices=["mixed", "scanned"],
        default="mixed",
    )

    parser.add_argument(
        "--threads",
        type=int,
        default=4,
    )

    parser.add_argument(
        "--page-range",
        nargs=2,
        type=int,
        metavar=("START", "END"),
    )

    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("data/processed/docling"),
    )

    args = parser.parse_args()

    page_range = (
        tuple(args.page_range)
        if args.page_range
        else None
    )

    print(
        f"Extracting {args.file} | "
        f"mode={args.mode} | CPU",
        flush=True,
    )

    # Initialize extraction service
    extractor = DoclingExtractor(
        mode=args.mode,
        threads=args.threads,
    )

    # Execute document extraction
    output = extractor.extract(
        source=args.file,
        output_root=args.output_dir,
        page_range=page_range,
    )

    print(
        f"Extraction complete: {output.resolve()}"
    )

    print(
        (output / "manifest.json").read_text(
            encoding="utf-8"
        )
    )


if __name__ == "__main__":
    main()