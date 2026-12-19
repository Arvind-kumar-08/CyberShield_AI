import unittest

from app.services.generation.providers.provider_utils import (
    normalize_http_error,
    parse_retry_after,
    validate_completion,
)

from app.services.generation.exceptions import (
    UnknownRateLimitError,
    ProviderUnavailableError,
    ProviderAuthenticationError,
    ModelUnavailableError,
    GenerationTimeoutError,
    InvalidOutputError,
    ContentRefusedError,
)


class TestProviderUtils(unittest.TestCase):

    def test_retry_after(self):

        self.assertEqual(
            parse_retry_after("30.5"),
            30.5,
        )

    def test_invalid_retry_after(self):

        for value in [
            None,
            "invalid",
            "-1",
            "nan",
            "inf",
        ]:

            with self.subTest(value=value):

                self.assertIsNone(
                    parse_retry_after(value)
                )

    def test_rate_limit(self):

        error = normalize_http_error(
            429,
            retry_after=20,
        )

        self.assertIsInstance(
            error,
            UnknownRateLimitError,
        )

        self.assertEqual(
            error.retry_after_seconds,
            20,
        )

    def test_provider_unavailable(self):

        self.assertIsInstance(
            normalize_http_error(503),
            ProviderUnavailableError,
        )

    def test_authentication_failure(self):

        self.assertIsInstance(
            normalize_http_error(401),
            ProviderAuthenticationError,
        )

    def test_model_unavailable(self):

        self.assertIsInstance(
            normalize_http_error(404),
            ModelUnavailableError,
        )

    def test_timeout(self):

        self.assertIsInstance(
            normalize_http_error(408),
            GenerationTimeoutError,
        )

    def test_valid_completion(self):

        self.assertEqual(
            validate_completion(
                " Answer ",
                "stop",
            ),
            "Answer",
        )

    def test_truncated_completion(self):

        with self.assertRaises(
            InvalidOutputError
        ):

            validate_completion(
                "Incomplete answer",
                "length",
            )

    def test_empty_completion(self):

        with self.assertRaises(
            InvalidOutputError
        ):

            validate_completion(
                "",
                "stop",
            )

    def test_safety_refusal(self):

        with self.assertRaises(
            ContentRefusedError
        ):

            validate_completion(
                None,
                "SAFETY",
            )

    def test_schema_validation_error(self):

        self.assertIsInstance(
            normalize_http_error(
                400,
                error_code="json_validate_failed",
            ),
            InvalidOutputError,
        )


if __name__ == "__main__":

    unittest.main()