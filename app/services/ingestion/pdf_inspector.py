from collections import Counter
from pathlib import Path

import pymupdf

from app.schemas.pdf_inspection import (
    DocumentInspection,
    ExtractionMethod,
    PageInspection,
    PageType,
)


MIN_NATIVE_TEXT_CHARACTERS = 100

MAX_PDF_SIZE_BYTES = 100 * 1024 * 1024

MAX_PDF_PAGES = 1000


class PDFInspector:

    def validate_file(self, file_path: Path) -> None:

        if not file_path.is_file():

            raise FileNotFoundError(
                f"PDF not found: {file_path}"
            )

        if file_path.suffix.lower() != ".pdf":

            raise ValueError(
                "Only PDF files are supported"
            )

        file_size = file_path.stat().st_size

        if file_size == 0:

            raise ValueError("PDF file is empty")

        if file_size > MAX_PDF_SIZE_BYTES:

            raise ValueError(
                "PDF exceeds maximum allowed size"
            )

    def classify_page(
        self,
        native_text_characters: int,
        has_raster_images: bool,
    ) -> tuple[
        PageType,
        list[ExtractionMethod],
        str,
    ]:

        has_substantial_text = (
            native_text_characters
            >= MIN_NATIVE_TEXT_CHARACTERS
        )

        if has_substantial_text and has_raster_images:

            return (
                PageType.MIXED,
                [
                    ExtractionMethod.NATIVE_TEXT,
                    ExtractionMethod.VISUAL_ANALYSIS,
                ],
                "Substantial native text and raster images",
            )

        if has_substantial_text:

            return (
                PageType.TEXT_RICH,
                [ExtractionMethod.NATIVE_TEXT],
                "Substantial native text available",
            )

        if has_raster_images:

            return (
                PageType.IMAGE_BASED,
                [
                    ExtractionMethod.OCR,
                    ExtractionMethod.VISUAL_ANALYSIS,
                ],
                "Limited native text with raster images",
            )

        return (
            PageType.LOW_CONTENT,
            [ExtractionMethod.MANUAL_REVIEW],
            "Limited text and no detected raster images",
        )

    def inspect_page(
        self,
        page: pymupdf.Page,
    ) -> PageInspection:

        text_blocks = page.get_text(
            "blocks",
            flags=pymupdf.TEXTFLAGS_BLOCKS
            & ~pymupdf.TEXT_PRESERVE_IMAGES,
        )

        native_blocks = [
            block
            for block in text_blocks
            if block[6] == 0
            and block[4].strip()
        ]

        native_text = " ".join(
            block[4] for block in native_blocks
        )

        character_count = sum(
            not character.isspace()
            for character in native_text
        )

        width = page.rect.width

        height = page.rect.height

        page_area = width * height

        text_density = (
            character_count / page_area * 1000
        )

        # A resource-level indicator, not proof
        # that an image is visibly rendered.
        has_raster_images = bool(
            page.get_images(full=False)
        )

        page_type, methods, reason = (
            self.classify_page(
                native_text_characters=character_count,
                has_raster_images=has_raster_images,
            )
        )

        return PageInspection(
            page_number=page.number + 1,
            width=width,
            height=height,
            native_text_characters=character_count,
            text_block_count=len(native_blocks),
            text_density=round(text_density, 4),
            has_raster_images=has_raster_images,
            page_type=page_type,
            recommended_methods=methods,
            classification_reason=reason,
        )

    def inspect_document(
        self,
        file_path: str | Path,
    ) -> DocumentInspection:

        path = Path(file_path)

        self.validate_file(path)

        pages: list[PageInspection] = []

        with pymupdf.open(path) as document:

            if not document.is_pdf:

                raise ValueError(
                    "File content is not a PDF"
                )

            if document.needs_pass:

                raise ValueError(
                    "Password-protected PDFs are unsupported"
                )

            if document.page_count == 0:

                raise ValueError(
                    "PDF contains no pages"
                )

            if document.page_count > MAX_PDF_PAGES:

                raise ValueError(
                    "PDF exceeds maximum page limit"
                )

            for page in document:

                inspection = self.inspect_page(page)

                pages.append(inspection)

        counts = Counter(
            page.page_type for page in pages
        )

        return DocumentInspection(
            file_name=path.name,
            file_size_bytes=path.stat().st_size,
            total_pages=len(pages),
            text_rich_pages=counts[PageType.TEXT_RICH],
            image_based_pages=counts[PageType.IMAGE_BASED],
            mixed_pages=counts[PageType.MIXED],
            low_content_pages=counts[PageType.LOW_CONTENT],
            pages=pages,
        )