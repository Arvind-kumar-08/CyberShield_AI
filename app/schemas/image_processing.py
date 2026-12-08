from enum import Enum

from pydantic import BaseModel, Field


class PreprocessingMode(str, Enum):

    ORIGINAL = "original"

    GRAYSCALE = "grayscale"

    OTSU = "otsu"

    ADAPTIVE = "adaptive"


class RenderingConfig(BaseModel):

    dpi: int = Field(
        default=300,
        ge=72,
        le=600,
    )

    max_pixels: int = Field(
        default=25_000_000,
        gt=0,
    )


class PreprocessingConfig(BaseModel):

    mode: PreprocessingMode = (
        PreprocessingMode.GRAYSCALE
    )

    denoise: bool = False


class RenderedPage(BaseModel):

    page_number: int = Field(ge=1)

    dpi: int = Field(gt=0)

    width: int = Field(gt=0)

    height: int = Field(gt=0)

    rotation: int

    original_image_path: str

    processed_image_path: str

    preprocessing_mode: PreprocessingMode

    denoise: bool

    processing_time_ms: float = Field(ge=0)


class DocumentRenderingResult(BaseModel):

    file_name: str

    content_hash: str

    pipeline_version: str

    total_pages: int = Field(gt=0)

    rendered_pages: int = Field(ge=0)

    rendering_config: RenderingConfig

    preprocessing_config: PreprocessingConfig

    pages: list[RenderedPage]