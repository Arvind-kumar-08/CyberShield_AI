import cv2
import numpy as np

from PIL import Image

from app.schemas.image_processing import (
    PreprocessingConfig,
    PreprocessingMode,
)


class ImagePreprocessor:

    def __init__(
        self,
        config: PreprocessingConfig | None = None,
    ) -> None:

        self.config = (
            config or PreprocessingConfig()
        )

    @staticmethod
    def to_grayscale(
        image: Image.Image,
    ) -> np.ndarray:

        rgb_image = np.asarray(
            image.convert("RGB")
        )

        grayscale = cv2.cvtColor(
            rgb_image,
            cv2.COLOR_RGB2GRAY,
        )

        return grayscale

    @staticmethod
    def reduce_noise(
        image: np.ndarray,
    ) -> np.ndarray:

        return cv2.GaussianBlur(
            image,
            (3, 3),
            0,
        )

    @staticmethod
    def apply_otsu(
        image: np.ndarray,
    ) -> np.ndarray:

        _, binary_image = cv2.threshold(
            image,
            0,
            255,
            cv2.THRESH_BINARY
            | cv2.THRESH_OTSU,
        )

        return binary_image

    @staticmethod
    def apply_adaptive_threshold(
        image: np.ndarray,
    ) -> np.ndarray:

        if min(image.shape[:2]) < 3:

            raise ValueError(
                "Image too small for adaptive threshold"
            )

        block_size = min(
            31,
            min(image.shape[:2]),
        )

        if block_size % 2 == 0:

            block_size -= 1

        return cv2.adaptiveThreshold(
            image,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            block_size,
            11,
        )

    def preprocess(
        self,
        image: Image.Image,
    ) -> Image.Image:

        mode = self.config.mode

        if mode == PreprocessingMode.ORIGINAL:

            return image.convert("RGB")

        processed = self.to_grayscale(image)

        if self.config.denoise:

            processed = self.reduce_noise(
                processed
            )

        if mode == PreprocessingMode.OTSU:

            processed = self.apply_otsu(
                processed
            )

        elif mode == PreprocessingMode.ADAPTIVE:

            processed = (
                self.apply_adaptive_threshold(
                    processed
                )
            )

        result = Image.fromarray(processed)

        result.info.update(image.info)

        return result