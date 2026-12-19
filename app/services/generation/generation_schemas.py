from enum import Enum

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from app.services.generation.generation_config import (
    ProviderName,
)


class AnswerStatus(str, Enum):

    ANSWERED = "answered"

    INSUFFICIENT_EVIDENCE = (
        "insufficient_evidence"
    )


class GenerationStatus(str, Enum):

    SUCCESS = "success"
    ABSTAINED = "abstained"
    FAILED = "failed"


class AttemptStatus(str, Enum):

    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"


class GenerationPrompt(BaseModel):

    model_config = ConfigDict(frozen=True)

    system_prompt: str = Field(min_length=1)

    user_prompt: str = Field(min_length=1)

    prompt_version: str = "generation-v1"


class TokenUsage(BaseModel):

    input_tokens: int | None = Field(
        default=None,
        ge=0,
    )

    output_tokens: int | None = Field(
        default=None,
        ge=0,
    )

    total_tokens: int | None = Field(
        default=None,
        ge=0,
    )


class ProviderResponse(BaseModel):

    provider: ProviderName

    model: str

    raw_output: str

    usage: TokenUsage = Field(
        default_factory=TokenUsage
    )

    finish_reason: str | None = None


class GeneratedAnswer(BaseModel):

    model_config = ConfigDict(
        extra="forbid"
    )

    status: AnswerStatus

    answer: str = Field(
        max_length=20000
    )

    @model_validator(mode="after")
    def validate_answer(self):

        if (
            self.status == AnswerStatus.ANSWERED
            and not self.answer.strip()
        ):

            raise ValueError(
                "Answered response cannot be empty"
            )

        return self


class GenerationAttempt(BaseModel):

    provider: ProviderName

    model: str

    status: AttemptStatus

    latency_ms: float = Field(
        default=0,
        ge=0,
    )

    error_code: str | None = None

    usage: TokenUsage = Field(
        default_factory=TokenUsage
    )


class GenerationDiagnostics(BaseModel):

    attempts: list[GenerationAttempt] = Field(
        default_factory=list
    )

    fallback_used: bool = False

    fallback_level: int | None = Field(
        default=None,
        ge=0,
    )

    total_latency_ms: float = Field(
        default=0,
        ge=0,
    )

    prompt_version: str = "generation-v1"

    # True only when the current request reused a cached answer.
    cache_hit: bool = False

    cache_lookup_ms: float = Field(
        default=0,
        ge=0,
    )


class GenerationResponse(BaseModel):

    request_id: str

    status: GenerationStatus

    answer: str | None = None

    provider: ProviderName | None = None

    model: str | None = None

    cited_ids: list[str] = Field(
        default_factory=list
    )

    error_code: str | None = None

    diagnostics: GenerationDiagnostics = Field(
        default_factory=GenerationDiagnostics
    )
