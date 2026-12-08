from typing import Literal

from pydantic import BaseModel, Field


class OCRConfig(BaseModel):

    language: str = "en"

    device: Literal[
        "auto",
        "cpu",
        "gpu:0",
    ] = "auto"

    model_family: Literal[
        "PP-OCRv5"
    ] = "PP-OCRv5"

    use_doc_orientation_classify: bool = False

    use_doc_unwarping: bool = False

    use_textline_orientation: bool = True


class OCRRegion(BaseModel):

    text: str

    confidence: float = Field(
        ge=0,
        le=1,
    )

    polygon: list[tuple[float, float]] = Field(
        min_length=4,
    )


class OCRPageResult(BaseModel):

    page_number: int = Field(ge=1)

    engine_name: str = "paddleocr"

    engine_version: str

    runtime_version: str

    model_family: str

    language: str

    device: str

    image_width: int = Field(gt=0)

    image_height: int = Field(gt=0)

    coordinate_space: str = "image_pixels"

    extracted_text: str

    regions: list[OCRRegion]

    mean_confidence: float | None = Field(
        default=None,
        ge=0,
        le=1,
    )

    processing_time_ms: float = Field(ge=0)


class OCRDocumentResult(BaseModel):

    file_name: str

    content_hash: str

    pipeline_version: str

    total_pages: int = Field(gt=0)

    selected_pages: list[int]

    successful_pages: int = Field(ge=0)

    failed_pages: list[int]

    empty_pages: list[int]

    dpi: int = Field(ge=72, le=600)

    device: str

    model_initialization_ms: float = Field(ge=0)

    total_processing_ms: float = Field(ge=0)

    pages: list[OCRPageResult]