import argparse
import asyncio
import json
import logging
import time

from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from datetime import datetime, timezone

from dotenv import load_dotenv

from app.services.generation.generation_config import (
    GenerationConfig,
    ProviderName,
)

from app.services.generation.generation_schemas import (
    GenerationPrompt,
    ProviderResponse,
    GenerationStatus,
    AttemptStatus,
)

from app.services.generation.exceptions import (
    ModelUnavailableError,
    ProviderUnavailableError,
    UnknownRateLimitError,
)

from app.services.generation.providers.base_provider import (
    BaseLLMProvider,
)

from app.services.generation.providers.groq_provider import (
    GroqProvider,
)

from app.services.generation.providers.gemini_provider import (
    GeminiProvider,
)

from app.services.generation.llm_orchestrator import (
    LLMOrchestrator,
)


SCENARIOS = [
    "normal",
    "model-fallback",
    "provider-fallback",
    "rate-limit",
    "invalid-citations",
    "all-failed",
    "empty-context",
]


# ---------------------------------------------------------
# Failure injection adapter
# ---------------------------------------------------------


class FailureInjectionProvider(BaseLLMProvider):

    def __init__(
        self,
        provider: BaseLLMProvider,
        scenario: str,
        primary_model: str,
    ):

        self.provider = provider

        self.scenario = scenario

        self.primary_model = primary_model

        self.real_api_calls = 0

        self.injected_failures = 0

    @property
    def name(self) -> ProviderName:

        return self.provider.name

    async def generate(
        self,
        prompt: GenerationPrompt,
        model: str,
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> ProviderResponse:

        is_primary = (
            self.name == ProviderName.GROQ
            and model == self.primary_model
        )

        # Simulate model-specific unavailability.

        if (
            self.scenario == "model-fallback"
            and is_primary
        ):

            self.injected_failures += 1

            raise ModelUnavailableError()

        # Simulate provider-wide Groq outage.

        if (
            self.scenario == "provider-fallback"
            and self.name == ProviderName.GROQ
        ):

            self.injected_failures += 1

            raise ProviderUnavailableError()

        # Simulate rate limiting.

        if (
            self.scenario == "rate-limit"
            and self.name == ProviderName.GROQ
        ):

            self.injected_failures += 1

            raise UnknownRateLimitError(
                retry_after_seconds=600,
            )

        # Simulate an answer missing citations.

        if (
            self.scenario == "invalid-citations"
            and is_primary
        ):

            self.injected_failures += 1

            return ProviderResponse(
                provider=self.name,

                model=model,

                raw_output=json.dumps({
                    "status": "answered",
                    "answer": (
                        "Verify suspicious emails "
                        "before opening links."
                    ),
                }),

                finish_reason="stop",
            )

        # Simulate complete provider failure.

        if self.scenario == "all-failed":

            self.injected_failures += 1

            raise ProviderUnavailableError()

        # Otherwise call the actual provider.

        self.real_api_calls += 1

        return await self.provider.generate(
            prompt=prompt,

            model=model,

            max_output_tokens=max_output_tokens,

            timeout_seconds=timeout_seconds,
        )

    async def aclose(self) -> None:

        await self.provider.aclose()


# ---------------------------------------------------------
# Test context
# ---------------------------------------------------------


def create_context(
    empty: bool = False,
):

    evidence = [

        {
            "citation_id": "S1",

            "content": (
                "Phishing emails may contain "
                "unexpected requests for passwords, "
                "banking details or confidential data."
            ),
        },

        {
            "citation_id": "S2",

            "content": (
                "Users should verify the sender's "
                "email address and avoid opening "
                "suspicious links or attachments."
            ),
        },

        {
            "citation_id": "S3",

            "content": (
                "Users should independently contact "
                "the organization through a trusted "
                "channel when a message appears suspicious."
            ),
        },
    ]

    if empty:

        evidence = []

    return SimpleNamespace(

        request_id=str(uuid4()),

        query=(
            "How can I identify a phishing email "
            "and protect myself?"
        ),

        passages=[
            SimpleNamespace(
                citation_id=item["citation_id"]
            )
            for item in evidence
        ],

        sources={
            item["citation_id"]: {}
            for item in evidence
        },

        context_json=json.dumps(
            evidence,
            ensure_ascii=False,
        ),
    )


# ---------------------------------------------------------
# Scenario validation
# ---------------------------------------------------------


def verify_scenario(
    scenario,
    result,
    config,
    providers,
):

    attempts = result.diagnostics.attempts

    real_calls = sum(
        provider.real_api_calls
        for provider in providers.values()
    )

    if scenario == "empty-context":

        return (
            result.status == GenerationStatus.ABSTAINED
            and real_calls == 0
            and len(attempts) == 0
        )

    if scenario == "all-failed":

        return (
            result.status == GenerationStatus.FAILED
            and real_calls == 0
            and len(attempts) == 3
            and attempts[0].status == AttemptStatus.FAILED
            and attempts[1].status == AttemptStatus.SKIPPED
            and attempts[2].status == AttemptStatus.FAILED
        )

    if result.status != GenerationStatus.SUCCESS:

        return False

    if not result.cited_ids:

        return False

    if scenario == "normal":

        return (
            result.provider == config.primary_provider
            and result.model == config.primary_model
            and not result.diagnostics.fallback_used
            and real_calls == 1
        )

    if scenario == "model-fallback":

        return (
            result.provider == config.fallback_1_provider
            and result.model == config.fallback_1_model

            and attempts[0].error_code
            == "model_unavailable"

            and real_calls == 1
        )

    if scenario == "invalid-citations":

        return (
            result.provider == config.fallback_1_provider
            and result.model == config.fallback_1_model

            and attempts[0].error_code
            == "invalid_citations"

            and real_calls == 1
        )

    if scenario in (
        "provider-fallback",
        "rate-limit",
    ):

        expected_error = (
            "provider_unavailable"
            if scenario == "provider-fallback"
            else "unknown_rate_limit"
        )

        return (
            result.provider == config.fallback_2_provider
            and result.model == config.fallback_2_model

            and attempts[0].error_code
            == expected_error

            and attempts[1].status
            == AttemptStatus.SKIPPED

            and providers[
                ProviderName.GROQ
            ].real_api_calls == 0

            and real_calls == 1
        )

    return False


# ---------------------------------------------------------
# Report generation
# ---------------------------------------------------------


def save_report(report):

    output_dir = Path(
        "data/evaluation/generation/results"
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    timestamp = datetime.now(
        timezone.utc
    ).strftime("%Y%m%d_%H%M%S_%f")

    output_path = output_dir / (
        f"{report['scenario']}_{timestamp}.json"
    )

    output_path.write_text(
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    return output_path


# ---------------------------------------------------------
# Run pipeline
# ---------------------------------------------------------


async def run_scenario(
    scenario: str,
):

    load_dotenv(
        override=False
    )

    config = GenerationConfig()

    routes = config.get_routes()

    if len(routes) != 3:

        raise RuntimeError(
            "All three generation routes must be "
            "configured for integration testing"
        )

    expected_providers = [
        ProviderName.GROQ,
        ProviderName.GROQ,
        ProviderName.GEMINI,
    ]

    if [
        route.provider for route in routes
    ] != expected_providers:

        raise RuntimeError(
            "Unexpected model routing configuration"
        )

    if config.primary_model == config.fallback_1_model:

        raise RuntimeError(
            "Primary and fallback models must differ"
        )

    print("=" * 65)

    print("GENERATION PIPELINE INTEGRATION TEST")

    print(f"Scenario: {scenario}")

    print(f"Primary: {config.primary_model}")

    print(f"Fallback 1: {config.fallback_1_model}")

    print(f"Fallback 2: {config.fallback_2_model}")

    print(
        f"Provider timeout: "
        f"{config.provider_timeout_seconds}s"
    )

    print(
        f"Global timeout: "
        f"{config.total_timeout_seconds}s"
    )

    async with AsyncExitStack() as stack:

        groq = FailureInjectionProvider(
            provider=GroqProvider(),

            scenario=scenario,

            primary_model=config.primary_model,
        )

        stack.push_async_callback(
            groq.aclose
        )

        gemini = FailureInjectionProvider(
            provider=GeminiProvider(),

            scenario=scenario,

            primary_model=config.primary_model,
        )

        stack.push_async_callback(
            gemini.aclose
        )

        providers = {
            ProviderName.GROQ: groq,
            ProviderName.GEMINI: gemini,
        }

        orchestrator = LLMOrchestrator(
            config=config,

            providers=providers,
        )

        context = create_context(
            empty=(
                scenario == "empty-context"
            )
        )

        started = time.perf_counter()

        result = await orchestrator.generate(
            context
        )

        elapsed = round(
            (
                time.perf_counter()
                - started
            ) * 1000,
            2,
        )

        passed = verify_scenario(
            scenario=scenario,

            result=result,

            config=config,

            providers=providers,
        )

        report = {

            "scenario": scenario,

            "test_passed": passed,

            "elapsed_ms": elapsed,

            "provider_statistics": {

                provider_name.value: {

                    "real_api_calls": (
                        provider.real_api_calls
                    ),

                    "injected_failures": (
                        provider.injected_failures
                    ),
                }

                for provider_name, provider
                in providers.items()
            },

            "response": result.model_dump(
                mode="json"
            ),

            "created_at": datetime.now(
                timezone.utc
            ).isoformat(),
        }

        print("\nGENERATION RESULT")

        print(
            result.model_dump_json(
                indent=2
            )
        )

        print("\nPROVIDER STATISTICS")

        print(
            json.dumps(
                report["provider_statistics"],
                indent=2,
            )
        )

        output_path = save_report(
            report
        )

        print(
            f"\nReport: {output_path}"
        )

        print(
            "\nTEST PASSED"
            if passed
            else "\nTEST FAILED"
        )

        return passed


def main():

    logging.basicConfig(
        level=logging.WARNING
    )

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--scenario",

        choices=SCENARIOS,

        default="normal",
    )

    args = parser.parse_args()

    passed = asyncio.run(
        run_scenario(
            scenario=args.scenario
        )
    )

    if not passed:

        raise SystemExit(1)


if __name__ == "__main__":

    main()