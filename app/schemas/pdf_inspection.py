from enum import Enum

from pydantic import BaseModel, Field


class PageType(str, Enum):

    TEXT_RICH = "text_rich"

    IMAGE_BASED = "image_based"

    MIXED = "mixed"

    LOW_CONTENT = "low_content"


class ExtractionMethod(str, Enum):

    NATIVE_TEXT = "native_text"

    OCR = "ocr"

    VISUAL_ANALYSIS = "visual_analysis"

    MANUAL_REVIEW = "manual_review"


class PageInspection(BaseModel):

    page_number: int = Field(ge=1)

    width: float = Field(gt=0)

    height: float = Field(gt=0)

    native_text_characters: int = Field(ge=0)

    text_block_count: int = Field(ge=0)

    text_density: float = Field(ge=0)

    has_raster_images: bool

    page_type: PageType

    recommended_methods: list[ExtractionMethod]

    classification_reason: str


class DocumentInspection(BaseModel):

    file_name: str

    file_size_bytes: int = Field(gt=0)

    total_pages: int = Field(gt=0)

    text_rich_pages: int = Field(ge=0)

    image_based_pages: int = Field(ge=0)

    mixed_pages: int = Field(ge=0)

    low_content_pages: int = Field(ge=0)

    pages: list[PageInspection]