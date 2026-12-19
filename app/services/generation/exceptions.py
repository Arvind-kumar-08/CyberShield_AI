from enum import Enum


class FailureScope(str, Enum):

    MODEL = "model"

    PROVIDER = "provider"

    UNKNOWN = "unknown"


class GenerationError(Exception):

    code = "generation_error"

    recoverable = False

    scope = FailureScope.UNKNOWN

    def __init__(
        self,
        message: str | None = None,
        retry_after_seconds: float | None = None,
    ):

        super().__init__(
            message or self.code
        )

        self.retry_after_seconds = (
            retry_after_seconds
        )


class ModelUnavailableError(GenerationError):

    code = "model_unavailable"

    recoverable = True

    scope = FailureScope.MODEL


class ProviderUnavailableError(GenerationError):

    code = "provider_unavailable"

    recoverable = True

    scope = FailureScope.PROVIDER


class ModelRateLimitError(GenerationError):

    code = "model_rate_limit"

    recoverable = True

    scope = FailureScope.MODEL


class ProviderRateLimitError(GenerationError):

    code = "provider_rate_limit"

    recoverable = True

    scope = FailureScope.PROVIDER


class UnknownRateLimitError(GenerationError):

    code = "unknown_rate_limit"

    recoverable = True

    scope = FailureScope.UNKNOWN


class GenerationTimeoutError(GenerationError):

    code = "generation_timeout"

    recoverable = True


class InvalidOutputError(GenerationError):

    code = "invalid_model_output"

    recoverable = True

    scope = FailureScope.MODEL


class InvalidCitationError(GenerationError):

    code = "invalid_citations"

    recoverable = True

    scope = FailureScope.MODEL


class ProviderAuthenticationError(GenerationError):

    code = "provider_authentication_error"

    recoverable = False

    scope = FailureScope.PROVIDER


class ProviderConfigurationError(GenerationError):

    code = "provider_configuration_error"

    recoverable = False

    scope = FailureScope.PROVIDER


class InvalidGenerationRequestError(GenerationError):

    code = "invalid_generation_request"

    recoverable = False


class GenerationDeadlineExceededError(
    GenerationError
):

    code = "generation_deadline_exceeded"

    recoverable = False

class ContentRefusedError(GenerationError):

    code = "content_refused"

    recoverable = False

    scope = FailureScope.MODEL   