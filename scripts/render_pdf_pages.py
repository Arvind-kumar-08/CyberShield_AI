import argparse
from pathlib import Path
from time import perf_counter

import pymupdf

from app.schemas.image_processing import (
    DocumentRenderingResult,
    PreprocessingConfig,
    PreprocessingMode,
    RenderedPage,
    RenderingConfig,
)

from app.schemas.native_extraction import (
    NativeExtractionResult,
)

from app.services.ingestion.pdf_inspector import (
    PDFInspector,
    MAX_PDF_PAGES,
)

from app.services.ingestion.page_renderer import (
    PageRenderer,
)

from app.services.ingestion.image_preprocessor import (
    ImagePreprocessor,
)

from app.utils.hashing import calculate_file_hash


RAW_DATA_DIR = Path("data/raw")

NATIVE_TEXT_DIR = Path(
    "data/processed/native_text"
)

OUTPUT_DIR = Path(
    "data/processed/rendered_pages"
)

PIPELINE_VERSION = "page-render-v1"


def parse_arguments():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--dpi",
        type=int,
        default=300,
    )

    parser.add_argument(
        "--mode",
        choices=[
            mode.value
            for mode in PreprocessingMode
        ],
        default="grayscale",
    )

    parser.add_argument(
        "--denoise",
        action="store_true",
    )

    parser.add_argument(
        "--all-pages",
        action="store_true",
    )

    parser.add_argument(
        "--page",
        type=int,
        action="append",
    )

    parser.add_argument(
        "--file",
        type=str,
    )

    return parser.parse_args()


def select_pages(
    file_path: Path,
    content_hash: str,
    total_pages: int,
    args,
) -> list[int]:

    if args.page:

        selected = sorted(set(args.page))

        if any(
            page < 1 or page > total_pages
            for page in selected
        ):

            raise ValueError(
                "Requested page is outside PDF range"
            )

        return selected

    if args.all_pages:

        return list(
            range(1, total_pages + 1)
        )

    relative_path = file_path.relative_to(
        RAW_DATA_DIR
    )

    report_path = (
        NATIVE_TEXT_DIR / relative_path
    ).with_suffix(".native.json")

    if not report_path.is_file():

        raise FileNotFoundError(
            f"Native extraction report missing: "
            f"{report_path}"
        )

    report = (
        NativeExtractionResult.model_validate_json(
            report_path.read_text(
                encoding="utf-8"
            )
        )
    )

    if report.content_hash != content_hash:

        raise ValueError(
            "Native extraction report is stale"
        )

    if report.total_pages != total_pages:

        raise ValueError(
            "Native report page count mismatch"
        )

    page_numbers = [
        page.page_number
        for page in report.pages
    ]

    if sorted(page_numbers) != list(
        range(1, total_pages + 1)
    ):

        raise ValueError(
            "Invalid native report page numbers"
        )

    return sorted(
        page.page_number
        for page in report.pages
        if page.requires_ocr
    )


