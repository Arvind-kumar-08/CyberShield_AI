"""Typed read-only admin contracts; never serialize the raw persisted JSONB report."""
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID
from pydantic import BaseModel, Field, ConfigDict

Status = Literal["queued","running","needs_review","completed","failed","canceled"]
Outcome = Literal["success","abstained","failed","error","rejected"]
VersionStatus = Literal["pending","processing","ready","published","failed"]
SafeID = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,149}$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Count = Annotated[int, Field(ge=0,le=10**12)]
Fraction = Annotated[float, Field(ge=0,le=1,allow_inf_nan=False)]
Millis = Annotated[float, Field(ge=0,le=10**9,allow_inf_nan=False)]

class View(BaseModel):
    model_config=ConfigDict(extra="ignore", strict=True)

class JobView(View):
    id: UUID
    ingestion_job_id: UUID | None
    document_id: UUID
    document_title: str
    source_id: UUID
    source_name: str
    version_id: UUID
    version_number: int = Field(gt=0)
    version_status: VersionStatus
    is_current: bool
    profile: SafeID
    run_key: SafeID
    status: Status
    attempt_count: Count
    max_attempts: int = Field(ge=1,le=10)
    error_code: SafeID | None
    created_at: datetime
    available_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    lease_expires_at: datetime | None
    lease_expired: bool
    latest_attempt_elapsed_seconds: float | None = Field(ge=0)
    review_required: bool
    scope_sha256: Digest | None
    dataset_sha256: Digest | None
    report_sha256: Digest | None
    has_report: bool
    summary: dict[str,int | float | None] | None
    observed_at: datetime

class JobPage(View):
    items: list[JobView]
    total: Count
    limit: int
    offset: int
    observed_at: datetime

class JobCounts(View):
    queued: Count
    running: Count
    needs_review: Count
    completed: Count
    failed: Count
    canceled: Count

class JobSummary(View):
    total: Count
    counts: JobCounts
    expired_running: Count
    reports_available: Count
    observed_at: datetime

class Error(View):
    error_code: str
    detail: str
    request_id: str

class MetricValues(View):
    faithfulness: Fraction | None
    answer_relevance: Fraction | None
    answer_completeness: Fraction | None
    citation_correctness: Fraction | None
    citation_coverage: Fraction | None
    context_relevance: Fraction | None

class MetricMean(View):
    mean: Fraction | None
    evaluated_questions: Count

class TargetMetrics(View):
    faithfulness: MetricMean
    answer_relevance: MetricMean
    answer_completeness: MetricMean
    citation_correctness: MetricMean
    citation_coverage: MetricMean
    context_relevance: MetricMean

class RetrievalSummary(View):
    measured_questions: Count
    hit_rate: Fraction | None
    page_recall: Fraction | None
    mrr: Fraction | None

class Outcomes(View):
    success: Count = 0
    abstained: Count = 0
    rejected: Count = 0
    failed: Count = 0
    error: Count = 0

class TargetSummary(View):
    planned: Count
    attempted: Count
    semantically_evaluated: Count
    operational_errors: Count
    outcomes: Outcomes
    answerable_success_rate_all_attempted: Fraction | None
    answerable_success_rate_decided: Fraction | None
    decided_questions: Count
    retrieval: RetrievalSummary
    metrics: TargetMetrics

class CaseRetrieval(View):
    returned_chunks: Count
    gold_pages: Count
    matched_gold_pages: Count
    page_recall: Fraction
    hit: bool
    reciprocal_rank: Fraction

class JudgeUsage(View):
    prompt_token_count: Count | None
    candidates_token_count: Count | None
    total_token_count: Count | None

class Case(View):
    actual_status: Outcome
    evaluation_status: Literal["evaluated","not_applicable","operational_error"]
    retrieval: CaseRetrieval | None
    pipeline_ms: Millis | None = None
    judge_latency_ms: Millis | None = None
    judge_usage: JudgeUsage | None = None
    metrics: MetricValues | None = None
    provider: SafeID | None = None
    model: SafeID | None = None
    error_code: SafeID | None = None
    label_review_required: bool = False

