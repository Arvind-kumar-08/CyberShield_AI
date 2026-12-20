"""Bounded analytics over typed event logs; never read the payload stream."""
from collections import Counter
from datetime import timedelta
from math import ceil
from statistics import mean
from threading import BoundedSemaphore

from app.schemas.monitoring_analytics import (
    AnalyticCoverage, DashboardOverview, HTTPCounts, RAGCounts, LatencyStats,
    LatencyAnalytics, LatencyBucket,
)
from app.services.observability.loki_client import InvalidWindow, MonitoringUnavailable, ns

SCAN_LIMIT = 1000
PAGE_SIZE = 100
MAX_PAGES = 20  # Bounds tie-driven scans independent of event count.
MAX_BUCKETS = 168
BUCKET_CHOICES = (5, 15, 60, 360, 1440)
_ANALYTICS_SLOTS = BoundedSemaphore(2)


class AnalyticsRangeTooDense(InvalidWindow):
    """Cannot guarantee a complete, bounded scan of the requested window."""


def scan_events(client, window):
    """Return (Loki timestamp ns, validated event) pairs, or fail explicitly.

    Reuse the local Loki client's fixed query and validation. An event's log
    timestamp, not request start time, determines its time-window membership.
    """
    if not _ANALYTICS_SLOTS.acquire(blocking=False):
        raise MonitoringUnavailable("Analytics queries busy")
    try:
        end = ns(window.end)
        start = ns(window.start)
        output, ids = [], set()
        for _ in range(MAX_PAGES):
            remaining = SCAN_LIMIT - len(output)
            # Probe one extra event to distinguish exact cap from truncation.
            size = min(PAGE_SIZE, remaining)
            page = client._events(window, limit=size + 1, before_ns=end)
            if (len(page) > size + 1
                    or any(not start <= ts < end for ts, _ in page)
                    or any(a[0] < b[0] for a, b in zip(page, page[1:]))):
                raise MonitoringUnavailable("Invalid analytics page")
            if len(page) <= size:
                selected, more = page, False
            else:
                if size == 0:
                    raise AnalyticsRangeTooDense("Too many observed events; narrow the time range")
                edge = page[size-1][0]
                if page[size][0] == edge:
                    # Defer entire boundary group for exclusive-end Loki paging.
                    selected = [row for row in page[:size] if row[0] > edge]
                    next_end = edge + 1
                    if not selected:
                        raise AnalyticsRangeTooDense("Timestamp tie exceeds scan page; narrow range")
                else:
                    selected, next_end = page[:size], edge
                more = True
            for timestamp, event in selected:
                if event.http_request_id in ids:
                    raise MonitoringUnavailable("Duplicate monitoring event")
                ids.add(event.http_request_id)
                output.append((timestamp, event))
            if not more:
                return output
            if next_end >= end:
                raise MonitoringUnavailable("Analytics scan did not advance")
            if next_end <= start:
                # A whole last timestamp group was already returned only if
                # there is no lookahead. Here more was observed: fail safely.
                raise AnalyticsRangeTooDense("Unresolved analytics boundary")
            end = next_end
        raise AnalyticsRangeTooDense("Too many analytics pages; narrow the time range")
    finally:
        _ANALYTICS_SLOTS.release()


def latency_stats(values):
    samples = sorted(v for v in values if v is not None)
    if not samples:
        return LatencyStats(sample_count=0, mean_ms=None, min_ms=None, max_ms=None,
                            p50_ms=None, p95_ms=None, p99_ms=None)

    def rank(p):
        return samples[ceil(p * len(samples))-1]
    return LatencyStats(
        sample_count=len(samples), mean_ms=round(mean(samples), 3),
        min_ms=round(samples[0], 3), max_ms=round(samples[-1], 3),
        p50_ms=round(rank(.50), 3), p95_ms=round(rank(.95), 3), p99_ms=round(rank(.99), 3),
    )


