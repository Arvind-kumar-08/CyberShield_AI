# Phase 34 — FastAPI Foundation, RAG API and Performance Validation

**Project:** CyberShield AI  
**Documentation date:** 20 December 2026 (IST)  
**Scope:** Local evaluation-snapshot API, from service composition to HTTP contract, health checks, automated testing and bounded performance benchmarks.

## 1. Objective and completion status

The previous phases built a working RAG pipeline, evaluated retrieval and answer quality and implemented three Redis cache layers. The next objective was to turn the command-line RAG implementation into a reusable backend service that can be consumed by a future Flutter application and an admin web portal.

We did not rewrite the embedding, retrieval, reranking or generation algorithms. We added an HTTP boundary, reusable service composition, resource management, validation, safe error handling, operational checks and tests.

| Subphase | Deliverable |
|---|---|
| 34.1 | FastAPI bootstrap and central router |
| 34.2 | Reusable RAG service composition shared with CLI |
| 34.3 | Application resource ownership and dependency injection |
| 34.4 | Public request/response/citation schemas and response mapper |
| 34.5 | Versioned RAG question endpoint |
| 34.6 | ASGI request middleware and centralized exception handling |
| 34.7 | Extended liveness/readiness endpoint |
| 34.8 | Integration tests and injected failures |
| 34.9 | Bounded real HTTP benchmark and JSON/CSV reporting |
| 34.10 | This documentation |

**Status:** All implementation steps delivered. Nine new integration tests ran locally as reported by the developer, and all five live benchmark runs completed with their expected outcomes. Separate earlier isolated regression tests passed with external dependencies mocked. The full current Windows test-suite result has not been supplied. Knowledge-base publication remains deferred; the API is not a public production service.

## 2. Architecture and technology choices

- Python 3.12, FastAPI and Uvicorn (ASGI).
- Pydantic for typed public API contracts.
- PostgreSQL/pgvector for the authoritative document corpus.
- Redis for optional caching and dependency health (not mandatory to answer uncached questions).
- Gemini query embedding, 768 dimensions, input format qa-v1.
- Dense retrieval of 10 candidates and 5 final passages, Groq GPT-OSS 20B reranker by default.
- Generation routes as configured during local development: Groq GPT-OSS 120B primary, GPT-OSS 20B first fallback, Gemini Flash-Lite second fallback. Provider availability and active configuration are not established by health checks.
- The two staged, evaluated versions contain 171 chunks (139 digital-threat report, 32 CyberSafety).
- HTTP request validation, service configuration, dependency injection, database verification and source mapping are server-owned. Clients do not select model, reranker, cache parameters or candidate count.

```mermaid
flowchart TD
    UI[Flutter / future web client] --> HTTP[FastAPI HTTP boundary]
    HTTP --> MW[Request context middleware]
    MW --> V[Pydantic request validation]
    V --> DI[Request dependency]
    DI --> L[Application resource lease]
    L --> RS[Request-scoped RAG service]
    RS --> EMB[Gemini query embedding]
    EMB --> DB[PostgreSQL / pgvector scoped dense search]
    DB --> RR[Optional Groq reranker]
    RR --> CTX[Context and source mapping]
    CTX --> GEN[LLM orchestration and fallbacks]
    GEN --> CV[Citation validation]
    CV --> MAP[Public response mapper]
    MAP --> RESP[HTTP JSON response]
    MW -. errors .-> ERR[Sanitized HTTP errors]
    RS -. cleanup .-> DRAIN[Drain request adapters]
    DRAIN --> RELEASE[Release resource lease]
```

## 3. File map

These are relevant Phase 34 files, not the complete repository.

```text
app/
  main.py
  core/
    lifespan.py
    config.py                  # existing settings
  api/
    router.py
    dependencies.py
    rag_mapper.py
    http_errors.py
    http_middleware.py
    routes/
      health.py
      rag_routes.py
  schemas/
    health.py
    rag.py
    error.py
  services/
    rag/
      rag_resources.py
      rag_service.py
      rag_pipeline.py          # existing orchestration
      rag_schemas.py           # internal contracts
    retrieval/
      snapshot_corpus.py
      retriever.py             # existing DB search
      retrieval_adapters.py    # existing async boundaries
scripts/
  run_rag.py
  search_chunks.py
  benchmark_rag_api.py
tests/
  test_rag_service.py
  test_rag_resources.py
  test_api_foundation.py
  test_rag_api_schemas.py
  test_rag_endpoint.py
  test_http_middleware.py
  test_rag_api_integration.py
data/evaluation/
  ingestion/ingestion_report.json
  api/benchmark_runs/<run_id>/
```

