
import argparse
import hashlib
import json
import time

from pathlib import Path
from importlib.metadata import version

from docling.datamodel.accelerator_options import (
    AcceleratorDevice,
    AcceleratorOptions,
)

from docling.datamodel.base_models import InputFormat

from docling.datamodel.pipeline_options import (
    PdfPipelineOptions,
    RapidOcrOptions,
)

from docling.document_converter import (
    DocumentConverter,
    PdfFormatOption,
)

from docling_core.types.doc import (
    ContentLayer,
    DocItemLabel,
)


def calculate_file_hash(file_path: Path) -> str:
    sha256 = hashlib.sha256()

    with file_path.open("rb") as file:
        for block in iter(
            lambda: file.read(1024 * 1024),
            b"",
        ):
            sha256.update(block)

    return sha256.hexdigest()


def create_converter() -> DocumentConverter:

    pipeline_options = PdfPipelineOptions()

    pipeline_options.do_ocr = True

    pipeline_options.do_table_structure = True

    pipeline_options.accelerator_options = (
        AcceleratorOptions(
            num_threads=4,
            device=AcceleratorDevice.CPU,
        )
    )

    ocr_config = {
        "backend": "onnxruntime",
        "lang": ["en"],
    }

    # Support current and older Docling versions.
    if "mode" in RapidOcrOptions.model_fields:
        ocr_config["mode"] = "full_page"
    else:
        ocr_config["force_full_page_ocr"] = True

    pipeline_options.ocr_options = RapidOcrOptions(
        **ocr_config
    )

    return DocumentConverter(
        allowed_formats=[InputFormat.PDF],
        format_options={
            InputFormat.PDF: PdfFormatOption(
                pipeline_options=pipeline_options,
            )
        },
    )


def find_prediction_names(
    ocr_dir: Path,
    source_hash: str,
) -> dict[int, str]:

    names = {}

    for path in ocr_dir.glob("*.json"):
        data = json.loads(
            path.read_text(encoding="utf-8-sig")
        )

        if data.get("source_content_hash") != source_hash:
            continue

        result = data.get("result")

        if not isinstance(result, dict):
            continue

        page_number = result.get("page_number")

        if isinstance(page_number, int):
            if page_number in names:
                raise ValueError(
                    f"Duplicate prediction for page {page_number}"
                )

            names[page_number] = path.name

    return names


def process_page(
    converter: DocumentConverter,
    file_path: Path,
    page_number: int,
    source_hash: str,
    output_dir: Path,
    predictions_dir: Path,
    prediction_name: str,
):

    print(f"\nProcessing PDF page {page_number}")

    start = time.perf_counter()

    conversion_result = converter.convert(
        file_path,
        page_range=(page_number, page_number),
    )

    document = conversion_result.document

    extracted_text = document.export_to_text(
        traverse_pictures=True,
        included_content_layers={
            ContentLayer.BODY,
            ContentLayer.FURNITURE,
        },
        labels=set(DocItemLabel),
    )

    elapsed_ms = round(
        (time.perf_counter() - start) * 1000,
        2,
    )

    markdown = document.export_to_markdown()

    document_data = document.export_to_dict()

    page_name = f"page_{page_number:02d}"

    # Plain-text output
    (output_dir / f"{page_name}.txt").write_text(
        extracted_text,
        encoding="utf-8",
    )

    # Markdown output
    (output_dir / f"{page_name}.md").write_text(
        markdown,
        encoding="utf-8",
    )

    # Original structured Docling output
    (
        output_dir / f"{page_name}_document.json"
    ).write_text(
        json.dumps(
            document_data,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # Evaluation-compatible prediction
    prediction = {
        "source_file": file_path.name,
        "source_content_hash": source_hash,
        "pipeline_version": "docling-v1",
        "experiment": {
            "device": "cpu",
            "ocr_backend": "rapidocr",
            "inference_backend": "onnxruntime",
            "docling_version": version("docling"),
            "docling_core_version": version("docling-core"),
            "num_threads": 4,
            "full_page_ocr": True,
            "table_structure": True,
        },
        "pipeline_elapsed_ms": elapsed_ms,
        "result": {
            "page_number": page_number,
            "engine_name": "docling",
            "engine_version": version("docling"),
            "language": "en",
            "device": "cpu",
            "extracted_text": extracted_text,
            "processing_time_ms": elapsed_ms,
        },
    }

    prediction_path = predictions_dir / prediction_name

    prediction_path.write_text(
        json.dumps(
            prediction,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print(f"Page: {page_number}")
    print(f"Characters: {len(extracted_text)}")
    print(f"Pictures: {len(document.pictures)}")
    print(f"Tables: {len(document.tables)}")
    print(f"Processing time: {elapsed_ms / 1000:.2f}s")
    print(f"Prediction saved: {prediction_path}")


def main():

    parser = argparse.ArgumentParser(
        description="Docling document extraction experiment"
    )

    parser.add_argument(
        "--file",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--pages",
        nargs="+",
        type=int,
        default=[7, 25, 30, 32],
    )

    parser.add_argument(
        "--ocr-dir",
        required=True,
        type=Path,
        help="Directory containing existing PaddleOCR predictions",
    )

    args = parser.parse_args()

    if not args.file.is_file():
        raise FileNotFoundError(args.file)

    if not args.ocr_dir.is_dir():
        raise NotADirectoryError(args.ocr_dir)

    source_hash = calculate_file_hash(args.file)

    prediction_names = find_prediction_names(
        args.ocr_dir,
        source_hash,
    )

    missing_pages = [
        page for page in args.pages
        if page not in prediction_names
    ]

    if missing_pages:
        raise ValueError(
            f"Missing PaddleOCR predictions for pages: {missing_pages}"
        )

    output_dir = (
        Path("data/processed/docling") / source_hash
    )

    predictions_dir = Path(
        "data/evaluation/ocr/predictions/docling"
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    predictions_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    print("=" * 60)
    print("DOCLING DOCUMENT EXTRACTION")
    print("=" * 60)
    print(f"Document: {args.file.name}")
    print(f"Pages: {args.pages}")
    print("Device: CPU")
    print("OCR backend: RapidOCR")

    print("\nInitializing Docling pipeline...")

    converter = create_converter()

    converter.initialize_pipeline(InputFormat.PDF)

    for page in args.pages:

        process_page(
            converter=converter,
            file_path=args.file,
            page_number=page,
            source_hash=source_hash,
            output_dir=output_dir,
            predictions_dir=predictions_dir,
            prediction_name=prediction_names[page],
        )

    print("\nExtraction completed successfully.")


if __name__ == "__main__":
    main()
