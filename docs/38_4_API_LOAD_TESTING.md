# Phase 38.4 — API load testing

## Purpose
Measure a local API concurrency ramp before interpreting cloud performance.
No new runtime dependency or service is introduced; HTTPX is already used by
the backend. The benchmark is a closed-loop worker pool, not a constant-rate
traffic generator. A fixed number of workers each issues its next request
only after its previous request completes.

## Workloads
- **live**: HTTP 200, status alive; measures HTTP/middleware path without DB or LLM work.
- **ready**: HTTP 200, status ready and healthy database, Redis, RAG resources
  and knowledge corpus; measures dependency checks, not inference.
- **oversized**: sends valid JSON larger than the configured ordinary request
  body limit, expects HTTP 413, payload_too_large, no-store and matching
  request ID. Sends no access token. Its expected 413 is a successful test.
- Existing Redis verification separately validates atomic quota decisions,
  independence and TTL expiry; it is not a measurement of HTTP throughput.
- Optional existing Phase 35.9 RAG API benchmark: explicit inference opt-in,
  fresh authenticated token and bounded concurrency. It is not part of the
  default load run. Provider calls may consume quota and cached responses
  may be faster than uncached responses. Do not infer model throughput from
  health endpoint performance.

## Metrics
- Concurrency: maximum simultaneous in-flight requests, not unique users.
- Valid requests: expected status and contract both pass.
- Throughput: valid requests divided by measured stage wall-clock seconds.
- Latency: client-observed time for each dispatched HTTP call, excluding
  worker queue wait; includes networking and server processing.
- p50, p95, p99: nearest-rank empirical percentiles. With 30 samples p99
  is the maximum; do not overinterpret this small sample.
- Server latency: X-Process-Time-Ms, if available; it is distinct from
  client latency. Missing headers are not treated as zero.
- Status counts and transport errors expose failures. A stage with any
  failure stops the ramp; a separate warm-up/preflight is excluded from
  measured statistics.

## Local commands (PowerShell, with server running separately)
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_api_load_benchmark.py" -v
.\.venv\Scripts\python.exe -m scripts.benchmark_api_load --mode live
.\.venv\Scripts\python.exe -m scripts.benchmark_api_load --mode ready --concurrency 1 5 10 --requests 30
.\.venv\Scripts\python.exe -m scripts.benchmark_api_load --mode oversized --concurrency 1 5 10 --requests 20
.\.venv\Scripts\python.exe -m scripts.verify_rate_limiter
```

Optional, if the previously installed benchmark exists:
```powershell
.\.venv\Scripts\python.exe -m scripts.benchmark_rag_api --mode rag --allow-inference --requests 2 --concurrency 2
```
Supply a fresh access token through its hidden prompt, not the command line.
Use a test account and avoid running during other traffic.

## Reports and limitations
Reports are written to data/evaluation/api_load/<run_id>.json.
No raw request payloads, response bodies, tokens, or provider errors are
written by the new benchmark. Server-side logging still follows the server
configuration. Only loopback, no proxies, no redirects, no retry, at most
20 concurrent and 500 measured requests per invocation (150 for oversized).
No application changes, additional tables or cloud configuration.
The unit tests use mock HTTP responses. Real local performance requires
the running Windows server. This is a smoke-level capacity check, not a
production capacity claim, sustained soak test or distributed load test.
Record host, worker count, configuration and whether a model cache was warm
when reporting any performance numbers. Do not claim a particular concurrent
user capacity based on these health checks.