Public schemas are separated from internal pipeline/service schemas. Existing extraction, chunking and OCR schemas are not automatically obsolete: future document uploads depend on ingestion code and should be audited before moving or removing files.

## 4. FastAPI foundation

An API is the contract through which clients request actions from a service. HTTP provides methods, paths, status codes, headers and request/response bodies. JSON is a serialization format; it is not the transport protocol itself.

FastAPI uses typed Python functions and Pydantic models to parse requests, validate contracts, generate OpenAPI descriptions and serialize responses. Uvicorn is the ASGI server that accepts connections and invokes the application. ASGI supports asynchronous message-based communication, including HTTP, WebSocket and lifespan events. The application defines business behaviour; the server manages sockets and protocol execution.

### Router design

- app/main.py creates the application, registers HTTP middleware and exception handlers, and includes a central router.
- app/api/router.py includes the health router without a version prefix, and the RAG router under /api/v1.
- app/api/routes/rag_routes.py owns only transport orchestration and public response mapping.
- Existing CLI remains a separate interface to the same service.

Versioning lets future incompatible contracts coexist instead of breaking deployed mobile or web clients. Operational paths remain /health/live and /health/ready for infrastructure monitoring.

### Current endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | / | Application metadata/status |
| GET | /health/live | Process liveness |
| GET | /health/ready | Dependency and resource readiness |
| POST | /api/v1/rag/ask | Grounded question/answer |
| GET | /docs | Interactive Swagger UI |
| GET | /openapi.json | Machine-readable API contract |

The development API is intentionally unauthenticated and should stay bound to loopback. OpenAPI describes the actual public contract; it is not an authentication or security mechanism.

## 5. Reusable RAG service and separation of concerns

Previously scripts/run_rag.py assembled every pipeline component inside the CLI. Directly importing that script from a route would mix presentation, command arguments, resource ownership and business logic.

The refactor introduced:
- RAGServiceOptions: immutable server-owned options, including retrieval timeout, reranking and optional cache switches.
- CorpusState: snapshot scope and an optional publication revision for existing deferred paths.
- RAGService: composed pipeline and request-local diagnostics/caches; run delegates to the existing pipeline, and run_with_trace supports evaluation.
- open_rag_service(): async context manager that constructs the request pipeline and owns adapter cleanup.

Both CLI and HTTP use this factory. CLI may own clients and close pools at the end of its execution; HTTP borrows application-owned clients and must not dispose shared clients or pools on every request.

This follows separation of concerns and dependency inversion: the RAG pipeline receives collaborators through interfaces instead of hard-coding every infrastructure dependency inside the pipeline. It is also easier to test because fake collaborators can substitute for external I/O.

### Default HTTP settings

The HTTP path uses the evaluation snapshot, reranking enabled, retrieval timeout 20 seconds and server-owned configuration. All three Redis query/answer-related caches are disabled by default for arbitrary user questions; previously evaluated CLI caching is still opt-in for trusted public knowledge workloads. HTTP Cache-Control: no-store is a separate transport-level policy and does not manage internal Redis keys.

## 6. Dependency injection, startup and resource lifetime

### Three lifetimes

| Lifetime | Objects | Why |
|---|---|---|
| Application/process | Gemini embedder, Groq reranker, provider clients, DB/Redis pools, fixed scope | Reuse expensive clients and configuration |
| Request | Retrieval/generation orchestration, adapters, context, diagnostics, cache wrappers when enabled | Prevent mutable request state leaking between users |
| DB transaction | SQLModel Session in the worker thread using it | Isolate DB operations and release connections |

A DB session is not the same thing as a database engine. The engine owns the connection pool; a session represents a unit of work and should not be shared across worker threads.

### Lifespan flow

