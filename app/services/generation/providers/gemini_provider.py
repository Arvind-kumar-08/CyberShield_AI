import asyncio
import os

import httpx

from google import genai

from google.genai import (
    types,
    errors,
)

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
    normalize_http_error,
    parse_retry_after,
    validate_completion,
)


class GeminiProvider(BaseLLMProvider):

    def __init__(
        self,
        api_key: str | None = None,
    ):

        resolved_key = (
            api_key
            or os.getenv("GEMINI_API_KEY")
        )

        if not resolved_key:

            raise ProviderConfigurationError(
                "GEMINI_API_KEY is missing"
            )

        self.client = genai.Client(
            api_key=resolved_key,

            vertexai=False,

            http_options=types.HttpOptions(
                retry_options=types.HttpRetryOptions(
                    attempts=1,
                )
            ),
        )

        self.async_client = self.client.aio

    @property
    def name(self) -> ProviderName:

        return ProviderName.GEMINI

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
                    self.async_client.models.generate_content(
                        model=model,

                        contents=prompt.user_prompt,

                        config=types.GenerateContentConfig(

                            system_instruction=(
                                prompt.system_prompt
                            ),

                            response_mime_type=(
                                "application/json"
                            ),

                            response_json_schema=(
                                ANSWER_JSON_SCHEMA
                            ),

                            max_output_tokens=(
                                max_output_tokens
                            ),

                            thinking_config=types.ThinkingConfig(
                                thinking_level="LOW"
                            ),
                        ),
                    )
                )

        except (
            TimeoutError,
            httpx.TimeoutException,
        ):

            raise GenerationTimeoutError() from None

        except httpx.TransportError:

            raise ProviderUnavailableError() from None

        except errors.APIError as exc:

            retry_after = None

            http_response = getattr(
                exc,
                "response",
                None,
            )

            if http_response is not None:

                headers = getattr(
                    http_response,
                    "headers",
                    {},
                )

                retry_after = parse_retry_after(
                    headers.get("retry-after")
                )

            raise normalize_http_error(
                status_code=exc.code,
                retry_after=retry_after,
            ) from None

        feedback = response.prompt_feedback

        if feedback:

            block_reason = feedback.block_reason

            if block_reason:

                reason = getattr(
                    block_reason,
                    "value",
                    str(block_reason),
                )

                if reason != "BLOCKED_REASON_UNSPECIFIED":

                    raise ContentRefusedError()

        if not response.candidates:

            raise InvalidOutputError(
                "Gemini returned no candidates"
            )

        candidate = response.candidates[0]

        finish_reason = candidate.finish_reason

        normalized_reason = getattr(
            finish_reason,
            "value",
            str(finish_reason),
        )

        # Validate finish reason before accessing text.

        if normalized_reason.lower() != "stop":

            validate_completion(
                output=None,
                finish_reason=normalized_reason,
            )

        output = validate_completion(
            output=response.text,
            finish_reason=normalized_reason,
        )

        usage = response.usage_metadata

        output_tokens = None

        if usage:

            candidate_tokens = (
                usage.candidates_token_count
            )

            thinking_tokens = getattr(
                usage,
                "thoughts_token_count",
                None,
            )

            if (
                candidate_tokens is not None
                or thinking_tokens is not None
            ):

                output_tokens = (
                    (candidate_tokens or 0)
                    + (thinking_tokens or 0)
                )

        return ProviderResponse(
            provider=self.name,

            model=model,

            raw_output=output,

            usage=TokenUsage(
                input_tokens=(
                    usage.prompt_token_count
                    if usage else None
                ),

                output_tokens=output_tokens,

                total_tokens=(
                    usage.total_token_count
                    if usage else None
                ),
            ),

            finish_reason=normalized_reason,
        )

    async def aclose(self) -> None:

        try:

            await self.async_client.aclose()

        finally:

            self.client.close()