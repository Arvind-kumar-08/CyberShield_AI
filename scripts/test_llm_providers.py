import argparse
import asyncio
import json
import time
from types import SimpleNamespace

from dotenv import load_dotenv

from app.services.generation.generation_config import (
    GenerationConfig,
    ProviderName,
)

from app.services.generation.generation_schemas import (
    GenerationPrompt,
    GeneratedAnswer,
    AnswerStatus,
)

from app.services.generation.prompt_builder import (
    SYSTEM_PROMPT,
    PROMPT_VERSION,
)

from app.services.generation.citation_validator import (
    CitationValidator,
)

from app.services.generation.exceptions import (
    GenerationError,
)

from app.services.generation.providers.groq_provider import (
    GroqProvider,
)

from app.services.generation.providers.gemini_provider import (
    GeminiProvider,
)


def create_test_prompt() -> GenerationPrompt:

    payload = {

        "question": (
            "How can I identify a phishing email?"
        ),

        "allowed_source_ids": [
            "S1",
            "S2",
        ],

        "evidence": [
            {
                "citation_id": "S1",
                "content": (
                    "Phishing emails may contain "
                    "unexpected requests for "
                    "passwords or banking details."
                ),
            },
            {
                "citation_id": "S2",
                "content": (
                    "Users should verify the sender "
                    "and avoid suspicious links."
                ),
            },
        ],
    }

    return GenerationPrompt(
        system_prompt=SYSTEM_PROMPT,

        user_prompt=json.dumps(
            payload,
            ensure_ascii=False,
        ),

        prompt_version=PROMPT_VERSION,
    )


async def test_provider(
    route_name: str,
):

    load_dotenv(
        override=False
    )

    config = GenerationConfig()

    route_mapping = {

        "primary": (
            config.primary_provider,
            config.primary_model,
        ),

        "fallback1": (
            config.fallback_1_provider,
            config.fallback_1_model,
        ),

        "fallback2": (
            config.fallback_2_provider,
            config.fallback_2_model,
        ),
    }

    provider_name, model = (
        route_mapping[route_name]
    )

    if not model.strip():

        raise RuntimeError(
            "Selected model is not configured"
        )

    if provider_name == ProviderName.GROQ:

        provider = GroqProvider()

    else:

        provider = GeminiProvider()

    prompt = create_test_prompt()

    try:

        print("=" * 65)

        print(
            "LLM PROVIDER TEST"
        )

        print(
            f"Provider: {provider.name.value}"
        )

        print(
            f"Model: {model}"
        )

        started = time.perf_counter()

        response = await provider.generate(
            prompt=prompt,

            model=model,

            max_output_tokens=(
                config.max_output_tokens
            ),

            timeout_seconds=(
                config.provider_timeout_seconds
            ),
        )

        latency = (
            time.perf_counter() - started
        ) * 1000

        answer = (
            GeneratedAnswer.model_validate_json(
                response.raw_output
            )
        )

        if (
            answer.status
            != AnswerStatus.ANSWERED
        ):

            raise RuntimeError(
                "Model abstained on answerable test"
            )

        test_context = SimpleNamespace(
            sources={
                "S1": {},
                "S2": {},
            }
        )

        validation = CitationValidator().validate(
            answer=answer.answer,

            context=test_context,

            require_citations=True,
        )

        print(
            f"\nLatency: {latency:.2f} ms"
        )

        print("\nTOKEN USAGE")

        print(
            response.usage.model_dump_json(
                indent=2
            )
        )

        print("\nGENERATED ANSWER")

        print(
            answer.model_dump_json(
                indent=2
            )
        )

        print("\nCITATION VALIDATION")

        print(
            validation.model_dump_json(
                indent=2
            )
        )

        if not validation.valid:

            raise RuntimeError(
                "Citation validation failed"
            )

        print("\nTEST PASSED")

    except GenerationError as exc:

        print(
            f"\nError code: {exc.code}"
        )

        print(
            f"Failure scope: {exc.scope.value}"
        )

        print(
            "Retry after: "
            f"{exc.retry_after_seconds}"
        )

        raise SystemExit(1) from None

    finally:

        await provider.aclose()


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--route",

        choices=[
            "primary",
            "fallback1",
            "fallback2",
        ],

        default="primary",
    )

    args = parser.parse_args()

    asyncio.run(
        test_provider(args.route)
    )


if __name__ == "__main__":

    main()