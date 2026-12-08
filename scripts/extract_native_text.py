from pathlib import Path

from app.services.ingestion.native_text_extractor import (
    NativeTextExtractor,
)


RAW_DATA_DIR = Path("data/raw")

OUTPUT_DIR = Path(
    "data/processed/native_text"
)


def main() -> None:

    extractor = NativeTextExtractor()

    pdf_files = sorted(
        path
        for path in RAW_DATA_DIR.rglob("*")
        if path.is_file()
        and path.suffix.lower() == ".pdf"
    )

    if not pdf_files:

        print("No PDF files found")

        return

    failed_count = 0

    for file_path in pdf_files:

        print("\n" + "=" * 70)

        print(f"Extracting: {file_path.name}")

        try:

            result = extractor.extract_document(
                file_path
            )

            relative_path = file_path.relative_to(
                RAW_DATA_DIR
            )

            output_path = (
                OUTPUT_DIR / relative_path
            ).with_suffix(".native.json")

            output_path.parent.mkdir(
                parents=True,
                exist_ok=True,
            )

            output_path.write_text(
                result.model_dump_json(indent=2),
                encoding="utf-8",
            )

            heading_count = sum(
                block.block_type.value
                == "heading_candidate"
                for page in result.pages
                for block in page.blocks
            )

            print(
                f"Total pages: {result.total_pages}"
            )

            print(
                f"Pages with text: "
                f"{result.pages_with_text}"
            )

            print(
                f"OCR candidates: "
                f"{result.pages_requiring_ocr}"
            )

            print(
                f"Heading candidates: {heading_count}"
            )

            print(
                f"Content hash: {result.content_hash}"
            )

            print(
                f"Report saved: {output_path}"
            )

        except Exception as error:

            failed_count += 1

            print(f"Extraction failed: {error}")

    print("\nExtraction batch completed")

    print(f"Successful: {len(pdf_files) - failed_count}")

    print(f"Failed: {failed_count}")

    if failed_count:
        raise SystemExit(1)


if __name__ == "__main__":

    main()
    