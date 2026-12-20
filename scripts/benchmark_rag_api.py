"""Bounded HTTP benchmark for CyberShield's local authenticated API (Phase 35.9).

No API keys, retries, private questions, or answer text in the reports.
RAG calls require explicit opt-in and are strictly limited per invocation.
Run from the project root with its virtual environment.
"""
import argparse
import asyncio
import csv
import getpass
import os
import re
import warnings
import json
import math
import statistics
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from pydantic import ValidationError
from app.schemas.rag import AskResponse


QUESTIONS = (
    ("privacy", "How can students protect their privacy on social media?"),
    ("bullying", "What should a student do if someone repeatedly sends bullying messages online?"),
    ("public_computer", "What precautions should a student take when logging into a social media account on a public computer and before leaving it?"),
    ("zero_trust", "How does Zero Trust Architecture reduce the impact of compromised credentials?"),
)
PATHS = {
    "live": "/health/live",
    "ready": "/health/ready",
    "unauthorized": "/api/v1/rag/ask",
    "auth": "/api/v1/auth/me",
    "invalid": "/api/v1/rag/ask",
    "rag": "/api/v1/rag/ask",
}
AUTH_MODES = frozenset({"auth", "invalid", "rag"})
CHECK_NAMES = ("database", "redis", "rag_resources", "knowledge_corpus")


@dataclass
class Sample:
    index: int
    wave: int
    question_id: str | None
    wall_ms: float
    http_status: int | None = None
    http_request_id: str | None = None
    rag_request_id: str | None = None
    server_header_ms: float | None = None
    response_bytes: int | None = None
    answer_status: str | None = None
    valid: bool = False
    error: str | None = None


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=PATHS, default="live")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--requests", type=int)
    parser.add_argument("--concurrency", type=int)
    parser.add_argument("--warmup", type=int)
    parser.add_argument("--delay", type=float, help="Seconds between waves")
    parser.add_argument("--timeout", type=float)
    parser.add_argument("--allow-inference", action="store_true")
    args = parser.parse_args(argv)
    rag = args.mode == "rag"
    authenticated = args.mode in AUTH_MODES
    default_concurrency = args.concurrency is None
    defaults = dict(requests=4 if rag else 30,
                    concurrency=1 if rag else (2 if authenticated else 5),
                    warmup=0 if rag else 2,
                    delay=45.0 if rag else 0.0,
                    timeout=180.0 if rag else 15.0)
    for name, default in defaults.items():
        if getattr(args, name) is None:
            setattr(args, name, default)
    if default_concurrency and args.requests >= 1:
        args.concurrency = min(args.requests, args.concurrency)
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    if not 1 <= args.requests <= (12 if rag else 200):
        parser.error("Invalid request count (RAG max 12; other modes max 200)")
    if not 1 <= args.concurrency <= min(args.requests, 2 if authenticated else 20):
        parser.error("Invalid concurrency (authenticated modes max 2; public modes max 20)")
    if not 0 <= args.warmup <= (0 if rag else 10):
        parser.error("RAG warmup is disabled; other modes allow 0 to 10")
    if not math.isfinite(args.delay) or not 0 <= args.delay <= 300:
        parser.error("Delay must be between 0 and 300 seconds")
    if not math.isfinite(args.timeout) or not 0 < args.timeout <= 240:
        parser.error("Timeout must be positive and at most 240 seconds")
    if rag and not args.allow_inference:
        parser.error("RAG may consume provider quota. Add --allow-inference explicitly.")
    if rag and args.requests > args.concurrency and args.delay < 30:
        parser.error("RAG requires at least 30 seconds between waves")
    return args