On startup:
1. Verify database connectivity and the pgvector extension.
2. Ping Redis; a Redis failure permits degraded startup.
3. Refuse production/prod environment for this staged evaluation path.
4. Load the fixed ingestion scope and verify its DB compatibility.
5. Initialize provider clients using open_rag_resources and expose options, scope and owner through app.state.
6. Start serving HTTP requests.

On shutdown:
1. Clear the application RAG state to stop new acquisitions.
2. Mark the resource owner as closing; wait for any active lease.
3. Close the provider clients and owned model clients.
4. Close Redis and dispose the DB pool even when earlier cleanup fails.

The async context manager and AsyncExitStack make cleanup explicit and reverse the registration order. This matters when a later component initialization fails after earlier components allocated resources.

### Dependency injection in the route

get_rag_service in app/api/dependencies.py depends on the same validated AskRequest payload as the route. This ensures invalid user questions do not acquire the execution slot or instantiate request adapters. It reads the application state, then yields a request-scoped service from open_rag_service. Cleanup runs on completion or error.

SessionDep and RedisDep remain typed dependencies for other future endpoints. The RAG path creates DB sessions inside the synchronous retrieval operation rather than injecting a session and sharing it across a worker thread.

## 7. Concurrency, async and resource leasing

Concurrency means multiple tasks may be in progress at the same time. Parallelism is simultaneous execution; async I/O allows waiting tasks to yield the event loop, but it does not automatically make synchronous network calls non-blocking.

CyberShield uses:
- async route and dependency functions.
- run_in_threadpool for synchronous health and snapshot operations.
- Existing async retrieval adapters to move blocking provider/database work off the event loop.
- RAGResources with a single asyncio.Lock controlling a shared pipeline slot per process.
- A 30-second lease acquisition timeout; contention/closing maps to HTTP 503 and Retry-After: 5 where raised by the owner.
- A read-only is_accepting property that reports lifecycle state, not whether the lock is free.

The lock is conservative because shared client state, including mutable rate tracking, was not established to be safe under concurrent inference. Requests are isolated but inferencing remains serialized inside each process. Multiple Uvicorn worker processes would each have an independent lock, clients and DB pool; they would not share a global provider quota or global semaphore. Do not increase workers blindly.

### Cancellation and cleanup

asyncio.wait_for or asyncio.timeout may cancel an awaiting coroutine, but cancellation does not necessarily stop an already-running synchronous worker. Existing adapters drain outstanding synchronous work before closing resources. finish_cleanup shields asynchronous cleanup against repeated caller cancellation and awaits completion before the lease is released. The original cancellation is then propagated.

The lease acquisition timeout does not mean total request latency is bounded to 30 seconds: inference and adapter cleanup have their own deadlines, and a blocking worker can outlive a coroutine timeout. HTTPX timeout is an I/O timeout configuration, not a guarantee of an end-to-end deadline.

## 8. Fixed knowledge corpus verification

The ingestion report records document version UUIDs, document hashes and verified chunk counts. load_scope parses a completed report and checks duplicates and totals. Scope is loaded at startup, not recalculated from mutable report files during every request.

verify_scope checks database rows for the exact requested versions:
- eligible staged versions (ready, is_current=false),
- active documents and knowledge sources,
- matching content hash,
- expected number of chunks,
- embedding model and input-format compatibility.

The startup/readiness snapshot operation uses a read-only repeatable-read transaction and a 4000 ms statement timeout for its verification query. Retrieval also rechecks scope in the dense-search transaction. This protects against accidentally querying a different corpus after evaluation.

A statement timeout is not an overall DB connection timeout; acquiring a pooled connection or reaching the DB may take additional time. The verification checks recorded metadata and compatibility, not a fresh cryptographic hash of every stored embedding or semantic quality of every chunk.

Phase 32 publication was deferred. This version must not be advertised as an activated, versioned production knowledge base. Admin upload and activation will need explicit safe ingestion and lifecycle policies later.

## 9. Public HTTP contract and citation mapping

### Request

```json
{"query":"How can students protect their privacy on social media?"}
```

AskRequest uses a strict string, trims whitespace, requires 1–500 characters, rejects null bytes and disallows extra fields. The client cannot override pipeline controls. Missing query, whitespace-only query, incorrect type or unknown fields cause 422.

### Success example (abbreviated illustrative contract)

