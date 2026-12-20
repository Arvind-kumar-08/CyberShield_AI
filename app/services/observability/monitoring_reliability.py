"""Analytics over existing validated telemetry, no raw payload/log text."""
from collections import Counter
from datetime import timedelta

from app.schemas.monitoring_reliability import (
    CacheAnalytics, CacheBucket, CacheLayerAnalytics, ErrorAnalytics,
    ErrorBucket, FailureCounts, RecentIncident,
)
from app.services.observability.loki_client import MonitoringUnavailable, ns
from app.services.observability.monitoring_analytics import coverage, choose_buckets, rate, latency_stats

STATES = ("disabled", "not_used", "hit", "miss", "mixed", "unknown")
RECENT_LIMIT = 20


def time_groups(window, rows, bucket_minutes):
    bucket_minutes = choose_buckets(window, bucket_minutes)
    width = bucket_minutes * 60 * 1_000_000_000
    start, end = ns(window.start), ns(window.end)
    groups = [[] for _ in range((end-start+width-1)//width)]
    for timestamp, event in rows:
        if not start <= timestamp < end:
            raise MonitoringUnavailable("Invalid analytics timestamp")
        groups[(timestamp-start)//width].append(event)
    interval = timedelta(minutes=bucket_minutes)
    return bucket_minutes, [
        (window.start + i*interval, min(window.start+(i+1)*interval,window.end), group)
        for i,group in enumerate(groups)
    ]


def cache_layer(caches):
    states = Counter(c.state for c in caches)
    observed = [c for c in caches if c.state not in ("disabled","unknown")]
    hits = sum(c.hits or 0 for c in observed)
    misses = sum(c.misses or 0 for c in observed)
    return CacheLayerAnalytics(
        state_counts={s:states[s] for s in STATES},
        hits=hits, misses=misses, hit_rate_percent=rate(hits,hits+misses),
        known_read_errors=sum(c.read_errors or 0 for c in observed),
        known_write_errors=sum(c.write_errors or 0 for c in observed),
        known_invalid_entries=sum(c.invalid_entries or 0 for c in observed),
        observed_requests_missing_read_errors=sum(c.read_errors is None for c in observed),
        observed_requests_missing_write_errors=sum(c.write_errors is None for c in observed),
        observed_requests_missing_invalid_entries=sum(c.invalid_entries is None for c in observed),
        lookup_latency=latency_stats(c.lookup_ms for c in observed),
    )


def layers(rags):
    return {name:cache_layer([getattr(r,name+"_cache") for r in rags])
            for name in ("embedding","retrieval","answer")}


def build_cache(window, rows, bucket_minutes=None):
    bucket_minutes, groups = time_groups(window,rows,bucket_minutes)
    rags = [e.rag for _,e in rows if e.rag is not None]
    buckets=[]
    for start,end,events in groups:
        group_rags=[e.rag for e in events if e.rag is not None]
        c=layers(group_rags)
        buckets.append(CacheBucket(
            start=start,end=end,returned_requests=len(group_rags),
            embedding_hits=c["embedding"].hits,embedding_misses=c["embedding"].misses,
            retrieval_hits=c["retrieval"].hits,retrieval_misses=c["retrieval"].misses,
            answer_hits=c["answer"].hits,answer_misses=c["answer"].misses,
        ))
    return CacheAnalytics(
        coverage=coverage(window,rows),returned_requests=len(rags),
        requests_without_returned_metrics=len(rows)-len(rags),
        **layers(rags),bucket_minutes=bucket_minutes,buckets=buckets,
    )


def is_request_failure(e):
    return ((e.http_status is not None and e.http_status >= 400)
            or e.pipeline_state == "failed_without_result"
            or (e.rag is not None and e.rag.status=="failed"))


def failed_routes(rag):
    return [a for a in rag.generation_attempts if a.status=="failed"] if rag else []


def is_incident(e):
    return is_request_failure(e) or bool(failed_routes(e.rag)) or (
        e.rag is not None and e.rag.reranking_fallback is not None)


def failure_counts(events):
    known = [e.http_status for e in events if e.http_status is not None]
    codes = Counter(c for c in known if c>=400)
    c4=sum(400<=c<500 for c in known)
    c5=sum(c>=500 for c in known)
    rags=[e.rag for e in events if e.rag is not None]
    return FailureCounts(
        observed_requests=len(events),known_http_status_requests=len(known),
        unknown_http_status_requests=len(events)-len(known),
        http_4xx=c4,http_5xx=c5,http_error_rate_percent=rate(c4+c5,len(known)),
        http_error_status_counts=dict(sorted(codes.items())),
        rag_failed=sum(r.status=="failed" for r in rags),
        failed_without_result=sum(e.pipeline_state=="failed_without_result" for e in events),
        pipeline_state_unknown=sum(e.pipeline_state=="unknown" for e in events),
        requests_with_failures=sum(is_request_failure(e) for e in events),
        generation_failed_routes=sum(len(failed_routes(r)) for r in rags),
        generation_skipped_routes=sum(a.status=="skipped" for r in rags for a in r.generation_attempts),
        reranking_fallback_requests=sum(r.reranking_fallback is not None for r in rags),
    )


def categories(values):
    return dict(sorted(Counter(v if v is not None else "unknown" for v in values).items()))


def build_errors(window, rows, bucket_minutes=None):
    bucket_minutes,groups=time_groups(window,rows,bucket_minutes)
    events=[e for _,e in rows]
    rags=[e.rag for e in events if e.rag is not None]
    recent=[]
    for _,e in sorted(rows,key=lambda pair:(-pair[0],str(pair[1].http_request_id))):
        if not is_incident(e):
            continue
        r=e.rag
        recent.append(RecentIncident(
            http_request_id=e.http_request_id,rag_request_id=r.rag_request_id if r else None,
            timestamp=e.timestamp,http_status=e.http_status,pipeline_state=e.pipeline_state,
            rag_status=r.status if r else None,rag_error_category=r.error_category if r else None,
            failed_generation_routes=len(failed_routes(r)),reranking_fallback=r.reranking_fallback if r else None,
        ))
        if len(recent)>=RECENT_LIMIT:
            break
    buckets=[]
    for start,end,group in groups:
        c=failure_counts(group)
        buckets.append(ErrorBucket(start=start,end=end,observed_requests=c.observed_requests,
                                 http_4xx=c.http_4xx,http_5xx=c.http_5xx,
                                 requests_with_failures=c.requests_with_failures,
                                 generation_failed_routes=c.generation_failed_routes,
                                 reranking_fallback_requests=c.reranking_fallback_requests))
    return ErrorAnalytics(
        coverage=coverage(window,rows),counts=failure_counts(events),
        rag_failure_categories=categories(r.error_category for r in rags if r.status=="failed"),
        generation_failure_categories=categories(a.error_category for r in rags for a in failed_routes(r)),
        generation_skipped_categories=categories(a.error_category for r in rags for a in r.generation_attempts if a.status=="skipped"),
        reranking_fallback_categories=categories(r.reranking_fallback for r in rags if r.reranking_fallback is not None),
        recent_incidents=recent,recent_incident_limit=RECENT_LIMIT,
        bucket_minutes=bucket_minutes,buckets=buckets,
    )
