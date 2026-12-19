import unittest

from pydantic import ValidationError

from app.services.generation.generation_config import (
    GenerationConfig,
    ProviderName,
)

from app.services.generation.generation_schemas import (
    GeneratedAnswer,
    AnswerStatus,
)

from app.services.generation.exceptions import (
    ModelRateLimitError,
    ProviderRateLimitError,
    FailureScope,
)


class TestGenerationFoundation(unittest.TestCase):

    def make_config(self, **overrides):

        values = {
            "primary_provider": "groq",
            "primary_model": "test-primary",
            "fallback_1_provider": "groq",
            "fallback_1_model": "test-fallback",
            "fallback_2_provider": "gemini",
            "fallback_2_model": "test-gemini",
            "fallback_enabled": True,
            "provider_timeout_seconds": 15,
            "total_timeout_seconds": 40,
            "max_output_tokens": 2048,
        }

        values.update(overrides)

        return GenerationConfig(
            _env_file=None,
            **values,
        )

    def test_route_order(self):

        config = self.make_config()

        routes = config.get_routes()

        self.assertEqual(len(routes), 3)

        self.assertEqual(
            routes[0].provider,
            ProviderName.GROQ,
        )

        self.assertEqual(
            routes[2].provider,
            ProviderName.GEMINI,
        )

    def test_fallback_disabled(self):

        config = self.make_config(
            fallback_enabled=False,
        )

        self.assertEqual(
            len(config.get_routes()),
            1,
        )

    def test_unconfigured_fallback_skipped(self):

        config = self.make_config(
            fallback_2_model="",
        )

        self.assertEqual(
            len(config.get_routes()),
            2,
        )

    def test_invalid_timeout(self):

        with self.assertRaises(ValidationError):

            self.make_config(
                provider_timeout_seconds=30,
                total_timeout_seconds=10,
            )

    def test_duplicate_routes(self):

        with self.assertRaises(ValidationError):

            self.make_config(
                fallback_1_model="test-primary"
            )

    def test_valid_answer(self):

        answer = GeneratedAnswer(
            status=AnswerStatus.ANSWERED,
            answer="Use strong passwords. [S1]",
        )

        self.assertEqual(
            answer.status,
            AnswerStatus.ANSWERED,
        )

    def test_empty_answer_rejected(self):

        with self.assertRaises(ValidationError):

            GeneratedAnswer(
                status=AnswerStatus.ANSWERED,
                answer="",
            )

    def test_model_rate_limit_scope(self):

        error = ModelRateLimitError()

        self.assertTrue(error.recoverable)

        self.assertEqual(
            error.scope,
            FailureScope.MODEL,
        )

    def test_provider_rate_limit_scope(self):

        error = ProviderRateLimitError()

        self.assertTrue(error.recoverable)

        self.assertEqual(
            error.scope,
            FailureScope.PROVIDER,
        )


if __name__ == "__main__":

    unittest.main()