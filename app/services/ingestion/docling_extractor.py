import hashlib
import json
import time

from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from docling.datamodel.base_models import InputFormat

from docling.datamodel.pipeline_options import (
    AcceleratorDevice,
    AcceleratorOptions,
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


class DoclingExtractor:

    def __init__(
        self,
        mode: str = "mixed",
        threads: int = 4,
    ):

        if mode not in {"mixed", "scanned"}:
            raise ValueError(
                "mode must be mixed or scanned"
            )

        if threads < 1:
            raise ValueError(
                "threads must be at least 1"
            )

        self.mode = mode
        self.threads = threads

        # Configure PDF processing pipeline
        options = PdfPipelineOptions()

        options.do_ocr = True
        options.do_table_structure = True

        # CPU configuration
        options.accelerator_options = (
            AcceleratorOptions(
                num_threads=threads,
                device=AcceleratorDevice.CPU,
            )
        )

        # RapidOCR configuration
        ocr_config = {
            "backend": "onnxruntime",
            "lang": ["en"],
        }

        # Enable full-page OCR for scanned PDFs
        if mode == "scanned":

            if "mode" in RapidOcrOptions.model_fields:
                ocr_config["mode"] = "full_page"

            else:
                ocr_config["force_full_page_ocr"] = True

        options.ocr_options = RapidOcrOptions(
            **ocr_config
        )

        # Initialize document converter
        self.converter = DocumentConverter(
            allowed_formats=[InputFormat.PDF],
            format_options={
                InputFormat.PDF: PdfFormatOption(
                    pipeline_options=options
                )
            },
        )

    def extract(
        self,
        source: Path,
        output_root: Path,
        page_range: tuple[int, int] | None = None,
    ) -> Path:

        source = source.resolve()

        # Validate source file
        if (
            not source.is_file()
            or source.suffix.lower() != ".pdf"
        ):
            raise ValueError(
                f"Expected an existing PDF file: {source}"
            )

        # Determine processing scope
        if page_range:

            first, last = page_range

            if first < 1 or last < first:
                raise ValueError(
                    "Page range must satisfy 1 <= start <= end"
                )

            scope = f"pages-{first}-{last}"

        else:
            scope = "full"

        # Generate document content hash
        with source.open("rb") as file:

            source_hash = hashlib.file_digest(
                file,
                "sha256",
            ).hexdigest()

        destination = (
            output_root
            / source_hash
            / self.mode
            / scope
        )

        # Prevent overwriting existing extraction
        if destination.exists():
            raise FileExistsError(
                f"Output already exists: {destination}. "
                "Use another --output-dir."
            )

        started = time.perf_counter()

        # Document conversion
        kwargs = (
            {"page_range": page_range}
            if page_range
            else {}
        )

        result = self.converter.convert(
            source,
            **kwargs,
        )

        # Validate conversion status
        if result.status.value != "success":

            raise RuntimeError(
                f"Docling conversion status: "
                f"{result.status.value}"
            )

        document = result.document

        # Validate physical page coverage
        pages = sorted(document.pages)
        total_pages = result.input.page_count

        expected = (
            list(
                range(
                    page_range[0],
                    page_range[1] + 1,
                )
            )
            if page_range
            else list(range(1, total_pages + 1))
        )

        if (
            not pages
            or pages != expected
            or pages[-1] > total_pages
        ):
            raise RuntimeError(
                f"Expected pages: {expected}, "
                f"processed pages: {pages}, "
                f"source page count: {total_pages}"
            )

        # Export plain text
        plain_text = document.export_to_text(
            traverse_pictures=True,
            included_content_layers={
                ContentLayer.BODY,
                ContentLayer.FURNITURE,
            },
            labels=set(DocItemLabel),
        )

        if not plain_text.strip():
            raise RuntimeError(
                "No text was extracted. Inspect the source PDF."
            )

        # Export Markdown
        markdown = document.export_to_markdown(
            traverse_pictures=True
        )

        # Export structured document
        payload = document.export_to_dict()

        # Generate extraction metadata
        manifest = {
            "source_file": source.name,
            "source_sha256": source_hash,
            "source_page_count": total_pages,
            "processed_pages": pages,
            "full_document": page_range is None,
            "mode": self.mode,
            "pipeline_version": "docling-v1",
            "docling_version": version("docling"),
            "docling_core_version": version("docling-core"),
            "rapidocr_version": version("rapidocr"),
            "onnxruntime_version": version("onnxruntime"),
            "device": "cpu",
            "threads": self.threads,
            "status": "success",
            "text_characters": len(plain_text),
            "text_items": len(document.texts),
            "tables": len(document.tables),
            "pictures": len(document.pictures),
            "elapsed_seconds": round(
                time.perf_counter() - started,
                2,
            ),
            "created_at": datetime.now(
                timezone.utc
            ).isoformat(),
        }

        # Save generated artifacts
        destination.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        # Write files to temporary directory first
        with TemporaryDirectory(
            dir=destination.parent
        ) as temporary:

            staging = Path(temporary) / "output"
            staging.mkdir()

            (staging / "document.json").write_text(
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            (staging / "document.md").write_text(
                markdown,
                encoding="utf-8",
            )

            (staging / "document.txt").write_text(
                plain_text,
                encoding="utf-8",
            )

            (staging / "manifest.json").write_text(
                json.dumps(
                    manifest,
                    indent=2,
                ),
                encoding="utf-8",
            )

            # Publish completed extraction
            staging.rename(destination)

        return destination