```json
{
  "request_id": "rag-request-id",
  "status": "success",
  "answer": "Restrict who can view your posts [S1].",
  "sources": [
    {
      "citation_id": "S1",
      "document_title": "A Cyber Safety Guide",
      "section_title": "Privacy",
      "page_numbers": [35, 36],
      "source_url": "https://example.org/guide.pdf"
    }
  ]
}
```

AskResponse accepts success or abstained, non-blank answer and appropriate source list. PublicCitation allows only source ID, document/section, positive page numbers and HTTP(S) source URL. Malformed or credential-bearing URLs are not exposed by the mapper. A successful answer must have unique citation IDs matching the internal validated cited IDs.

Response mapping explicitly selects public fields instead of returning the entire internal RAGResponse. This prevents accidental exposure of retrieved context, embedding arrays, internal database keys, provider configuration or diagnostic metadata. This is an allowlist boundary, not complete semantic fact-checking: citation identity correctness does not prove every claim is grounded or current.

### Abstention

HTTP 200 with status abstained, a safe fixed message and an empty source list. Abstention means the request was processed but there was insufficient evidence. It is not a 404, provider failure or HTTP validation error.

A failed internal generation result maps to 503. An invalid internal citation relationship maps to 500, rather than silently fabricating citations.

## 10. Middleware and centralized HTTP errors

Middleware wraps calls to the HTTP application. It can inspect request metadata, attach correlation IDs, modify response headers and measure time before/after dispatch.

Our pure ASGI middleware:
- creates a fresh server-generated UUID for every HTTP request;
- deliberately does not trust client-provided correlation IDs;
- stores it in request.state.http_request_id;
- injects X-Request-ID and X-Process-Time-Ms headers when sending response headers;
- logs method, route template, status and elapsed duration, avoiding raw query text and raw unmatched paths;
- catches unexpected exceptions before headers are sent and emits a safe 500;
- rethrows exceptions after a response has begun because a second response cannot be issued.

The time header is elapsed application time until response headers, not a pure inference duration or full response transmission time. The middleware log includes time until the ASGI call returns, including request cleanup where applicable. Client wall time includes networking, HTTP client scheduling and response receipt.

### Two identifiers

| ID | Meaning |
|---|---|
| X-Request-ID | Entire HTTP request correlation ID |
| request_id on successful body | Existing internal RAG execution ID |
| request_id on ErrorResponse | Same as HTTP correlation ID |

The route logs the mapping between HTTP and RAG identifiers. This provides the future admin portal a way to correlate an HTTP failure with pipeline diagnostics, but durable logs and analytics storage have not been implemented yet.

### Error contract

```json
{
  "error_code": "validation_error",
  "detail": "Invalid request. Check the submitted fields.",
  "request_id": "http-request-id"
}
```

| Status | Meaning in this application |
|---|---|
| 200 | Answer, abstention or healthy/degraded health probe |
| 404 | Unknown path |
| 405 | Unsupported method |
| 422 | Request failed validation |
| 503 | Unavailable inference/service, owner contention or not-ready probe |
| 500 | Unexpected/internal contract error |

HTTP exception handlers preserve significant headers such as Retry-After and Allow. They do not echo raw exception messages or invalid input. ErrorResponse is used for application HTTP errors; readiness deliberately returns its own detailed health schema even on 503. Answers, errors and readiness responses use no-store.

Sanitized access/error logs reduce exposure but do not guarantee that unrelated SDK, database, server or pipeline logs are private. Before deployment, audit logging, secrets, provider retention, redaction and access controls.

## 11. Liveness and readiness

Liveness answers whether the process responds. It does not depend on external services. Readiness answers whether the instance should accept traffic for its intended work.

| DB | Redis | RAG owner | Corpus | HTTP | State |
|---|---|---|---|---:|---|
| healthy | healthy | healthy | healthy | 200 | ready |
| healthy | unhealthy | healthy | healthy | 200 | degraded |
| unhealthy | any | any | unchecked/unhealthy | 503 | not_ready |
| healthy | any | unavailable/closing | any | 503 | not_ready |
| healthy | any | healthy | missing/mismatch | 503 | not_ready |

