from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class EvidenceVerdict(str, Enum):

    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    CONTRADICTED = "contradicted"


class FactCoverage(str, Enum):

    COMPLETE = "complete"
    PARTIAL = "partial"
    MISSING = "missing"
    CONTRADICTED = "contradicted"


class AnswerRelevance(str, Enum):

    RELEVANT = "relevant"
    PARTIALLY_RELEVANT = "partially_relevant"
    IRRELEVANT = "irrelevant"


class CitationAssessment(BaseModel):

    model_config = ConfigDict(extra="forbid")

    citation_id: str

    verdict: EvidenceVerdict

    reason: str


class ClaimAssessment(BaseModel):

    model_config = ConfigDict(extra="forbid")

    claim: str = Field(min_length=1)

    verdict: EvidenceVerdict

    reason: str

    citations: list[CitationAssessment] = Field(
        default_factory=list
    )


class ReferenceFactAssessment(BaseModel):

    model_config = ConfigDict(extra="forbid")

    fact_id: str

    coverage: FactCoverage

    reason: str


class PassageAssessment(BaseModel):

    model_config = ConfigDict(extra="forbid")

    citation_id: str

    relevant: bool

    reason: str


class JudgeResult(BaseModel):

    model_config = ConfigDict(extra="forbid")

    claims: list[ClaimAssessment]

    reference_facts: list[ReferenceFactAssessment]

    passages: list[PassageAssessment]

    answer_relevance: AnswerRelevance

    relevance_reason: str


class EvaluationMetrics(BaseModel):

    faithfulness: float | None = Field(
        default=None, ge=0, le=1
    )

    answer_relevance: float | None = Field(
        default=None, ge=0, le=1
    )

    answer_completeness: float | None = Field(
        default=None, ge=0, le=1
    )

    citation_correctness: float | None = Field(
        default=None, ge=0, le=1
    )

    citation_coverage: float | None = Field(
        default=None, ge=0, le=1
    )

    context_relevance: float | None = Field(
        default=None, ge=0, le=1
    )

    claim_count: int = Field(default=0, ge=0)

    supported_claim_count: int = Field(default=0, ge=0)

    unsupported_claim_count: int = Field(default=0, ge=0)

    contradicted_claim_count: int = Field(default=0, ge=0)