def rate(numerator, denominator):
    return round(100 * numerator / denominator, 4) if denominator else None


def coverage(window, rows):
    return AnalyticCoverage(start=window.start, end=window.end,
                            observed_request_count=len(rows), scan_limit=SCAN_LIMIT)


def build_overview(window, rows):
    events = [e for _, e in rows]
    states = Counter(e.pipeline_state for e in events)
    statuses = Counter(e.http_status for e in events if e.http_status is not None)
    classes = Counter()
    for status, count in statuses.items():
        classes[status // 100] += count
    returned = [e.rag for e in events if e.rag is not None]
    rag_counts = Counter(rag.status for rag in returned)
    known = sum(statuses.values())
    return DashboardOverview(
        coverage=coverage(window, rows),
        http=HTTPCounts(total=len(events), status_known=known, unknown_status=len(events)-known,
                        success_2xx=classes[2], redirect_3xx=classes[3], client_error_4xx=classes[4],
                        server_error_5xx=classes[5], informational_1xx=classes[1],
                        success_rate_percent=rate(classes[2],known), status_counts=dict(sorted(statuses.items()))),
        rag=RAGCounts(returned=len(returned), not_started=states["not_started"],
                      failed_without_result=states["failed_without_result"], unknown=states["unknown"],
                      success=rag_counts["success"], abstained=rag_counts["abstained"], failed=rag_counts["failed"],
                      returned_success_rate_percent=rate(rag_counts["success"],len(returned))),
        distinct_known_users=len({e.user_id for e in events if e.user_id is not None}),
        requests_with_unknown_user=sum(e.user_id is None for e in events),
        requests_per_minute=round(len(events)/((window.end-window.start).total_seconds()/60),4),
        http_latency=latency_stats(e.duration_ms for e in events),
        pipeline_latency=latency_stats(r.pipeline_ms for r in returned),
    )


def choose_buckets(window, bucket_minutes):
    minutes = (window.end-window.start).total_seconds()/60
    if bucket_minutes is None:
        bucket_minutes = next(b for b in BUCKET_CHOICES if ceil(minutes/b) <= 120)
    if bucket_minutes not in BUCKET_CHOICES or ceil(minutes/bucket_minutes) > MAX_BUCKETS:
        raise InvalidWindow("Too many latency buckets")
    return bucket_minutes


def build_latency(window, rows, bucket_minutes=None):
    bucket_minutes = choose_buckets(window, bucket_minutes)
    width = bucket_minutes * 60 * 1_000_000_000
    start, end = ns(window.start), ns(window.end)
    count = (end-start+width-1)//width
    groups = [[] for _ in range(count)]
    for stamp, event in rows:
        if not start <= stamp < end:
            raise MonitoringUnavailable("Invalid analytics timestamp")
        groups[(stamp-start)//width].append(event)
    interval = timedelta(minutes=bucket_minutes)
    buckets = []
    for i, events in enumerate(groups):
        anchor = window.start + interval*i
        buckets.append(LatencyBucket(
            start=anchor, end=min(anchor+interval,window.end), observed_request_count=len(events),
            http=latency_stats(e.duration_ms for e in events),
            pipeline=latency_stats(e.rag.pipeline_ms for e in events if e.rag is not None),
        ))
    rags = [e.rag for _, e in rows if e.rag is not None]
    return LatencyAnalytics(
        coverage=coverage(window, rows), bucket_minutes=bucket_minutes,
        http=latency_stats(e.duration_ms for _,e in rows),
        pipeline=latency_stats(r.pipeline_ms for r in rags),
        retrieval=latency_stats(r.retrieval_ms for r in rags),
        context=latency_stats(r.context_ms for r in rags),
        generation=latency_stats(r.generation_ms for r in rags),
        embedding=latency_stats(r.embedding_ms for r in rags),
        dense_search=latency_stats(r.dense_search_ms for r in rags),
        reranking=latency_stats(r.reranking_ms for r in rags),
        buckets=buckets,
    )