class TargetCase(Case):
    question_id: SafeID
    retrieval_strategy: SafeID | None = None

class TargetScope(View):
    version_id: str  # validated below using UUID in repository
    source_sha256: Digest
    chunk_count: Count
    embedding_model: SafeID
    input_format: SafeID

class Rewrite(View):
    mode: Literal["off","conditional","always"]
    model: SafeID
    timeout_seconds: Millis
    max_output_tokens: Count
    prompt_version: SafeID

class Configuration(View):
    judge_model: SafeID
    judge_prompt_version: SafeID
    rewrite: Rewrite
    reranking_enabled: bool
    retrieval_timeout_seconds: Millis
    rerank_timeout_seconds: Millis
    caches_enabled: bool
    guardrails_required: bool
    delay_seconds: Count

class TargetReport(View):
    report_version: Literal["target-evaluation-v1"]
    status: Literal["needs_review"]
    scope_mode: Literal["target_only"]
    scope: TargetScope
    scope_sha256: Digest
    dataset_sha256: Digest
    review_status: Literal["provisional"]
    semantic_labels_verified: Literal[False]
    results: list[TargetCase] = Field(min_length=1,max_length=5)
    summary: TargetSummary
    configuration: Configuration

class Delta(View):
    paired_questions: Count
    baseline_mean: Fraction | None
    candidate_mean: Fraction | None
    delta: Annotated[float,Field(ge=-1,le=1,allow_inf_nan=False)] | None

class SemanticDeltas(View):
    faithfulness: Delta
    answer_relevance: Delta
    answer_completeness: Delta
    citation_correctness: Delta
    citation_coverage: Delta
    context_relevance: Delta

class RetrievalDeltas(View):
    hit: Delta
    page_recall: Delta
    reciprocal_rank: Delta

class StatusChange(View):
    question_id: SafeID
    baseline: Outcome
    candidate: Outcome

class RegressionSummary(View):
    paired_questions: Count
    operational_errors: Count
    status_changes: list[StatusChange] = Field(max_length=6)
    answerability_review_required: list[SafeID] = Field(max_length=6)
    route_changed_questions: list[SafeID] = Field(max_length=6)
    semantic_deltas: SemanticDeltas
    retrieval_deltas: RetrievalDeltas

class RegressionSelection(View):
    profile: Literal["paired-stratified-v1"]
    selected: Count
    total_test_questions: Count
    full_test_split: bool

class RegressionPair(View):
    question_id: SafeID
    expected_answerable: bool
    baseline: Case
    candidate: Case

# JSON array is the worker's canonical representation. Validate UUID strings in repository.
class ScopeVersion(View):
    version_id: str
    source_sha256: Digest
    chunk_count: Count

class Scope(View):
    sha256: Digest
    versions: list[ScopeVersion] = Field(min_length=1)

class Scopes(View):
    baseline: Scope
    candidate: Scope

class RegressionReport(View):
    report_version: Literal["continuous-regression-v1"]
    status: Literal["needs_review"]
    dataset_sha256: Digest
    dataset_review_status: Literal["frozen"]
    candidate_answerability_verified: Literal[False]
    selection: RegressionSelection
    scopes: Scopes
    pairs: list[RegressionPair] = Field(min_length=3,max_length=6)
    summary: RegressionSummary
    configuration: Configuration

class Usage(View):
    input_tokens: Count | None
    output_tokens: Count | None
    total_tokens: Count | None

class Generation(View):
    dataset_sha256: Digest
    model: SafeID
    latency_ms: Millis
    usage: Usage

class EvaluationUsage(View):
    scope: Literal["candidate_generator_and_semantic_judges_only"]
    reported_calls: Count
    known: Usage
    missing: Usage

class ReportView(View):
    report_version: Literal["continuous-worker-v1"]
    status: Literal["needs_review"]
    job_id: str
    version_id: str
    attempt: Count
    scope_sha256: Digest
    frozen_dataset_sha256: Digest
    stored_report_sha256: Digest
    integrity_verified: Literal[True]
    dataset_generation: Generation
    elapsed_ms: Millis
    evaluation_model_usage: EvaluationUsage
    target: TargetReport
    regression: RegressionReport
