import asyncio
import logging
import time

from pydantic import ValidationError

from app.services.generation.context_schemas import (
    ContextBundle,
)

from app.services.generation.generation_config import (
    GenerationConfig,
    ProviderName,
)

from app.services.generation.generation_schemas import (
    AnswerStatus,
    AttemptStatus,
    GeneratedAnswer,
    GenerationAttempt,
    GenerationDiagnostics,
    GenerationResponse,
    GenerationStatus,
    TokenUsage,
)

from app.services.generation.exceptions import (
    GenerationError,
    FailureScope,
    GenerationTimeoutError,
    InvalidOutputError,
    InvalidCitationError,
    InvalidGenerationRequestError,
    UnknownRateLimitError,
    ProviderConfigurationError,
    GenerationDeadlineExceededError,
)

from app.services.generation.providers.base_provider import (
    BaseLLMProvider,
)

from app.services.generation.prompt_builder import (
    PromptBuilder,
    PROMPT_VERSION,
)

from app.services.generation.citation_validator import (
    CitationValidator,
)


logger = logging.getLogger(__name__)


ABSTENTION_MESSAGE = (
    "I could not find enough verified information "
    "in the available knowledge base to answer "
    "this question."
)


FAILURE_MESSAGE = (
    "I could not generate a verified answer "
    "at this time. Please try again later."
)


