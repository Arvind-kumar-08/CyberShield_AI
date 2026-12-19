import math

from app.services.generation.exceptions import (
    GenerationError,
    GenerationTimeoutError,
    ModelUnavailableError,
    ProviderUnavailableError,
    UnknownRateLimitError,
    ProviderAuthenticationError,
    InvalidGenerationRequestError,
    InvalidOutputError,
    ContentRefusedError,
)


ANSWER_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "enum": [
                "answered",
                "insufficient_evidence",
            ],
        },
        "answer": {
            "type": "string",
        },
    },
    "required": [
        "status",
        "answer",
    ],
    "additionalProperties": False,
}


def parse_retry_after(
    value: str | None,
) -> float | None:

    if value is None:
        return None

    try:

        seconds = float(value)

    except (ValueError, TypeError):

        return None

    if (
        not math.isfinite(seconds)
        or seconds < 0
    ):

        return None

    return seconds


def normalize_http_error(
    status_code: int,
    retry_after: float | None = None,
    error_code: str | None = None,
) -> GenerationError:

    if status_code == 429:

        return UnknownRateLimitError(
            retry_after_seconds=retry_after
        )

    if status_code in (401, 403):

        return ProviderAuthenticationError()

    if status_code == 404:

        return ModelUnavailableError()

    if error_code in (
        "model_not_found",
        "model_decommissioned",
    ):

        return ModelUnavailableError()

    if (
        status_code == 400
        and error_code == "json_validate_failed"
    ):

        return InvalidOutputError()

    if status_code in (408, 504):

        return GenerationTimeoutError()

    if (
        status_code == 503
        or 500 <= status_code < 600
    ):

        return ProviderUnavailableError()

    return InvalidGenerationRequestError(
        f"Provider rejected request: HTTP {status_code}"
    )


def validate_completion(
    output: str | None,
    finish_reason: str | None,
) -> str:

    reason = (
        finish_reason or ""
    ).lower()

    if reason in {
        "content_filter",
        "safety",
        "blocklist",
        "prohibited_content",
        "recitation",
        "spii",
    }:

        raise ContentRefusedError()

    if reason in {
        "length",
        "max_tokens",
    }:

        raise InvalidOutputError(
            "Model output was truncated"
        )

    if reason != "stop":

        raise InvalidOutputError(
            "Unexpected completion status"
        )

    if not output or not output.strip():

        raise InvalidOutputError(
            "Provider returned empty output"
        )

    return output.strip()