def percentile(values, p):
    """Nearest-rank empirical percentile; no interpolation."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p * len(ordered)) - 1)]


def distribution(values):
    if not values:
        return {key: None for key in ("min", "mean", "p50", "p95", "p99", "max")}
    return {key: round(value, 3) for key, value in {
        "min": min(values), "mean": statistics.mean(values),
        "p50": percentile(values, .50), "p95": percentile(values, .95),
        "p99": percentile(values, .99), "max": max(values),
    }.items()}


def check_headers(response, sample):
    try:
        sample.http_request_id = str(UUID(response.headers["X-Request-ID"]))
        value = float(response.headers["X-Process-Time-Ms"])
        if not math.isfinite(value) or value < 0:
            raise ValueError
        sample.server_header_ms = value
    except (KeyError, ValueError, TypeError):
        return False
    return True


def check_body(mode, response, sample):
    expected = {"invalid": 422, "unauthorized": 401}.get(mode, 200)
    if response.status_code != expected:
        sample.error = "unexpected_http_status"
        return
    try:
        body = response.json()
        if not isinstance(body, dict):
            raise ValueError
        if mode == "live":
            valid = body.get("status") == "alive"
        elif mode == "ready":
            checks = body.get("checks", {})
            valid = body.get("status") == "ready" and all(
                checks.get(name, {}).get("status") == "healthy"
                for name in CHECK_NAMES
            )
        elif mode == "unauthorized":
            valid = (
                body.get("error_code") == "unauthorized"
                and body.get("request_id") == sample.http_request_id
                and response.headers.get("WWW-Authenticate", "").lower() == "bearer"
            )
        elif mode == "auth":
            UUID(body["id"])
            valid = (
                set(body) == {"id", "email", "full_name", "role", "is_active"}
                and body.get("role") in {"user", "admin"}
                and body.get("is_active") is True
                and isinstance(body.get("email"), str) and bool(body["email"])
                and isinstance(body.get("full_name"), str) and bool(body["full_name"])
            )
        elif mode == "invalid":
            valid = (
                body.get("error_code") == "validation_error"
                and body.get("request_id") == sample.http_request_id
            )
        else:
            parsed = AskResponse.model_validate(body)
            sample.rag_request_id = parsed.request_id
            sample.answer_status = parsed.status
            # These fixed questions were answerable in the corpus evaluations.
            # An abstention is a valid HTTP result but not a successful answer
            # for this workload. Count it separately and stop further waves.
            valid = parsed.status == "success"
            if not valid:
                sample.error = "unexpected_abstention"
        if mode in ("invalid", "rag", "ready", "unauthorized", "auth"):
            valid = valid and "no-store" in response.headers.get("Cache-Control", "").lower()
        sample.valid = bool(valid)
        if not valid and sample.error is None:
            sample.error = "unexpected_response_contract"
    except (KeyError, ValueError, TypeError, AttributeError, ValidationError):
        sample.error = "invalid_response_body"


async def one_request(client, mode, index, wave, *, access_token=None):
    question_id = None
    payload = None
    if mode == "invalid":
        payload = {"query": ""}
    elif mode == "unauthorized":
        payload = {"query": "What is phishing?"}
    elif mode == "rag":
        question_id, question = QUESTIONS[(index - 1) % len(QUESTIONS)]
        payload = {"query": question}
    started = time.perf_counter()
    sample = Sample(index, wave, question_id, 0.0)
    try:
        # Credentials are only sent on protected modes, never health checks
        # or the deliberate unauthenticated probe. No token in Sample/args.
        headers = {"Authorization": "Bearer " + access_token} if mode in AUTH_MODES and access_token else {}
        if payload is None:
            response = await client.get(PATHS[mode], headers=headers)
        else:
            response = await client.post(PATHS[mode], json=payload, headers=headers)
        sample.wall_ms = (time.perf_counter() - started) * 1000
        sample.http_status = response.status_code
        sample.response_bytes = len(response.content)
        if not check_headers(response, sample):
            sample.error = "missing_or_invalid_request_headers"
        else:
            check_body(mode, response, sample)
    except httpx.HTTPError as exc:
        sample.wall_ms = (time.perf_counter() - started) * 1000
        # Do not persist response text, provider details or full exceptions.
        sample.error = type(exc).__name__
    return sample


def summarize(samples, requested, elapsed, active):
    valid = [s for s in samples if s.valid]
    completed_http = [s for s in samples if s.http_status is not None]
    ids = [s.http_request_id for s in samples if s.http_request_id]
    return {
        "requested": requested, "attempted": len(samples),
        "not_attempted": requested - len(samples),
        "valid": len(valid), "failed": len(samples) - len(valid),
        "valid_rate_pct": round(100 * len(valid) / len(samples), 2) if samples else None,
        "status_counts": dict(Counter(str(s.http_status) for s in completed_http)),
        "error_counts": dict(Counter(s.error for s in samples if s.error)),
        "answer_status_counts": dict(Counter(s.answer_status for s in samples if s.answer_status)),
        "unique_http_ids": len(ids) == len(set(ids)),
        "elapsed_seconds_including_pacing": round(elapsed, 3),
        "active_wave_seconds": round(active, 3),
        "attempts_per_second_including_pacing": round(len(samples) / elapsed, 3) if elapsed else None,
        "valid_per_second_during_waves": round(len(valid) / active, 3) if active else None,
        "wall_ms_all_attempts": distribution([s.wall_ms for s in samples]),
        "wall_ms_valid": distribution([s.wall_ms for s in valid]),
        "server_header_ms_valid": distribution([s.server_header_ms for s in valid if s.server_header_ms is not None]),
    }


async def benchmark(args, client, *, access_token=None):
    samples, warmups = [], []
    stop_reason = None
    preflight = None
    auth_preflight = None
    # Never start billable requests when readiness or credentials fail.
    if args.mode == "rag":
        preflight = await one_request(client, "ready", 0, 0)
        if not preflight.valid:
            stop_reason = "readiness_preflight_failed"
    if args.mode in {"rag", "invalid"} and stop_reason is None:
        auth_preflight = await one_request(client, "auth", 0, 0, access_token=access_token)
        if not auth_preflight.valid:
            stop_reason = "authentication_preflight_failed"
    if stop_reason is None:
        for i in range(args.warmup):
            sample = await one_request(client, args.mode, i + 1, 0, access_token=access_token)
            warmups.append(sample)
            if not sample.valid:
                stop_reason = "warmup_failed"
                break

    active = 0.0
    started = time.perf_counter()
    if stop_reason is None:
        for start in range(1, args.requests + 1, args.concurrency):
            wave = (start - 1) // args.concurrency + 1
            stop = min(start + args.concurrency, args.requests + 1)
            wave_started = time.perf_counter()
            batch = await asyncio.gather(*(
                one_request(client, args.mode, i, wave, access_token=access_token)
                for i in range(start, stop)
            ))
            active += time.perf_counter() - wave_started
            samples.extend(batch)
            for s in batch:
                print(f"{s.index:>3} | HTTP {str(s.http_status):>4} | "
                      f"{s.wall_ms:>9.2f} ms | {'OK' if s.valid else s.error}")
            if args.mode in AUTH_MODES and any(s.http_status == 401 for s in batch):
                stop_reason = "authentication_failed_no_further_requests"
                break
            if args.mode == "rag" and any(not s.valid for s in batch):
                stop_reason = "rag_wave_failed_no_further_inference"
                break
            if stop <= args.requests and args.delay:
                await asyncio.sleep(args.delay)
    elapsed = time.perf_counter() - started
    return {
        "configuration": vars(args),
        "preflight": asdict(preflight) if preflight is not None else None,
        "auth_preflight": asdict(auth_preflight) if auth_preflight is not None else None,
        "warmups": [asdict(s) for s in warmups],
        "stop_reason": stop_reason,
        "samples": [asdict(s) for s in samples],
        "summary": summarize(samples, args.requests, elapsed, active),
    }


async def run(args, *, access_token=None):
    # Localhost only, no environment proxies and no redirects to other hosts.
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{args.port}",
        timeout=httpx.Timeout(args.timeout),
        limits=httpx.Limits(max_connections=args.concurrency,
                            max_keepalive_connections=args.concurrency),
        trust_env=False, follow_redirects=False,
    ) as client:
        return await benchmark(args, client, access_token=access_token)


def read_access_token(mode):
    if mode not in AUTH_MODES:
        return None
    token = os.environ.get("CYBERSHIELD_BENCHMARK_ACCESS_TOKEN")
    if token is None:
        # Abort if getpass would fall back to echoing the secret.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass("Paste a fresh access token (hidden): ")
    if len(token) > 2048 or re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", token) is None:
        raise ValueError("Expected a compact JWT access token without Bearer prefix.")
    return token


def main():
    args = parse_args()
    try:
        token = read_access_token(args.mode)
    except (ValueError, getpass.GetPassWarning, EOFError, KeyboardInterrupt):
        print("Authentication input unavailable or invalid. No requests sent.")
        return 2
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:8]
    print(f"Mode: {args.mode} | Requests: {args.requests} | "
          f"Concurrency: {args.concurrency} | Warmup: {args.warmup} | Delay: {args.delay}s")
    if args.mode == "invalid":
        print("HTTP 422 is the expected successful outcome for this mode.")
    if args.mode == "rag":
        print("Live inference enabled. No automatic retries. Aborts further waves after failure.")
    if args.mode == "unauthorized":
        print("HTTP 401 is expected; no access token will be sent.")
    report = asyncio.run(run(args, access_token=token))
    report["run_id"] = run_id
    folder = Path("data/evaluation/api/benchmark_runs") / run_id
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    with (folder / "samples.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(Sample.__dataclass_fields__))
        writer.writeheader()
        writer.writerows(report["samples"])
    print("\nSUMMARY")
    print(json.dumps(report["summary"], indent=2))
    print("Stop reason:", report["stop_reason"])
    print("Saved:", folder)
    summary = report["summary"]
    return 0 if (summary["valid"] == args.requests and summary["unique_http_ids"]
                 and report["stop_reason"] is None) else 1


if __name__ == "__main__":
    raise SystemExit(main())