The current schema has only healthy/unhealthy at dependency level, so an unverified corpus when DB is down is listed as unhealthy. Readiness probes verify the exact in-memory scope and do not acquire the inference lock. An occupied owner is still healthy; a closing owner is unhealthy.

No inference calls are made by these health probes. Initialization does not guarantee an API key is still accepted, that model providers have quota or that a provider is reachable. A production health design may add separately budgeted synthetic inference probes, but that is not part of this module.

## 12. Testing strategy

### Test levels

- Unit tests: request schema, response mapping, service options, resource lease and cleanup logic in isolation.
- Route tests: real HTTP router and dependencies with deterministic fake resource factory.
- Integration tests: real FastAPI lifespan, HTTP middleware, dependency injection, actual request-service composition, real resource lease and response mapping; external model clients, adapters and pipeline collaborators are mocked.
- Live smoke checks: actual local Uvicorn instance, with a real corpus, DB, Redis and provider execution for appropriate queries.
- Live benchmark: bounded concurrent local requests, with explicit opt-in for real inference.

Mocks are intentional for reproducibility, cost control and failure injection. They do not establish actual third-party availability.

### Selected automated tests

| Test module | Count |
|---|---:|
| test_rag_service.py | 6 |
| test_rag_resources.py | 6 |
| test_api_foundation.py | 14 |
| test_rag_api_schemas.py | 17 |
| test_rag_endpoint.py | 14 |
| test_http_middleware.py | 14 |
| test_rag_api_integration.py | 9 |
| Total selected in isolated regression run | 80 |

All 80 selected tests passed in the isolated workspace using mocked/stub infrastructure. The developer reported the 17 schema tests passing and all nine integration tests running on Windows. Do not present 80 as the full current repository-wide Windows test count.

The nine integration scenarios:
1. Lifecycle success and two-request isolation, reverse cleanup, shared client ownership.
2. Invalid request does not initialize the service.
3. Safe abstention and cleanup.
4. Failed generation followed by recovery.
5. Timeout followed by recovery.
6. Partial adapter construction failure cleans up the earlier adapter.
7. Invalid citation IDs fail closed and release the resource.
8. Redis degraded readiness does not block uncached RAG.
9. Real lease contention returns 503 with Retry-After, health stays ready while busy, and a new request succeeds after the active request completes.

A 50 ms lease timeout is injected only in the contention test; production/local service defaults are unchanged.

### Live smoke results from earlier in Phase 34

- Valid social-media question: HTTP 200, success, five cited sources, 2960.920 ms server header time.
- Empty question: HTTP 422, validation_error with matching request ID, 0.899 ms.
- Invalid path: HTTP 404, not_found with matching request ID, 0.499 ms.
- Initial readiness: HTTP 200 with DB and Redis healthy, 21.601 ms (before extended corpus checks).
- Later benchmark readiness validates all four healthy checks in every measured request.

## 13. HTTP performance benchmark

### Design of the benchmark

scripts/benchmark_rag_api.py uses a single async HTTPX client per run with bounded connection concurrency. Requests are sent in waves: all requests in the current wave complete before the next wave begins. RAG workloads deliberately pace waves to limit consumption. This is a burst/closed-loop-style benchmark, not an open-loop fixed-arrival-rate stress test.

Warmup requests are excluded from measured samples. Live RAG has no warmup, requires explicit inference permission, verifies readiness before starting, limits concurrency to 3 and measured requests to 12, requires at least 30 seconds between multiple waves, and stops additional waves after an invalid RAG result. No automatic retries are added by the benchmark client, although the server's existing provider retry/fallback policies may still run. The client targets loopback only, ignores environment proxies and does not follow redirects.

Modes:
- live: expected HTTP 200 and alive.
- ready: expected HTTP 200, ready and four healthy dependencies.
- invalid: expected HTTP 422 and validation_error with matching HTTP request ID.
- rag: expected HTTP 200 and successful AskResponse (four fixed answerable corpus questions).

A valid abstention is a legitimate API response, but counts as an unexpected outcome for this particular answerable workload. Reports store safe measurements and IDs rather than answer bodies, user text or credentials.

### Metrics and formulas

