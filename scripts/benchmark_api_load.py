"""Bounded, local-only concurrency ramp for CyberShield's non-inference API."""
import argparse
import asyncio
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import time
from uuid import uuid4

import httpx


@dataclass
class Sample:
    latency_ms: float
    http_status: int | None
    valid: bool
    error: str | None = None
    server_ms: float | None = None


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--mode", choices=("live", "ready", "oversized"), default="live")
    p.add_argument("--concurrency", type=int, nargs="+", default=[1, 5, 10, 20])
    p.add_argument("--requests", type=int, default=30, help="Measured requests per stage")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--timeout", type=float, default=15)
    a = p.parse_args(argv)
    if not 1 <= a.port <= 65535:
        p.error("Invalid port")
    if not math.isfinite(a.timeout) or not 0 < a.timeout <= 60:
        p.error("Timeout must be in (0, 60] seconds")
    if not 1 <= a.requests <= 100 or not 1 <= len(a.concurrency) <= 5:
        p.error("At most 100 requests per stage and 5 stages")
    if any(not 1 <= n <= min(20, a.requests) for n in a.concurrency):
        p.error("Concurrency must be between 1 and min(20, requests)")
    if a.concurrency != sorted(set(a.concurrency)):
        p.error("Concurrency stages must be unique and increasing")
    if a.mode == "oversized" and a.requests * len(a.concurrency) > 150:
        p.error("Oversized mode allows at most 150 measured requests")
    return a


def distribution(values):
    if not values:
        return None
    ordered = sorted(values)
    def quantile(p):
        return round(ordered[math.ceil(p * len(ordered)) - 1], 3)
    return {"count": len(ordered), "mean": round(sum(ordered)/len(ordered), 3),
            "p50": quantile(0.5), "p95": quantile(0.95),
            "p99": quantile(0.99), "max": round(ordered[-1], 3)}


def validate(mode, response):
    expected = 413 if mode == "oversized" else 200
    if response.status_code != expected:
        return "unexpected_http_status"
    try:
        body = response.json()
        if not isinstance(body, dict):
            return "invalid_response_contract"
        if mode == "live":
            ok = body.get("status") == "alive"
        elif mode == "ready":
            checks = body.get("checks")
            ok = (body.get("status") == "ready" and isinstance(checks, dict)
                  and bool(checks) and all(isinstance(c, dict)
                      and c.get("status") == "healthy" for c in checks.values())
                  and {"database", "redis", "rag_resources", "knowledge_corpus"} <= checks.keys())
        else:
            request_id = response.headers.get("X-Request-ID")
            ok = (body.get("error_code") == "payload_too_large"
                  and bool(request_id) and request_id == body.get("request_id")
                  and response.headers.get("Cache-Control") == "no-store")
        return None if ok else "invalid_response_contract"
    except (ValueError, TypeError):
        return "invalid_json"


async def sample(client, mode, payload=None):
    started = time.perf_counter()
    try:
        if mode == "oversized":
            response = await client.post("/api/v1/rag/ask", content=payload,
                                         headers={"Content-Type": "application/json"})
        else:
            response = await client.get("/health/" + mode)
    except httpx.HTTPError as exc:
        return Sample((time.perf_counter()-started)*1000, None, False, type(exc).__name__)
    latency = (time.perf_counter()-started)*1000
    error = validate(mode, response)
    try:
        server_ms = float(response.headers.get("X-Process-Time-Ms", "nan"))
        if not math.isfinite(server_ms) or server_ms < 0:
            server_ms = None
    except ValueError:
        server_ms = None
    return Sample(latency, response.status_code, error is None, error, server_ms)


def summarize(samples, elapsed):
    valid = [s for s in samples if s.valid]
    return {
        "attempted": len(samples), "valid": len(valid),
        "failed": len(samples)-len(valid),
        "valid_rate_pct": round(100*len(valid)/len(samples), 2) if samples else None,
        "http_status_counts": dict(Counter(str(s.http_status) for s in samples if s.http_status is not None)),
        "error_counts": dict(Counter(s.error for s in samples if s.error)),
        "elapsed_seconds": round(elapsed, 6),
        "attempts_per_second": round(len(samples)/elapsed, 3) if elapsed else None,
        "valid_per_second": round(len(valid)/elapsed, 3) if elapsed else None,
        "latency_ms_all": distribution([s.latency_ms for s in samples]),
        "latency_ms_valid": distribution([s.latency_ms for s in valid]),
        "server_ms_valid": distribution([s.server_ms for s in valid if s.server_ms is not None]),
    }


async def stage(client, mode, requests, concurrency, payload=None):
    # Queue-free worker pool: at most concurrency in-flight requests;
    # measured request latency excludes waiting for a client worker.
    results = []
    remaining = iter(range(requests))
    async def worker():
        for _ in remaining:
            results.append(await sample(client, mode, payload))
    started = time.perf_counter()
    await asyncio.gather(*(worker() for _ in range(concurrency)))
    elapsed = time.perf_counter()-started
    return {"concurrency": concurrency, "summary": summarize(results, elapsed),
            "samples": [asdict(s) for s in results]}


async def run(args, payload=None):
    stages = []
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{args.port}", timeout=args.timeout,
        trust_env=False, follow_redirects=False,
        limits=httpx.Limits(max_connections=max(args.concurrency),
                            max_keepalive_connections=max(args.concurrency)),
    ) as client:
        for n in args.concurrency:
            warmup = await sample(client, args.mode, payload)
            if not warmup.valid:
                return stages, {"reason": "preflight_failed", "sample": asdict(warmup)}
            result = await stage(client, args.mode, args.requests, n, payload)
            stages.append(result)
            summary = result["summary"]
            print(f"Concurrency {n:>2} | {summary['valid']}/{args.requests} valid | "
                  f"{summary['valid_per_second']} valid/s | "
                  f"p95={summary['latency_ms_all']['p95']} ms", flush=True)
            if summary["failed"]:
                return stages, {"reason": "stage_failed", "concurrency": n}
    return stages, None


def main():
    args = parse_args()
    payload = None
    if args.mode == "oversized":
        from app.core.request_limit_config import get_request_limit_settings
        limit = get_request_limit_settings().max_body_bytes
        if not 1 <= limit <= 262144:
            print("Configured body limit exceeds safe local test budget.")
            return 2
        payload = json.dumps({"query": "x" * (limit + 1)}).encode()
    print("Local test only; no authentication, model calls or retries.")
    stages, stopped = asyncio.run(run(args, payload))
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:8]
    report = {"run_id": run_id, "configuration": vars(args),
              "status": "complete" if stopped is None else "incomplete",
              "stop": stopped, "stages": stages}
    destination = Path("data/evaluation/api_load") / (run_id + ".json")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print("Report:", destination)
    return 0 if stopped is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
