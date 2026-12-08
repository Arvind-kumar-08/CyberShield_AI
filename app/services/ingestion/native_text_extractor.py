from collections import Counter
from pathlib import Path

import pymupdf

from app.schemas.native_extraction import (
    BlockType,
    BoundingBox,
    ExtractedPage,
    NativeExtractionResult,
    TextBlock,
    TextLine,
    TextSpan,
)

from app.services.ingestion.pdf_inspector import (
    PDFInspector,
    MIN_NATIVE_TEXT_CHARACTERS,
    MAX_PDF_PAGES,
)

from app.utils.hashing import calculate_file_hash


PIPELINE_VERSION = "native-text-v1"

HEADING_SIZE_RATIO = 1.25

MAX_HEADING_CHARACTERS = 150


class NativeTextExtractor:

    def __init__(self) -> None:

        self.inspector = PDFInspector()

    @staticmethod
    def create_bbox(
        coordinates: tuple | list,
    ) -> BoundingBox:

        x0, y0, x1, y1 = coordinates

        return BoundingBox(
            x0=x0,
            y0=y0,
            x1=x1,
            y1=y1,
        )

    @staticmethod
    def estimate_body_font_size(
        blocks: list[dict],
    ) -> float | None:

        font_weights: Counter = Counter()

        for block in blocks:

            if block.get("type") != 0:
                continue

            for line in block.get("lines", []):

                for span in line.get("spans", []):

                    text = span.get("text", "")

                    weight = sum(
                        not char.isspace()
                        for char in text
                    )

                    size = round(
                        float(span["size"]), 2
                    )

                    if weight > 0 and size > 0:

                        font_weights[size] += weight

        total_weight = sum(
            font_weights.values()
        )

        if total_weight == 0:
            return None

        cumulative_weight = 0

        for size, weight in sorted(
            font_weights.items()
        ):

            cumulative_weight += weight

            if cumulative_weight >= total_weight / 2:

                return size

        return None

    @staticmethod
    def classify_block(
        text: str,
        lines: list[TextLine],
        body_font_size: float | None,
    ) -> BlockType:

        if body_font_size is None:
            return BlockType.PARAGRAPH

        if len(text) > MAX_HEADING_CHARACTERS:
            return BlockType.PARAGRAPH

        spans = [
            span
            for line in lines
            for span in line.spans
            if span.text.strip()
        ]

        if not spans:
            return BlockType.PARAGRAPH

        threshold = (
            body_font_size * HEADING_SIZE_RATIO
        )

        if all(
            span.font_size >= threshold
            for span in spans
        ):

            return BlockType.HEADING_CANDIDATE

        return BlockType.PARAGRAPH

    def extract_page(
        self,
        page: pymupdf.Page,
    ) -> ExtractedPage:

        page_data = page.get_text(
            "dict",
            flags=pymupdf.TEXTFLAGS_DICT
            & ~pymupdf.TEXT_PRESERVE_IMAGES,
            sort=True,
        )

        raw_blocks = page_data.get(
            "blocks", []
        )

        body_font_size = (
            self.estimate_body_font_size(
                raw_blocks
            )
        )

        extracted_blocks: list[TextBlock] = []

        for block in raw_blocks:

            if block.get("type") != 0:
                continue

            extracted_lines: list[TextLine] = []

            for line in block.get("lines", []):

                extracted_spans: list[TextSpan] = []

                for span in line.get("spans", []):

                    span_text = span.get("text", "")

                    if not span_text:
                        continue

                    font_size = float(span["size"])

                    if font_size <= 0:
                        continue

                    extracted_spans.append(
                        TextSpan(
                            text=span_text,
                            font=span["font"],
                            font_size=font_size,
                            is_bold=bool(
                                span["flags"]
                                & pymupdf.TEXT_FONT_BOLD
                            ),
                            color=span["color"],
                            bbox=self.create_bbox(
                                span["bbox"]
                            ),
                        )
                    )

                line_text = "".join(
                    span.text
                    for span in extracted_spans
                )

                if not line_text.strip():
                    continue

                extracted_lines.append(
                    TextLine(
                        text=line_text,
                        bbox=self.create_bbox(
                            line["bbox"]
                        ),
                        spans=extracted_spans,
                    )
                )

            block_text = "\n".join(
                line.text
                for line in extracted_lines
            )

            if not block_text.strip():
                continue

            block_type = self.classify_block(
                text=block_text,
                lines=extracted_lines,
                body_font_size=body_font_size,
            )

            extracted_blocks.append(
                TextBlock(
                    block_index=len(extracted_blocks),
                    block_type=block_type,
                    text=block_text,
                    bbox=self.create_bbox(
                        block["bbox"]
                    ),
                    lines=extracted_lines,
                )
            )

        native_text = "\n\n".join(
            block.text
            for block in extracted_blocks
        )

        character_count = sum(
            not char.isspace()
            for char in native_text
        )

        unrotated_rect = (
            page.rect * page.derotation_matrix
        )

        return ExtractedPage(
            page_number=page.number + 1,
            page_label=page.get_label() or None,
            width=unrotated_rect.width,
            height=unrotated_rect.height,
            rotation=page.rotation,
            body_font_size=body_font_size,
            native_text=native_text,
            blocks=extracted_blocks,
            requires_ocr=(
                character_count
                < MIN_NATIVE_TEXT_CHARACTERS
            ),
        )

    def extract_document(
        self,
        file_path: str | Path,
    ) -> NativeExtractionResult:

        path = Path(file_path)

        self.inspector.validate_file(path)

        content_hash = calculate_file_hash(path)

        pages: list[ExtractedPage] = []

        with pymupdf.open(path) as document:

            if not document.is_pdf:

                raise ValueError(
                    "File content is not a PDF"
                )

            if document.needs_pass:

                raise ValueError(
                    "Password-protected PDF"
                )

            if not 0 < document.page_count <= MAX_PDF_PAGES:

                raise ValueError(
                    "Invalid PDF page count"
                )

            for page in document:

                pages.append(
                    self.extract_page(page)
                )

        return NativeExtractionResult(
            file_name=path.name,
            content_hash=content_hash,
            pipeline_version=PIPELINE_VERSION,
            total_pages=len(pages),
            pages_with_text=sum(
                bool(page.native_text.strip())
                for page in pages
            ),
            pages_requiring_ocr=sum(
                page.requires_ocr
                for page in pages
            ),
            pages=pages,
        )