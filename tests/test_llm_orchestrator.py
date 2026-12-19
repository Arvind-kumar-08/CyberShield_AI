import asyncio
import json
import unittest

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from app.services.generation.generation_config import (
    GenerationConfig,
    ProviderName,
)

from app.services.generation.generation_schemas import (
    ProviderResponse,
    GenerationStatus,
    AttemptStatus,
)

from app.services.generation.exceptions import (
    ModelUnavailableError,
    ProviderUnavailableError,
    UnknownRateLimitError,
    ContentRefusedError,
)

from app.services.generation.llm_orchestrator import (
    LLMOrchestrator,
)


class TestLLMOrchestrator(
    unittest.IsolatedAsyncioTestCase
):

    def setUp(self):

        self.config = GenerationConfig(
            _env_file=None,

            primary_provider="groq",
            primary_model="primary",

            fallback_1_provider="groq",
            fallback_1_model="fallback1",

            fallback_2_provider="gemini",
            fallback_2_model="fallback2",

            fallback_enabled=True,

            provider_timeout_seconds=1,

            total_timeout_seconds=3,

            max_output_tokens=1024,
        )

        self.groq = SimpleNamespace(
            name=ProviderName.GROQ,
            generate=AsyncMock(),
        )

        self.gemini = SimpleNamespace(
            name=ProviderName.GEMINI,
            generate=AsyncMock(),
        )

        self.orchestrator = LLMOrchestrator(
            config=self.config,

            providers={
                ProviderName.GROQ: self.groq,

                ProviderName.GEMINI: self.gemini,
            },
        )

        self.context = SimpleNamespace(
            request_id=str(uuid4()),

            query="How can I stay safe online?",

            passages=[
                SimpleNamespace(
                    citation_id="S1"
                ),
            ],

            sources={
                "S1": {},
            },

            context_json=json.dumps([
                {
                    "citation_id": "S1",
                    "content": (
                        "Use strong passwords."
                    ),
                }
            ]),
        )

    def make_response(
        self,
        model="primary",
        provider=ProviderName.GROQ,
        answer="Use strong passwords. [S1]",
        status="answered",
    ):

        return ProviderResponse(
            provider=provider,

            model=model,

            raw_output=json.dumps({
                "status": status,
                "answer": answer,
            }),
        )

    async def test_primary_success(self):

        self.groq.generate.return_value = (
            self.make_response()
        )

        result = await self.orchestrator.generate(
            self.context
        )

        self.assertEqual(
            result.status,
            GenerationStatus.SUCCESS,
        )

        self.assertEqual(
            result.model,
            "primary",
        )

        self.assertFalse(
            result.diagnostics.fallback_used
        )

        self.gemini.generate.assert_not_awaited()

    async def test_model_level_fallback(self):

        self.groq.generate.side_effect = [
            ModelUnavailableError(),

            self.make_response(
                model="fallback1"
            ),
        ]

        result = await self.orchestrator.generate(
            self.context
        )

        self.assertEqual(
            result.model,
            "fallback1",
        )

        self.assertTrue(
            result.diagnostics.fallback_used
        )

        self.assertEqual(
            self.groq.generate.await_count,
            2,
        )

    async def test_provider_outage_skips_groq(self):

        self.groq.generate.side_effect = (
            ProviderUnavailableError()
        )

        self.gemini.generate.return_value = (
            self.make_response(
                model="fallback2",
                provider=ProviderName.GEMINI,
            )
        )

        result = await self.orchestrator.generate(
            self.context
        )

        self.assertEqual(
            result.model,
            "fallback2",
        )

        self.assertEqual(
            self.groq.generate.await_count,
            1,
        )

        self.assertEqual(
            result.diagnostics.attempts[1].status,
            AttemptStatus.SKIPPED,
        )

    async def test_unknown_rate_limit(self):

        self.groq.generate.side_effect = (
            UnknownRateLimitError(
                retry_after_seconds=600,
            )
        )

        self.gemini.generate.return_value = (
            self.make_response(
                model="fallback2",
                provider=ProviderName.GEMINI,
            )
        )

        result = await self.orchestrator.generate(
            self.context
        )

        self.assertEqual(
            result.provider,
            ProviderName.GEMINI,
        )

        self.assertEqual(
            self.groq.generate.await_count,
            1,
        )

    async def test_missing_citations(self):

        self.groq.generate.side_effect = [
            self.make_response(
                answer="Use strong passwords."
            ),

            self.make_response(
                model="fallback1"
            ),
        ]

        result = await self.orchestrator.generate(
            self.context
        )

        self.assertEqual(
            result.model,
            "fallback1",
        )

        self.assertEqual(
            result.diagnostics.attempts[0].error_code,
            "invalid_citations",
        )

    async def test_unknown_citation(self):

        self.groq.generate.side_effect = [
            self.make_response(
                answer="Use passwords. [S99]"
            ),

            self.make_response(
                model="fallback1"
            ),
        ]

        result = await self.orchestrator.generate(
            self.context
        )

        self.assertEqual(
            result.cited_ids,
            ["S1"],
        )

    async def test_invalid_json(self):

        self.groq.generate.side_effect = [
            ProviderResponse(
                provider=ProviderName.GROQ,

                model="primary",

                raw_output="Invalid JSON",
            ),

            self.make_response(
                model="fallback1"
            ),
        ]

        result = await self.orchestrator.generate(
            self.context
        )

        self.assertEqual(
            result.model,
            "fallback1",
        )

    async def test_empty_context(self):

        self.context.passages = []

        result = await self.orchestrator.generate(
            self.context
        )

        self.assertEqual(
            result.status,
            GenerationStatus.ABSTAINED,
        )

        self.groq.generate.assert_not_awaited()

        self.gemini.generate.assert_not_awaited()

    async def test_model_abstention(self):

        self.groq.generate.return_value = (
            self.make_response(
                status="insufficient_evidence",
                answer="",
            )
        )

        result = await self.orchestrator.generate(
            self.context
        )

        self.assertEqual(
            result.status,
            GenerationStatus.ABSTAINED,
        )

        self.assertEqual(
            self.groq.generate.await_count,
            1,
        )

        self.gemini.generate.assert_not_awaited()

    async def test_safety_refusal(self):

        self.groq.generate.side_effect = (
            ContentRefusedError()
        )

        result = await self.orchestrator.generate(
            self.context
        )

        self.assertEqual(
            result.status,
            GenerationStatus.FAILED,
        )

        self.assertEqual(
            result.error_code,
            "content_refused",
        )

        self.gemini.generate.assert_not_awaited()

    async def test_all_providers_failed(self):

        self.groq.generate.side_effect = (
            ProviderUnavailableError()
        )

        self.gemini.generate.side_effect = (
            ProviderUnavailableError()
        )

        result = await self.orchestrator.generate(
            self.context
        )

        self.assertEqual(
            result.status,
            GenerationStatus.FAILED,
        )

    async def test_timeout_fallback(self):

        async def generate_response(
            **kwargs,
        ):

            if kwargs["model"] == "primary":

                await asyncio.sleep(2)

            return self.make_response(
                model=kwargs["model"]
            )

        self.groq.generate.side_effect = (
            generate_response
        )

        result = await self.orchestrator.generate(
            self.context
        )

        self.assertEqual(
            result.model,
            "fallback1",
        )

        self.assertEqual(
            result.diagnostics.attempts[0].error_code,
            "generation_timeout",
        )


if __name__ == "__main__":

    unittest.main()