- Wall latency: client elapsed time from issuing the request to receiving the response.
- Server header latency: X-Process-Time-Ms.
- Mean = sum(latencies) / number of measured samples.
- Nearest-rank percentile: sort n measurements; P(q) is the ceil(q*n)-th value (1-indexed). For 4 observations, both P95 and P99 are simply the maximum.
- Valid outcome percentage = valid / attempted * 100.
- Failed outcome percentage = failed / attempted * 100.
- Paced attempts/s = attempted / full measured elapsed seconds, including deliberate inter-wave waits.
- Active valid/s = valid / total active wave duration; excludes deliberate pacing but includes within-wave contention, client overhead and network/service execution.

Throughput is not simply the reciprocal of mean per-request latency under concurrency; concurrent waiting and overlapping work change the elapsed denominator.

## 14. Actual live benchmark results

**Evidence:** Developer-supplied console output from five benchmark runs, dated 19 December 2026 UTC (20 December IST). The run IDs below identify the original JSON/CSV records in the developer's local project. Raw report files were not provided, so this analysis uses the printed summaries.

### Workload design

| Mode | Measured requests | Concurrency | Warmup | Delay between waves | Expected HTTP |
|---|---:|---:|---:|---:|---:|
| live | 50 | 10 | 5 | 0 s | 200 |
| ready | 20 | 2 | 2 | 0 s | 200 |
| invalid | 50 | 10 | 5 | 0 s | 422 |
| rag sequential | 4 | 1 | 0 | 45 s | 200 |
| rag concurrent | 4 | 2 | 0 | 45 s | 200 |

In total, 128 measured requests completed: 78 HTTP 200, 50 intentional HTTP 422, 128 expected outcomes and zero unexpected failures. All runs returned unique HTTP IDs within their measured samples and no stop reason. Twelve warmups and two RAG readiness preflight requests were excluded from the 128 measured samples.

### Client wall latency (milliseconds)

| Mode | Min | Mean | P50 | P95 | P99 / max |
|---|---:|---:|---:|---:|---:|
| live | 5.693 | 14.256 | 14.134 | 23.344 | 26.456 |
| ready | 26.078 | 40.932 | 30.208 | 98.878 | 99.132 |
| invalid | 6.093 | 15.852 | 14.731 | 29.783 | 30.195 |
| rag sequential | 2020.843 | 2614.766 | 2504.028 | 3377.287 | 3377.287 |
| rag concurrent | 1539.440 | 4084.264 | 2850.943 | 6154.289 | 6154.289 |

### Server time to headers (milliseconds)

| Mode | Mean | P50 | P95 | P99 |
|---|---:|---:|---:|---:|
| live | 0.263 | 0.254 | 0.402 | 0.420 |
| ready | 38.289 | 28.126 | 95.076 | 96.557 |
| invalid | 1.118 | 0.804 | 2.794 | 3.636 |
| rag sequential | 2608.428 | 2496.152 | 3374.372 | 3374.372 |
| rag concurrent | 4078.133 | 2847.902 | 6145.283 | 6145.283 |

### Observed throughput

| Mode | Full elapsed s | Active wave s | Paced attempts/s | Active valid/s |
|---|---:|---:|---:|---:|
| live | 0.108 | 0.105 | 461.271 | 474.216 |
| ready | 0.432 | 0.430 | 46.257 | 46.496 |
| invalid | 0.121 | 0.118 | 411.970 | 423.821 |
| rag sequential | 145.484 | 10.461 | 0.027 | 0.382 |
| rag concurrent | 56.945 | 11.948 | 0.070 | 0.335 |

Throughput values come from unrounded elapsed times in the original script; displayed durations are rounded. The short non-inference runs are not sustained capacity tests.

### Individual RAG request times (rounded console values, ms)

| Question ID | Sequential | Concurrent |
|---|---:|---:|
| privacy | 3377.29 | 2850.94 |
| bullying | 2556.91 | 5792.39 |
| public_computer | 2020.84 | 6154.29 |
| zero_trust | 2504.03 | 1539.44 |

The concurrency-two run used two waves: privacy/bullying, followed by public_computer/zero_trust. Within a wave the request completion order is not guaranteed, and the benchmark prints results in submitted order rather than completion order.

### Interpretation and engineering decisions

