from pathlib import Path

from app.services.ingestion.pdf_inspector import (
    PDFInspector,
)


RAW_DATA_DIR = Path("data/raw")

OUTPUT_DIR = Path(
    "data/processed/inspection"
)


def main() -> None:

    inspector = PDFInspector()

    pdf_files = sorted(
        path
        for path in RAW_DATA_DIR.rglob("*")
        if path.is_file()
        and path.suffix.lower() == ".pdf"
    )

    if not pdf_files:

        print("No PDF files found in data/raw")

        return

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    print(f"Found {len(pdf_files)} PDF files")

    for file_path in pdf_files:

        print("\n" + "=" * 70)

        print(f"Inspecting: {file_path.name}")

        try:

            result = inspector.inspect_document(
                file_path
            )

            print(
                f"Total pages: {result.total_pages}"
            )

            print(
                f"Text-rich: {result.text_rich_pages}"
            )

            print(
                f"Image-based: {result.image_based_pages}"
            )

            print(
                f"Mixed: {result.mixed_pages}"
            )

            print(
                f"Low-content: {result.low_content_pages}"
            )

            print("\nPage-level inspection:")

            for page in result.pages:

                print(
                    f"Page {page.page_number:03d} | "
                    f"Chars: {page.native_text_characters:05d} | "
                    f"Images: {page.has_raster_images} | "
                    f"Type: {page.page_type.value}"
                )

            relative_path = file_path.relative_to(
                RAW_DATA_DIR
            )

            output_path = (
                OUTPUT_DIR / relative_path
            ).with_suffix(".inspection.json")

            output_path.parent.mkdir(
                parents=True,
                exist_ok=True,
            )

            output_path.write_text(
                result.model_dump_json(indent=2),
                encoding="utf-8",
            )

            print(
                f"\nReport saved: {output_path}"
            )

        except Exception as error:

            print(
                f"Inspection failed: {error}"
            )


if __name__ == "__main__":

    main()