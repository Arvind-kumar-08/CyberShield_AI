"""Content-free guardrail projection and analytics, including rejected requests."""
from collections import Counter
from collections.abc import Mapping
from typing import Literal

from app.schemas.monitoring_analytics import AnalyticCoverage, LatencyStats
from app.services.observability.monitoring_analytics import coverage, latency_stats
from app.services.observability.telemetry_schemas import GuardrailMetric, GuardrailStageMetric, MetricModel

REASONS = {
    "input_policy", "input_policy_passed", "output_policy", "output_policy_passed",
    "invalid_query", "invalid_question_context", "invalid_answer",
    "unknown_rail_status", "unverified_rail_result", "rail_timeout",
    "rail_execution_error", "generation_failed",
}
CODES = {"rag_input_blocked", "rag_output_blocked", "rag_guardrail_unavailable", "rag_invalid_input"}


def project_guardrails(raw, error_code=None, rejected_stage=None):
    if not isinstance(raw, Mapping) or not raw:
        return None
    stages = {}
    for stage in ("input", "output"):
        data = raw.get(stage)
        if not isinstance(data, Mapping):
            return None
        reason = data.get("reason")
        model = data.get("model")
        policy = data.get("policy_version")
        stages[stage] = GuardrailStageMetric(
            status=data.get("status"),
            reason=reason if isinstance(reason, str) and reason in REASONS else None,
            attempted=data.get("attempted"),
            latency_ms=data.get("latency_ms"),
            model=model if model in ("openai/gpt-oss-20b", "gemini-3.5-flash-lite") else None,
            policy_version=policy if policy == f"cybershield-{stage}-v1" else None,
        )
    return GuardrailMetric(
        **stages,
        error_code=error_code if error_code in CODES else None,
        rejected_stage=rejected_stage if rejected_stage in ("input", "output") else None,
    )


def capture_guardrails(result):
    diagnostics = result.get("diagnostics") if isinstance(result, Mapping) else getattr(result, "diagnostics", None)
    raw = diagnostics.get("guardrails") if isinstance(diagnostics, Mapping) else getattr(diagnostics, "guardrails", None)
    return project_guardrails(raw)


class StageAnalytics(MetricModel):
    status_counts: dict[str, int]
    attempted_checks: int
    unknown_attempt_checks: int
    attempted_checks_without_token_usage: int
    stage_latency: LatencyStats
    attempted_latency: LatencyStats


class GuardrailAnalytics(MetricModel):
    coverage: AnalyticCoverage
    observed_requests: int
    unobserved_requests: int
    rejected_requests: int
    rejection_codes: dict[str, int]
    answer_cache_hits_observed: int
    answer_cache_hits_output_allowed: int
    token_usage_available: Literal[False] = False
    input: StageAnalytics
    output: StageAnalytics


def _stage(stages):
    attempted = [s for s in stages if s.attempted is True]
    return StageAnalytics(
        status_counts=dict(Counter(s.status for s in stages)),
        attempted_checks=len(attempted),
        unknown_attempt_checks=sum(s.attempted is None and s.status != "not_run" for s in stages),
        attempted_checks_without_token_usage=len(attempted),
        stage_latency=latency_stats(s.latency_ms for s in stages),
        attempted_latency=latency_stats(s.latency_ms for s in attempted),
    )


def build_guardrail_analytics(window, rows):
    observed = [e for _, e in rows if e.guardrails is not None]
    rejected = Counter(e.guardrails.error_code for e in observed if e.guardrails.error_code)
    cached = [e for e in observed if e.rag and e.rag.answer_cache.state == "hit"]
    return GuardrailAnalytics(
        coverage=coverage(window, rows),
        observed_requests=len(observed),
        unobserved_requests=len(rows)-len(observed),
        rejected_requests=sum(rejected.values()),
        rejection_codes=dict(rejected),
        answer_cache_hits_observed=len(cached),
        answer_cache_hits_output_allowed=sum(e.guardrails.output.status == "allowed" for e in cached),
        input=_stage([e.guardrails.input for e in observed]),
        output=_stage([e.guardrails.output for e in observed]),
    )