- Liveness mean server time was 0.263 ms. The HTTP routing/middleware path was inexpensive for this simple route in the observed run.
- Validation mean server time was 1.118 ms, so malformed requests were rejected without invoking inference. This is corroborated by automated dependency-validation tests.
- Readiness mean server time was 38.289 ms and mean client wall time 40.932 ms. DB, Redis and scope verification add real I/O cost, as intended. The largest two client observations were near 99 ms. A stage breakdown was not collected, so the source of the tail cannot be identified.
- Sequential RAG mean was 2.615 s. Concurrent mean was 4.084 s, a 56.2% increase. Concurrent active-wave throughput was 0.335 versus sequential 0.382 valid/s, about 12.3% lower in this run. The one-slot architecture plausibly explains additional queueing, but provider variability, request ordering and external service times were not controlled. No independent queue-duration metric is present.
- Concurrent paced throughput was higher because two waves needed one 45-second pause, whereas four sequential waves needed three pauses. This is not evidence of greater backend inference capacity.
- Eight inference requests returned successful contract-valid answers. This is not a new semantic answer-quality evaluation; Phase 31 contains the separate judge-based evaluation.
- Four requests per RAG setting are insufficient for statistically meaningful tail-percentile claims. P95/P99 equal the maximum at this sample size. Repeat controlled runs with larger quota-approved samples, matched provider configurations, stage telemetry, and eventually realistic traffic before setting SLOs.
- The API is ready to proceed with local feature development. Nothing here establishes a production SLA, sustained throughput, maximum concurrency, external-model quota capacity or resilience to long-duration load.

### Original run IDs

All under data/evaluation/api/benchmark_runs/:

| Mode | Run ID |
|---|---|
| live | 20261219_203618_28f24d19 |
| ready | 20261219_203627_000a7d62 |
| invalid | 20261219_203637_6ea8fc5d |
| rag sequential | 20261219_203645_bedbd23c |
| rag concurrent | 20261219_203917_7fd454b0 |

Each run saves report.json (configuration, warmups, preflight, measured samples and summary) and samples.csv (one row per measured request).

## 15. Reproduction runbook (Windows)

Run from the CyberShield_AI project root with Docker dependencies and the configured .venv. Do not paste provider secrets into chat.

```powershell
Set-Location -LiteralPath "C:\Users\Lenovo\OneDrive\Desktop\Resume Project[RAG]\Backend\CyberShield_AI"
docker compose ps
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --env-file .env --no-access-log
```

If port 8000 is occupied, stop the intended old Uvicorn instance (Ctrl+C in its terminal) or choose another port and match --port in the benchmark. Do not kill an unknown process blindly.

