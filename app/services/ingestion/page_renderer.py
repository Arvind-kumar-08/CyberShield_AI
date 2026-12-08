import math

import pymupdf

from PIL import Image

from app.schemas.image_processing import (
    RenderingConfig,
)

from app.schemas.native_extraction import (
    BoundingBox,
)


class PageRenderer:

    def __init__(
        self,
        config: RenderingConfig | None = None,
    ) -> None:

        self.config = config or RenderingConfig()

    def validate_dimensions(
        self,
        rect: pymupdf.Rect,
    ) -> None:

        scale = self.config.dpi / 72

        width = math.ceil(rect.width * scale)

        height = math.ceil(rect.height * scale)

        if width <= 0 or height <= 0:

            raise ValueError(
                "Invalid rendering dimensions"
            )

        total_pixels = width * height

        if total_pixels > self.config.max_pixels:

            raise ValueError(
                f"Rendering exceeds pixel limit: "
                f"{total_pixels}"
            )

    def render_page(
        self,
        page: pymupdf.Page,
        bbox: BoundingBox | None = None,
    ) -> Image.Image:

        clip = page.rect

        if bbox is not None:

            region = pymupdf.Rect(
                bbox.x0,
                bbox.y0,
                bbox.x1,
                bbox.y1,
            )

            if region.is_empty or not region.is_valid:

                raise ValueError(
                    "Invalid bounding box"
                )

            # Native text coordinates are unrotated.
            # Convert to rendered page coordinates.

            region = (
                region * page.rotation_matrix
            )

            clip = region & page.rect

            if clip.is_empty:

                raise ValueError(
                    "Bounding box is outside the page"
                )

        self.validate_dimensions(clip)

        pixmap = page.get_pixmap(
            dpi=self.config.dpi,
            colorspace=pymupdf.csRGB,
            alpha=False,
            clip=clip,
        )

        if (
            pixmap.width * pixmap.height
            > self.config.max_pixels
        ):

            raise ValueError(
                "Actual image exceeds pixel limit"
            )

        image = Image.frombytes(
            "RGB",
            (pixmap.width, pixmap.height),
            pixmap.samples,
        )

        image.info["dpi"] = (
            self.config.dpi,
            self.config.dpi,
        )

        return image