class LLMOrchestrator:

    def __init__(
        self,
        config: GenerationConfig,
        providers: dict[
            ProviderName,
            BaseLLMProvider,
        ],
        prompt_builder: PromptBuilder | None = None,
        citation_validator: CitationValidator | None = None,
    ):

        self.config = config

        self.providers = dict(providers)

        self.prompt_builder = (
            prompt_builder or PromptBuilder()
        )

        self.citation_validator = (
            citation_validator or CitationValidator()
        )

        self.routes = config.get_routes()

        self._validate_providers()

    def _validate_providers(self):

        for route in self.routes:

            provider = self.providers.get(
                route.provider
            )

            if provider is None:

                raise ProviderConfigurationError(
                    f"Provider missing: "
                    f"{route.provider.value}"
                )

            if provider.name != route.provider:

                raise ProviderConfigurationError(
                    "Provider registry mismatch"
                )

    @staticmethod
    def _elapsed_ms(
        started: float,
    ) -> float:

        return round(
            (time.perf_counter() - started) * 1000,
            3,
        )

    @staticmethod
    def _parse_response(
        raw_output: str,
    ) -> GeneratedAnswer:

        try:

            return (
                GeneratedAnswer.model_validate_json(
                    raw_output
                )
            )

        except ValidationError:

            raise InvalidOutputError() from None

    def _finalize(
        self,
        response: GenerationResponse,
        started: float,
    ) -> GenerationResponse:

        response.diagnostics.total_latency_ms = (
            self._elapsed_ms(started)
        )

        logger.info(
            "llm_generation_completed",
            extra={
                "request_id": response.request_id,
                "status": response.status.value,
                "provider": (
                    response.provider.value
                    if response.provider else None
                ),
                "model": response.model,
                "fallback_used": (
                    response.diagnostics.fallback_used
                ),
                "attempt_count": len(
                    response.diagnostics.attempts
                ),
                "latency_ms": (
                    response.diagnostics.total_latency_ms
                ),
                "error_code": response.error_code,
            },
        )

        return response

    async def generate(
        self,
        context: ContextBundle,
    ) -> GenerationResponse:

        started = time.perf_counter()

        deadline = (
            started
            + self.config.total_timeout_seconds
        )

        request_id = str(
            context.request_id
        )

        diagnostics = GenerationDiagnostics(
            prompt_version=PROMPT_VERSION,
        )

        if not context.query.strip():

            raise InvalidGenerationRequestError(
                "Question cannot be empty"
            )

        # No evidence: do not call any model.

        if not context.passages:

            return self._finalize(
                GenerationResponse(
                    request_id=request_id,

                    status=GenerationStatus.ABSTAINED,

                    answer=ABSTENTION_MESSAGE,

                    diagnostics=diagnostics,
                ),
                started,
            )

        prompt = self.prompt_builder.build(
            context
        )

        diagnostics.prompt_version = (
            prompt.prompt_version
        )

        blocked_providers = set()

        last_error: GenerationError | None = None

        # Execute routes in their configured priority order.

        for index, route in enumerate(
            self.routes
        ):

            remaining = (
                deadline - time.perf_counter()
            )

            if remaining <= 0:

                last_error = (
                    GenerationDeadlineExceededError()
                )

                break

            # Skip models from unavailable providers.

            if route.provider in blocked_providers:

                diagnostics.attempts.append(
                    GenerationAttempt(
                        provider=route.provider,

                        model=route.model,

                        status=AttemptStatus.SKIPPED,

                        error_code=(
                            "provider_temporarily_blocked"
                        ),
                    )
                )

                continue

            attempt_timeout = min(
                self.config.provider_timeout_seconds,
                remaining,
            )

            provider = self.providers[
                route.provider
            ]

            attempt_started = time.perf_counter()

            usage = TokenUsage()

            diagnostics.fallback_used = index > 0

            diagnostics.fallback_level = index

            try:

                try:

                    async with asyncio.timeout(
                        attempt_timeout
                    ):

                        provider_response = (
                            await provider.generate(
                                prompt=prompt,

                                model=route.model,

                                max_output_tokens=(
                                    self.config.max_output_tokens
                                ),

                                timeout_seconds=(
                                    attempt_timeout
                                ),
                            )
                        )

                except TimeoutError:

                    raise GenerationTimeoutError() from None

                usage = provider_response.usage

                if (
                    provider_response.provider
                    != route.provider
                    or provider_response.model
                    != route.model
                ):

                    raise InvalidOutputError(
                        "Provider response route mismatch"
                    )

                generated = self._parse_response(
                    provider_response.raw_output
                )

                # A valid abstention is not a failure.

                if (
                    generated.status
                    == AnswerStatus.INSUFFICIENT_EVIDENCE
                ):

                    diagnostics.attempts.append(
                        GenerationAttempt(
                            provider=route.provider,

                            model=route.model,

                            status=AttemptStatus.SUCCESS,

                            latency_ms=self._elapsed_ms(
                                attempt_started
                            ),

                            usage=usage,
                        )
                    )

                    return self._finalize(
                        GenerationResponse(
                            request_id=request_id,

                            status=GenerationStatus.ABSTAINED,

                            answer=ABSTENTION_MESSAGE,

                            provider=route.provider,

                            model=route.model,

                            diagnostics=diagnostics,
                        ),
                        started,
                    )

                # Validate generated citation references.

                validation = (
                    self.citation_validator.validate(
                        answer=generated.answer,

                        context=context,

                        require_citations=True,
                    )
                )

                if not validation.valid:

                    raise InvalidCitationError()

                # Do not return an answer after the deadline.

                if time.perf_counter() >= deadline:

                    raise GenerationDeadlineExceededError()

                diagnostics.attempts.append(
                    GenerationAttempt(
                        provider=route.provider,

                        model=route.model,

                        status=AttemptStatus.SUCCESS,

                        latency_ms=self._elapsed_ms(
                            attempt_started
                        ),

                        usage=usage,
                    )
                )

                return self._finalize(
                    GenerationResponse(
                        request_id=request_id,

                        status=GenerationStatus.SUCCESS,

                        answer=generated.answer,

                        provider=route.provider,

                        model=route.model,

                        cited_ids=validation.cited_ids,

                        diagnostics=diagnostics,
                    ),
                    started,
                )

            except GenerationError as exc:

                last_error = exc

                diagnostics.attempts.append(
                    GenerationAttempt(
                        provider=route.provider,

                        model=route.model,

                        status=AttemptStatus.FAILED,

                        latency_ms=self._elapsed_ms(
                            attempt_started
                        ),

                        error_code=exc.code,

                        usage=usage,
                    )
                )

                logger.warning(
                    "llm_generation_attempt_failed",
                    extra={
                        "request_id": request_id,
                        "provider": route.provider.value,
                        "model": route.model,
                        "error_code": exc.code,
                        "recoverable": exc.recoverable,
                        "failure_scope": exc.scope.value,
                    },
                )

                # Stop on non-recoverable errors.

                if not exc.recoverable:

                    break

                # Provider outage or provider-level quota failure:
                # skip other models on the same provider.

                if (
                    exc.scope == FailureScope.PROVIDER
                    or isinstance(
                        exc,
                        UnknownRateLimitError,
                    )
                ):

                    blocked_providers.add(
                        route.provider
                    )

                # Otherwise try the next eligible route.

                continue

        # All eligible routes failed or deadline expired.

        return self._finalize(
            GenerationResponse(
                request_id=request_id,

                status=GenerationStatus.FAILED,

                answer=FAILURE_MESSAGE,

                error_code=(
                    last_error.code
                    if last_error
                    else "all_routes_failed"
                ),

                diagnostics=diagnostics,
            ),
            started,
        )