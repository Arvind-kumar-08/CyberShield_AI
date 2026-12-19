import asyncio
import os

import groq

from groq import AsyncGroq

from app.services.generation.generation_config import (
    ProviderName,
)

from app.services.generation.generation_schemas import (
    GenerationPrompt,
    ProviderResponse,
    TokenUsage,
)

from app.services.generation.exceptions import (
    GenerationTimeoutError,
    ProviderUnavailableError,
    ProviderConfigurationError,
    InvalidOutputError,
    ContentRefusedError,
)

from app.services.generation.providers.base_provider import (
    BaseLLMProvider,
)

from app.services.generation.providers.provider_utils import (
    ANSWER_JSON_SCHEMA,
    parse_retry_after,
    normalize_http_error,
    validate_completion,
)


class GroqProvider(BaseLLMProvider):

    def __init__(
        self,
        api_key: str | None = None,
    ):

        resolved_key = (
            api_key
            or os.getenv("GROQ_API_KEY")
        )

        if not resolved_key:

            raise ProviderConfigurationError(
                "GROQ_API_KEY is missing"
            )

        self.client = AsyncGroq(
            api_key=resolved_key,
            max_retries=0,
        )

    @property
    def name(self) -> ProviderName:

        return ProviderName.GROQ

    async def generate(
        self,
        prompt: GenerationPrompt,
        model: str,
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> ProviderResponse:

        try:

            async with asyncio.timeout(
                timeout_seconds
            ):

                response = await (
                    self.client.chat.completions.create(
                        model=model,

                        messages=[
                            {
                                "role": "system",
                                "content": (
                                    prompt.system_prompt
                                ),
                            },
                            {
                                "role": "user",
                                "content": (
                                    prompt.user_prompt
                                ),
                            },
                        ],

                        response_format={
                            "type": "json_schema",
                            "json_schema": {
                                "name": "generated_answer",
                                "strict": True,
                                "schema": ANSWER_JSON_SCHEMA,
                            },
                        },

                        reasoning_effort="low",

                        reasoning_format="hidden",

                        temperature=0.2,

                        max_completion_tokens=(
                            max_output_tokens
                        ),

                        timeout=timeout_seconds,

                        stream=False,
                    )
                )

        except (
            TimeoutError,
            groq.APITimeoutError,
        ):

            raise GenerationTimeoutError() from None

        except groq.APIConnectionError:

            raise ProviderUnavailableError() from None

        except groq.APIResponseValidationError:

            raise InvalidOutputError() from None

        except groq.APIStatusError as exc:

            headers = exc.response.headers

            retry_after = parse_retry_after(
                headers.get("retry-after")
            )

            body = exc.body

            error_code = None

            if isinstance(body, dict):

                details = body.get(
                    "error",
                    body,
                )

                if isinstance(details, dict):

                    error_code = details.get(
                        "code"
                    )

            raise normalize_http_error(
                status_code=exc.status_code,
                retry_after=retry_after,
                error_code=error_code,
            ) from None

        if not response.choices:

            raise InvalidOutputError(
                "Groq returned no completion choices"
            )

        choice = response.choices[0]

        message = choice.message

        if getattr(
            message,
            "refusal",
            None,
        ):

            raise ContentRefusedError()

        output = validate_completion(
            output=message.content,
            finish_reason=choice.finish_reason,
        )

        usage = response.usage

        return ProviderResponse(
            provider=self.name,

            model=model,

            raw_output=output,

            usage=TokenUsage(
                input_tokens=(
                    usage.prompt_tokens
                    if usage else None
                ),

                output_tokens=(
                    usage.completion_tokens
                    if usage else None
                ),

                total_tokens=(
                    usage.total_tokens
                    if usage else None
                ),
            ),

            finish_reason=choice.finish_reason,
        )

    async def aclose(self) -> None:

        await self.client.close()