def process_document(
    file_path: Path,
    renderer: PageRenderer,
    preprocessor: ImagePreprocessor,
    args,
) -> None:

    PDFInspector().validate_file(file_path)

    content_hash = calculate_file_hash(
        file_path
    )

    relative_path = file_path.relative_to(
        RAW_DATA_DIR
    )

    config_name = (
        f"dpi-{renderer.config.dpi}_"
        f"{preprocessor.config.mode.value}_"
        f"denoise-{int(preprocessor.config.denoise)}"
    )

    document_output = (
        OUTPUT_DIR
        / relative_path.parent
        / file_path.name
        / content_hash
        / PIPELINE_VERSION
        / config_name
    )

    document_output.mkdir(
        parents=True,
        exist_ok=True,
    )

    rendered_pages = []

    with pymupdf.open(file_path) as document:

        if not document.is_pdf:

            raise ValueError(
                "File content is not a PDF"
            )

        if document.needs_pass:

            raise ValueError(
                "Password-protected PDF"
            )

        total_pages = document.page_count

        if not 0 < total_pages <= MAX_PDF_PAGES:

            raise ValueError(
                "Invalid PDF page count"
            )

        selected_pages = select_pages(
            file_path,
            content_hash,
            total_pages,
            args,
        )

        print(
            f"Selected {len(selected_pages)} "
            f"of {total_pages} pages"
        )

        for page_number in selected_pages:

            start_time = perf_counter()

            page = document[page_number - 1]

            original_path = (
                document_output
                / f"page_{page_number:04d}_rgb.png"
            )

            processed_path = (
                document_output
                / f"page_{page_number:04d}_ocr.png"
            )

            with renderer.render_page(page) as original:

                original.save(
                    original_path,
                    format="PNG",
                    dpi=(
                        renderer.config.dpi,
                        renderer.config.dpi,
                    ),
                )

                with preprocessor.preprocess(
                    original
                ) as processed:

                    processed.save(
                        processed_path,
                        format="PNG",
                        dpi=(
                            renderer.config.dpi,
                            renderer.config.dpi,
                        ),
                    )

                width, height = original.size

            elapsed_ms = (
                perf_counter() - start_time
            ) * 1000

            rendered_pages.append(
                RenderedPage(
                    page_number=page_number,
                    dpi=renderer.config.dpi,
                    width=width,
                    height=height,
                    rotation=page.rotation,
                    original_image_path=(
                        original_path.as_posix()
                    ),
                    processed_image_path=(
                        processed_path.as_posix()
                    ),
                    preprocessing_mode=(
                        preprocessor.config.mode
                    ),
                    denoise=(
                        preprocessor.config.denoise
                    ),
                    processing_time_ms=round(
                        elapsed_ms,
                        2,
                    ),
                )
            )

            print(
                f"Page {page_number:03d} | "
                f"{width}x{height} | "
                f"{elapsed_ms:.2f} ms"
            )

    result = DocumentRenderingResult(
        file_name=file_path.name,
        content_hash=content_hash,
        pipeline_version=PIPELINE_VERSION,
        total_pages=total_pages,
        rendered_pages=len(rendered_pages),
        rendering_config=renderer.config,
        preprocessing_config=preprocessor.config,
        pages=rendered_pages,
    )

    if args.page:

        selection_name = "pages-" + "-".join(
            str(page)
            for page in selected_pages
        )

    elif args.all_pages:

        selection_name = "all"

    else:

        selection_name = "ocr-candidates"

    report_path = (
        document_output
        / f"rendering.{selection_name}.json"
    )

    temporary_path = report_path.with_suffix(
        ".json.tmp"
    )

    temporary_path.write_text(
        result.model_dump_json(indent=2),
        encoding="utf-8",
    )

    temporary_path.replace(report_path)

    print(f"Report saved: {report_path}")


def main() -> None:

    args = parse_arguments()

    renderer = PageRenderer(
        RenderingConfig(dpi=args.dpi)
    )

    preprocessor = ImagePreprocessor(
        PreprocessingConfig(
            mode=PreprocessingMode(args.mode),
            denoise=args.denoise,
        )
    )

    pdf_files = sorted(
        path
        for path in RAW_DATA_DIR.rglob("*")
        if path.is_file()
        and path.suffix.lower() == ".pdf"
    )

    if args.file:

        pdf_files = [
            path
            for path in pdf_files
            if path.name == args.file
        ]

    if not pdf_files:

        print("No matching PDF files found")

        raise SystemExit(1)

    failed_count = 0

    for file_path in pdf_files:

        print("\n" + "=" * 70)

        print(f"Rendering: {file_path.name}")

        try:

            process_document(
                file_path,
                renderer,
                preprocessor,
                args,
            )

        except Exception as error:

            failed_count += 1

            print(f"Rendering failed: {error}")

    print(
        f"\nSuccessful: "
        f"{len(pdf_files) - failed_count}"
    )

    print(f"Failed: {failed_count}")

    if failed_count:

        raise SystemExit(1)


if __name__ == "__main__":

    main()