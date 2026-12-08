from enum import Enum

from pydantic import BaseModel, Field


class BlockType(str, Enum):
    HEADING_CANDIDATE = "heading_candidate"
    PARAGRAPH = "paragraph"


class BoundingBox(BaseModel):

    x0: float
    y0: float
    x1: float
    y1: float


class TextSpan(BaseModel):

    text: str

    font: str

    font_size: float = Field(gt=0)

    is_bold: bool

    color: int

    bbox: BoundingBox


class TextLine(BaseModel):

    text: str

    bbox: BoundingBox

    spans: list[TextSpan]


class TextBlock(BaseModel):

    block_index: int = Field(ge=0)

    block_type: BlockType

    text: str

    bbox: BoundingBox

    lines: list[TextLine]


class ExtractedPage(BaseModel):

    page_number: int = Field(ge=1)

    page_label: str | None = None

    width: float = Field(gt=0)

    height: float = Field(gt=0)

    rotation: int

    coordinate_space: str = "unrotated_page"

    body_font_size: float | None = None

    native_text: str

    blocks: list[TextBlock]

    extraction_method: str = "native_text"

    requires_ocr: bool


class NativeExtractionResult(BaseModel):

    file_name: str

    content_hash: str

    pipeline_version: str

    total_pages: int = Field(gt=0)

    pages_with_text: int = Field(ge=0)

    pages_requiring_ocr: int = Field(ge=0)

    pages: list[ExtractedPage]