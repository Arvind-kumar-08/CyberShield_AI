"""Aggregate validated events without reading payloads or guessing usage."""
from collections import defaultdict
from datetime import timedelta

from app.schemas.monitoring_usage import (
    RouteUsage, ProviderUsage, ModelUsage, RerankerUsage, FallbackUsage,
    TokenUsageAnalytics, UsageBucket, QueryRewriteUsage,
)
from app.services.observability.loki_client import MonitoringUnavailable, ns
from app.services.observability.monitoring_analytics import (
    coverage, rate, latency_stats, choose_buckets,
)


def route_usage(attempts):
    executed = [a for a in attempts if a.status != "skipped"]
    successful = sum(a.status == "success" for a in executed)
    return RouteUsage(
        attempted_routes=len(executed),
        successful_routes=successful,
        failed_routes=len(executed)-successful,
        skipped_routes=len(attempts)-len(executed),
        known_input_tokens=sum(a.input_tokens or 0 for a in executed),
        known_output_tokens=sum(a.output_tokens or 0 for a in executed),
        known_reported_total_tokens=sum(a.total_tokens or 0 for a in executed),
        attempts_missing_input=sum(a.input_tokens is None for a in executed),
        attempts_missing_output=sum(a.output_tokens is None for a in executed),
        attempts_missing_total=sum(a.total_tokens is None for a in executed),
        success_rate_percent=rate(successful,len(executed)),
        attempt_latency=latency_stats(a.latency_ms for a in executed),
    )


def reranker_usage(rags):
    attempted = [r for r in rags if r.reranking_attempted]
    return RerankerUsage(
        attempted_requests=len(attempted),
        applied_requests=sum(r.reranking_applied for r in attempted),
        known_input_tokens=sum(r.reranker_input_tokens or 0 for r in attempted),
        known_output_tokens=sum(r.reranker_output_tokens or 0 for r in attempted),
        attempts_missing_input=sum(r.reranker_input_tokens is None for r in attempted),
        attempts_missing_output=sum(r.reranker_output_tokens is None for r in attempted),
    )


def fallback_usage(rags):
    executed = [r for r in rags if any(a.status != "skipped" for a in r.generation_attempts)]
    fallback = [r for r in executed if r.generation_fallback_used]
    answered = sum(r.status == "success" for r in fallback)
    return FallbackUsage(
        requests_with_attempts=len(executed),
        requests_reporting_fallback=len(fallback),
        requests_not_reporting_fallback=len(executed)-len(fallback),
        reported_fallback_rate_percent=rate(len(fallback),len(executed)),
        fallback_answered=answered,
        fallback_abstained=sum(r.status == "abstained" for r in fallback),
        fallback_failed=sum(r.status == "failed" for r in fallback),
        fallback_answer_rate_percent=rate(answered,len(fallback)),
        no_attempt_requests_reporting_fallback=sum(r.generation_fallback_used for r in rags)-len(fallback),
    )


def query_rewrite_usage(rags):
    observed = [r.query_rewriting for r in rags if r.query_rewriting is not None]
    enabled = [r for r in observed if r.status != "disabled"]
    attempted = [r for r in enabled if r.attempted]
    rewritten = sum(r.status == "rewritten" for r in enabled)
    kept = sum(r.status == "kept" for r in enabled)
    skipped = sum(r.status == "skipped" for r in enabled)
    fallbacks = [r for r in enabled if r.status == "fallback"]
    return QueryRewriteUsage(
        observed_requests=len(observed), unknown_requests=len(rags)-len(observed),
        disabled_requests=len(observed)-len(enabled), enabled_requests=len(enabled),
        skipped_requests=skipped, attempted_requests=len(attempted),
        rewritten_requests=rewritten, kept_requests=kept,
        fallback_requests=len(fallbacks),
        fallback_without_attempt=sum(not r.attempted for r in fallbacks),
        successful_attempts=rewritten+kept,
        skip_rate_percent=rate(skipped,len(enabled)),
        attempted_success_rate_percent=rate(rewritten+kept,len(attempted)),
        fallback_rate_percent=rate(len(fallbacks),len(enabled)),
        known_input_tokens=sum(r.input_tokens or 0 for r in attempted),
        known_output_tokens=sum(r.output_tokens or 0 for r in attempted),
        known_reported_total_tokens=sum(r.total_tokens or 0 for r in attempted),
        attempts_missing_input=sum(r.input_tokens is None for r in attempted),
        attempts_missing_output=sum(r.output_tokens is None for r in attempted),
        attempts_missing_total=sum(r.total_tokens is None for r in attempted),
        stage_latency=latency_stats(r.latency_ms for r in enabled),
        attempted_stage_latency=latency_stats(r.latency_ms for r in attempted),
    )


def build_usage(window, rows, bucket_minutes=None):
    bucket_minutes = choose_buckets(window,bucket_minutes)
    width = bucket_minutes*60*1_000_000_000
    start,end = ns(window.start),ns(window.end)
    groups = [[] for _ in range((end-start+width-1)//width)]
    rags, attempts = [], []
    providers, models = defaultdict(list), defaultdict(list)
    for timestamp, event in rows:
        if not start <= timestamp < end:
            raise MonitoringUnavailable("Invalid analytics timestamp")
        if event.rag is None:
            continue
        rag = event.rag
        rags.append(rag)
        groups[(timestamp-start)//width].append(rag)
        for attempt in rag.generation_attempts:
            attempts.append(attempt)
            providers[attempt.provider].append(attempt)
            models[(attempt.provider,attempt.model)].append(attempt)

    buckets = []
    interval = timedelta(minutes=bucket_minutes)
    for i, group in enumerate(groups):
        g = route_usage([a for r in group for a in r.generation_attempts])
        rr = reranker_usage(group)
        anchor = window.start + interval*i
        buckets.append(UsageBucket(
            start=anchor,end=min(anchor+interval,window.end),
            returned_requests=len(group),
            query_rewriting=query_rewrite_usage(group),
            generation_attempted_routes=g.attempted_routes,
            generation_known_input_tokens=g.known_input_tokens,
            generation_known_output_tokens=g.known_output_tokens,
            generation_known_reported_total_tokens=g.known_reported_total_tokens,
            generation_attempts_missing_input=g.attempts_missing_input,
            generation_attempts_missing_output=g.attempts_missing_output,
            generation_attempts_missing_total=g.attempts_missing_total,
            reranker_known_input_tokens=rr.known_input_tokens,
            reranker_known_output_tokens=rr.known_output_tokens,
            reranker_attempts_missing_input=rr.attempts_missing_input,
            reranker_attempts_missing_output=rr.attempts_missing_output,
        ))
    fallback = fallback_usage(rags)
    return TokenUsageAnalytics(
        coverage=coverage(window,rows),
        returned_requests=len(rags),
        requests_without_returned_metrics=len(rows)-len(rags),
        requests_with_generation_attempts=fallback.requests_with_attempts,
        requests_without_generation_attempts=len(rags)-fallback.requests_with_attempts,
        answer_cache_hit_requests=sum(r.answer_cache.state=="hit" for r in rags),
        generation=route_usage(attempts),
        query_rewriting=query_rewrite_usage(rags),
        providers=[ProviderUsage(provider=p,usage=route_usage(items))
                   for p,items in sorted(providers.items())],
        models=[ModelUsage(provider=p,model=m,usage=route_usage(items))
                for (p,m),items in sorted(models.items(),key=lambda pair:(pair[0][0],pair[0][1] or ""))],
        reranking=reranker_usage(rags),
        fallback=fallback,
        bucket_minutes=bucket_minutes,buckets=buckets,
    )