Use a second terminal:
```powershell
curl.exe -i http://127.0.0.1:8000/health/live
curl.exe -i http://127.0.0.1:8000/health/ready
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

For live benchmarks use the same server configuration each run:
```powershell
.venv\Scripts\python.exe -m scripts.benchmark_rag_api --mode live --requests 50 --concurrency 10 --warmup 5
.venv\Scripts\python.exe -m scripts.benchmark_rag_api --mode ready --requests 20 --concurrency 2 --warmup 2
.venv\Scripts\python.exe -m scripts.benchmark_rag_api --mode invalid --requests 50 --concurrency 10 --warmup 5
```

Explicitly opt in to billable/quota-consuming inference only when provider quota permits, and let quotas recover between runs:
```powershell
.venv\Scripts\python.exe -m scripts.benchmark_rag_api --mode rag --requests 4 --concurrency 1 --delay 45 --allow-inference
.venv\Scripts\python.exe -m scripts.benchmark_rag_api --mode rag --requests 4 --concurrency 2 --delay 45 --allow-inference
```

Do not repeatedly run failed inference tests blindly. Review HTTP status, error code and corresponding server logs before retrying. A 503 can reflect quota exhaustion, lease contention or another service failure.

## 16. Interview and revision questions

**What is ASGI versus WSGI?** ASGI provides an async message interface and supports protocols such as WebSocket/lifespan. WSGI is the synchronous web application interface. FastAPI runs on an ASGI server.

**Why use APIRouter instead of one large main.py?** Separate transport responsibilities by domain, enable independent route prefixes/tags and keep bootstrap focused on registration and lifecycle.

**What is dependency injection?** The caller/framework supplies required collaborators instead of the business logic constructing and owning everything. This supports deterministic mocks, reusable service composition and scoped lifecycle.

**Why use Pydantic request and response models?** Validate and normalize untrusted input, define a machine-readable contract, enforce allowed output fields, and fail safely before expensive work.

**Why not expose the RAGResponse directly?** It contains internal retrieval and generation metadata that is not required by clients. Explicit mapping gives a stable, limited public schema.

**What is a connection pool?** Reusable connections owned by an engine, with limits on concurrent acquisitions. It avoids opening a new connection for every request. Session lifetime and pool lifetime are different.

**Why not call synchronous code directly in async def?** Blocking I/O holds the event-loop thread and prevents other tasks from progressing. Offload blocking operations safely; keep sessions in their owning worker thread.

**What is a semaphore or lock?** A lock permits one entrant; a semaphore permits a bounded number. We use a single lock per process to protect shared client state. More workers introduce separate locks rather than one global limit.

**What is backpressure?** Restricting or rejecting work when limited resources cannot accept it promptly. The lease timeout returns 503 instead of waiting indefinitely for an inference slot.

**What is the difference between 422, 503 and 500?** 422 is invalid input; 503 represents unavailable capacity/dependency or failed generation; 500 represents an unexpected internal failure or invariant violation.

**Why does abstention return 200?** The pipeline completed normally and found insufficient evidence. This is part of the domain contract, not a transport failure.

**What is liveness versus readiness?** Liveness detects whether the process responds. Readiness checks whether dependencies and local resources can serve intended requests. Restarting a process unnecessarily during a transient external outage can worsen an incident.

**Why two IDs?** The HTTP ID correlates the whole transport request including errors before pipeline execution. The internal RAG ID identifies pipeline-specific traces. Logging the mapping supports investigation.

**Why use no-store?** Prevent compliant HTTP caches from storing sensitive request-derived response representations. This does not guarantee all clients, logs or model providers avoid retention.

**Why are P95 and P99 important?** Outliers may harm user experience even when mean latency is low. We need sufficient, representative samples to estimate tails.

**Why can increasing concurrency make latency worse?** Limited resources create waiting and contention. Concurrent arrivals are not necessarily parallel inference; a one-slot lease queues work.

**What is the difference between unit, integration and live performance tests?** Unit tests check individual logic; integration tests cover collaboration and boundary contracts; live tests involve a running system and real environment behaviour.

**What is fault injection?** Intentionally introducing controlled failures to verify recovery, cleanup and safe error mapping before incidents happen in real traffic.

**How would you scale this backend?** First instrument per-stage latency, queue duration, token usage and errors; verify external quotas and client thread-safety. Then evaluate bounded concurrency, pool sizing, worker count, task queueing, rate limiting and caches with controlled load tests. Do not infer scaling capacity from one four-request experiment.

## 17. Current limitations and next module

The current API is local-only, uses a fixed staged corpus and has a single RAG slot per process. It does not yet provide:
- authentication, user accounts or admin RBAC;
- per-user limits or quota enforcement and public exposure hardening;
- administrative upload pipeline and safe knowledge-base activation;
- persistent request logs, token usage or latency analytics;
- separate queue wait metric, distributed tracing or durable observability;
- production CORS, TLS, network/security deployment policy, or secrets rotation;
- chat sessions, streaming or Flutter/admin UI integration;
- production load tests, SLOs and multi-instance coordination.

Redis caching exists from Phase 33 but remains intentionally disabled by default for arbitrary public API questions. Production publication remains a deferred capability, not completed in this phase.

**Next Phase 35:** Authentication, authorization and RBAC for end-user and admin capabilities. Then document upload and ingestion lifecycle, monitoring/analytics, API hardening, chat/streaming and frontend integrations. AWS deployment remains postponed until the local backend and admin/user interfaces are ready.

### Resume/interview-safe summary

Implemented a reusable, versioned FastAPI entry point for an evaluated citation-grounded RAG pipeline with typed contracts, lifecycle-managed resources, serialized client access, request correlation and safe errors, dependency-aware readiness and bounded HTTP benchmarking. Observed 128/128 expected outcomes in a local short benchmark, including eight successful live RAG requests; sequential mean RAG time was 2.615 seconds for four sampled requests. These are local observed measurements, not production guarantees.
