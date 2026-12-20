# CyberShield AI — Phase 36: Observability and Admin Monitoring

**Module:** RAG telemetry, structured logs, Loki/Alloy, protected monitoring APIs  
**Status:** Implementation and isolated integration tests complete; final live verification on the existing Windows project remains pending.  
**Scope:** Local development; no new PostgreSQL telemetry table, no production deployment or frontend implementation.

## 1. Motivation and requirements

A RAG response is the output of multiple independent stages: query embedding,
retrieval, reranking, context assembly, model generation, validation and fallback.
A slow or incorrect response is difficult to investigate if the only information
is the answer or an unstructured console message. We need separate measurements
for the HTTP request, stage latencies, model attempts, token accounting, cache
effectiveness and failures. Admins need protected APIs to retrieve this data
without requiring direct access to the database, Redis or telemetry store.

We chose a small log-based observability stack that fits the existing local
FastAPI application. Existing PostgreSQL and Redis remain intact. We intentionally
did not introduce Prometheus, OpenTelemetry tracing, Grafana dashboard server,
a second queue broker or a new persistent metrics database for this phase.
These are possible extensions, not currently implemented features.

### Functional requirements

- One intended structured completion record per POST /api/v1/rag/ask, including
  early authentication and validation failures.
- Correlate the transport request to the RAG pipeline request; capture diagnostics
  before resource lease release.
- Preserve response behavior if observation or logging fails.
- Record model attempts, known token usage and missing fields, cache states, latency,
  source counts, fallback outcomes and normalized error categories.
- Support optional sanitized local question/answer inspection separately from metadata.
- Provide read-only admin APIs for request history/detail and five analytics views,
  with bounded queries, predictable error contracts and no arbitrary upstream query input.

### Non-functional requirements

Security and least privilege; bounded local files and memory queues; no raw auth
payloads; bounded work on the read path; safe degradation; testability with
dependency injection. The module is best-effort telemetry, not a durable audit
ledger, billing system or full application monitoring platform.

## 2. Concepts and architecture

Monitoring identifies known conditions using measurements. Observability helps
investigate unexpected behavior through the system's emitted data. Logs describe
individual events; metrics summarize numerical measures; traces correlate spans
across stages/services. We record typed request-level timings and correlation IDs
and derive numerical summaries from those logs. We do not emit distributed spans
or implement a standard tracing backend.

```mermaid
flowchart TD
    U[Authenticated client] --> H[FastAPI HTTP middleware]
    H --> R[Protected RAG endpoint]
    R --> P[Existing RAG pipeline]
    P --> R
    R --> T[Allowlisted diagnostic projection]
    H --> Q[Bounded in-process observation queue]
    T --> Q
    Q --> W[Single rotating JSONL writer]
    W --> E[events.jsonl]
    W --> S[payloads.jsonl - optional local only]
    E --> A[Grafana Alloy]
    S --> A
    A --> L[Local Loki]
    L --> C[Bounded typed Loki client]
    C --> M[Admin monitoring APIs]
    M --> D[Future admin web dashboard]
```

Alloy is a collector; it reads explicitly configured files, parses timestamps
and forwards the records. Loki stores/query logs using stream labels and log
content. Labels are intentionally low-cardinality: service, environment, log_type
and collector file metadata. Request IDs and model names remain JSON fields,
rather than creating a unique stream for each request. LogQL queries are assembled
server-side from fixed stream selectors and validated filters, not accepted as raw
query text from a caller.

PostgreSQL continues to store application state and the current user role, Redis
continues to serve cache use cases. Loki is not the application source of truth.

## 3. Implementation map

| Subphase | Responsibility | Main components |
|---|---|---|
| 36.1 | Typed metrics and projection | telemetry_schemas.py, metrics.py |
| 36.2 | Local collection/storage | unified root docker-compose, Loki and Alloy configs |
| 36.3 | Structured logging and privacy | logging_config.py, structured_logger.py, payload_sanitizer.py |
| 36.4 | Instrumentation | http_instrumentation.py, narrow main/RAG route hooks |
| 36.5.1 | Admin reads | loki_client.py, monitoring.py, monitoring_router.py, admin_monitoring.py |
| 36.5.2 | Overview and latency | monitoring_analytics.py (schemas and service), analytics_routes.py |
| 36.5.3 | Usage and model reliability | monitoring_usage.py (schemas and service), usage_routes.py |
| 36.5.4 | Cache and errors | monitoring_reliability.py (schemas and service), reliability_routes.py |
| 36.5.5 | Integration and verification | test_monitoring_integration.py, verify_monitoring_integration.py, this document |

Services reside under app/services/observability, API output schemas in
app/schemas and router registration in app/api. The installers add files and
patch bounded router registration anchors; they do not replace unrelated code.
The 36.4 error contract patch is separate from the monitoring features.

## 4. Infrastructure and lifecycle

Root Compose project cybershield includes PostgreSQL (pgvector), Redis, Loki
and Alloy. Host ports are loopback-only.

| Service | Host endpoint/port | Purpose |
|---|---|---|
| PostgreSQL | 127.0.0.1:55433 | Application data and vectors |
| Redis | 127.0.0.1:6380 | Application cache |
| Loki | 127.0.0.1:3100 | Local log store and query API |
| Alloy | 127.0.0.1:12345 | Collector diagnostics/readiness |

The supplied Compose package pinned Loki 3.7.0 and Alloy v1.19.2.
The Loki and Alloy config files are mounted read-only. Alloy tails
infrastructure/observability/runtime/logs (read-only mount) and stores its
state in a named volume; Loki stores its data in a separate volume. Ordinary
container restart does not intentionally erase those volumes.

| File/stream | Intended Loki retention | Local handling |
|---|---:|---|
| events.jsonl / event | 30 days | 5 MiB active file + 2 backups |
| payloads.jsonl / payload | 7 days | 2 MiB active file + 2 backups |
| smoke.jsonl / smoke | 24 hours | Synthetic infrastructure check only |

Local event/payload rotation totals approximately 21 MiB, excluding smoke,
container logs and Loki data. Serialized JSON lines are at most 48 KiB; oversized
records are dropped rather than split. Local rotation is size-based, not a
time-based privacy guarantee. Loki retention runs asynchronously and is not
a hard quota. Never use docker compose down -v unless deliberate volume deletion
is desired. The collector follows active files rather than rotated archives;
rotation or collector lag can lose records. This version has one Uvicorn worker
as a prerequisite because concurrent process rotation is unsafe.

## 5. Telemetry contract

HTTPRequestMetric holds schema_version=1, transport UUID, started_at, route,
authenticated user ID if known, HTTP status, HTTP duration, pipeline_state and
optional RAGMetrics. The writer adds UTC timestamp and event=rag_http_completed.

Pipeline states:
- not_started: no pipeline execution observed, such as rejection.
- returned: typed RAG result present, including a result whose mapping later fails.
- failed_without_result: pipeline raised before a result could be captured.
- unknown: observation could not establish valid metrics.

RAGMetrics contains status success/abstained/failed; error_category; pipeline,
retrieval, context and generation durations; nullable embedding/dense/reranking
timings; retrieved chunks, context passages, cited sources; strategy and
reranking diagnostics; answer provider/model, fallback flag and level; an ordered
tuple of generation attempts; three CacheObservation instances. Generation
attempts have provider, optional model, status success/failed/skipped, nullable
latency and nullable input/output/provider-reported-total tokens. The known
sums and missing counts are written as generation_usage and revalidated
on read. Projection permits only typed allowlisted fields, not full internal
model_dump output. Unknown error codes normalize to other, not arbitrary text.

The HTTP request ID is the X-Request-ID header. The JSON RAG response request_id
identifies the internal pipeline. They differ intentionally; logs map them.
Use the HTTP ID for monitoring route lookup. Payload records contain both IDs.

### Lifecycle, async and failure isolation

RAG observation wraps the existing HTTP middleware and only accepts the exact
POST /api/v1/rag/ask route. The authenticated route calls observation around
the existing service result while diagnostics still belong to that request.
The mapped public response is the only permitted answer capture source.
The outer middleware records the final HTTP status, including rejected requests.

A bounded asyncio.Queue (128 pending items by default) accepts observations
without waiting for disk writes. A single worker uses asyncio.to_thread for
blocking file I/O. Shutdown drains accepted entries, then closes the sink.
If the queue is full, the whole record is dropped. File writes are flushed
but not fsync-backed or transactional. Shutdown is not guaranteed time-bounded
if a disk operation hangs. Queue drops, capture failures and sink counts are
reported at shutdown in the application console. No durable retry system.
These decisions trade guaranteed completeness for bounded request overhead.

## 6. Privacy and access control

Use .env and start with --env-file .env. Default flags are false.
For ordinary local monitoring:

```dotenv
OBSERVABILITY_ENABLED=true
OBSERVABILITY_LOG_PAYLOADS=false
OBSERVABILITY_ADMIN_PAYLOAD_ACCESS=false
```

For temporary synthetic local debugging only, set both latter flags true with
a trusted APP_ENV of local/development/dev and restart. Logging and reading
are independently controlled. Do not enable either payload flag in production.
The locally opt-in payload writer accepts only validated question and public
answer, removes controls, normalizes text, masks common sensitive patterns and
withholds suspected credentials, then truncates to the default 2000 characters
per field. It may miss secrets or over-redact; captured content remains sensitive.
There is no arbitrary body capture, auth body, provider raw response or retrieved
context logging in this module. Existing other console logging is not sanitized
retroactively. No direct user ID in payload record, but linked metadata can
identify the account; pseudonymization does not mean anonymous.

All admin routes use the existing bearer-token validation and DB role check.
Ordinary users cannot query Loki via API. Payload inspection additionally checks
the separate local opt-in, requires the corresponding HTTP 200 success/abstained
event and matching HTTP/RAG IDs, and logs admin and target IDs on successful
inspection. That console record is not a durable access audit trail. Responses are
no-store. No raw payload returned by overview, latency, token-usage, cache or errors.

Loki itself is unauthenticated in our development config. Keep its binding
loopback-only; never publicly expose Loki or the collector. Admin RBAC does not
protect raw Docker volumes or local log files. Production would need restricted
network access, protected storage, authorization at the telemetry boundary,
key/secret management, retention/deletion policy and reviewed access auditing.
Do not commit runtime logs or backups. Disable payload capture/read after debugging;
retained payloads remain until deletion or retention. Do not assume disabling
flags retroactively erases data.

## 7. Monitoring API contract

Prefix /api/v1/admin/monitoring, method GET, bearer token with current admin role.

| Route | Parameters / purpose |
|---|---|
| /requests | start/end, limit 1–100 (50 default), before_ns, http_status, rag_status, user_id; summary rows |
| /requests/{http_request_id} | start/end, typed details, no raw line |
| /requests/{http_request_id}/payload | start/end, separately gated local payload |
| /overview | start/end, traffic and outcome counts / summary |
| /latency | start/end/bucket_minutes, aggregate + stage latency |
| /token-usage | start/end/bucket_minutes, model/provider/usage/fallback/trends |
| /cache | start/end/bucket_minutes, cache layers and trends |
| /errors | start/end/bucket_minutes, request/route errors and recent incidents |

Time windows use timezone-aware ISO 8601 values, UTC normalized; [start,end).
Default last hour except detail/payload last 24h; max seven days, start no older
than 29 days, end not in future. Bucket sizes 5, 15, 60, 360 or 1440 minutes,
automatic size when omitted, max 168 buckets; final bucket may be shorter.
Buckets anchored to start, not clock-hour alignment; membership by Loki timestamp
(usually writer timestamp parsed by Alloy), not request arrival. Empty buckets
are returned. Use consistent end/start across dashboard calls; late ingestion
can still change results between calls.

Pagination: pass exact returned start/end/filters with next_before_ns string
to avoid JavaScript nanosecond precision loss. If timestamp ties would split a
page, defer the entire boundary group; if a page is tied, pagination_blocked
indicates the client should narrow filters or increase limit. No snapshot
isolation. Inspect HTTP status and error_code; never show partial data as complete.

| Status | Meaning |
|---|---|
| 200 | Valid result (may contain zero observed events) |
| 401 | Missing/invalid authentication |
| 403 | Not admin or payload inspection disabled |
| 404 | Record unavailable in selected window/retention |
| 422 | Invalid input or analytics_range_too_dense |
| 503 | Storage busy/unavailable, corrupt or ambiguous matching records |

Existing central ErrorResponse includes error_code, detail, request_id.
The explicit dense-range response directs the client to select a shorter interval.
A 404 does not prove a request never existed, and 200 with zero rows does not
prove that no traffic occurred.

### Query budgets and correctness

Loki URL fixed to loopback; proxies/redirects disabled, response at most 8 MiB,
101 rows per query, each line 48 KiB max, four in-flight queries per process, five
second socket timeout (not a hard wall-clock deadline). Analytics scan up to
1000 records and 20 pages, two concurrent scans. Probe one extra row to
detect truncation, avoid split timestamp groups, reject duplicate request IDs or
malformed/unexpected events. If dense or unresolved, no partial statistics are
returned. Each separate endpoint scans its own view. These bounds favor a small
project; high-volume dashboard needs server-side aggregation or metrics backend.

## 8. Dashboard metrics and interpretation

### Overview / latency

HTTP success = 2xx / known HTTP status requests * 100. Unknown HTTP status
excluded from denominator and counted separately. RAG answer success = successful
returned results / all returned results * 100. It differs from HTTP 200 and can
be lower because valid abstention is not a generated answer. Distinct known user
IDs are observed users in the range, not registered/active users across the whole
application. Requests/minute = observed events / interval minutes.

Track HTTP and pipeline latency separately: HTTP includes admission, auth,
validation and response handling; pipeline latency only exists for returned
metrics. Stage timings use known samples only. Mean, min/max, nearest-rank P50,
P95, P99. Nearest rank = sorted samples at ceil(p*n)-1. For 10, 20, 30, 40, 50 ms,
P50=30 and P95=P99=50. No samples => null; zero measured duration is valid.
Cached elapsed times describe the observed request, not original model duration.

### Token usage / model performance

Generation actual route-attempt records exclude skipped routes; success/failed
are recorded orchestrator attempt outcomes, not a guarantee of network call
or billable usage. An abstention can arise from a successful model attempt.
Group by recorded provider and model, preserving null model names. Never
attribute a cache hit to the historical generator as a new call. Known token sums
include reported usage from failed routes; missing values stay missing and
are counted. Provider-reported total is independent of input/output sums:
do not infer a missing total. Reranker usage tracked separately, not assigned
a guessed provider/model. Embedding token usage was not captured.

Configured generation routes are Groq openai/gpt-oss-120b, Groq
openai/gpt-oss-20b, Gemini gemini-3.5-flash-lite in the tested local configuration;
the endpoint reports actual recorded names rather than hardcoded routes.
Providers can be unavailable, blocked, rate-limited or output invalid responses.
Fallback rate uses the recorded flag on requests with non-skipped attempts;
separate final success/abstention/failure counts and flag on no-attempt results
avoid treating a cached flag as a current fallback. Not equivalent to billing
or guaranteed primary route failure.

### Redis cache metrics

Embedding (vector), retrieval (ranked chunks) and answer (verified result)
caches are distinct. States: disabled, not_used, hit, miss, mixed, unknown.
Hit rate = hits / (hits + misses) * 100 over observed operations, not requests.
If one cache has 7 hits and 3 misses, rate=70%; a disabled cache or zero
observed operations has null rate, not 0%. Separate read errors, write errors,
invalid entries and missing counter fields on observed caches. Lookup latency
from reported samples only, not a synthetic zero. Existing embedding lookup
latency may be unavailable. Hit counts cannot alone establish saved dollars,
tokens or exact avoided work. Statistics are request-local, not global Redis INFO.

### Errors and incidents

HTTP 4xx (rejected requests) and 5xx (server-side failures) are separate. HTTP
error rate = sum 4xx+5xx / known HTTP statuses. Request failure union counts
HTTP >=400, returned RAG failed, or failed_without_result once per record.
Do not add the counts directly because one request can satisfy multiple.
A recovered failed route followed by a successful fallback is not a failed
request. Keep failed routes, skipped routes, reranking fallback reasons and
final RAG failures in separate distributions. Categories are typed: timeout,
rate_limit, unavailable, invalid_output, configuration, blocked, other or
unknown for missing relevant categories. No raw exception details. Most recent
20 incidents include only safe metadata and IDs, including recovered failed
generation attempts and recorded reranking fallbacks. Failed without result
cannot reveal a provider reason not captured in telemetry. Valid abstentions
are not counted as failures absent an independent error.

## 9. Validation and local operations

### Automated results

| Suite | Tests passed |
|---|---:|
| Typed metrics | 19 |
| Structured logging | 28 |
| Instrumentation | 13 |
| Admin monitoring | 31 |
| Overview/latency | 25 |
| Token usage | 19 |
| Cache/error | 20 |
| Cross-component integration | 5 |
| Total isolated tests | 160 |

The five integration tests persist actual JSONL files using the real writer,
serve simulated Loki stream responses to the real client/parser and then
exercise all monitoring routes in FastAPI. They reconcile counters, verify
no payload stream read by analytics, verify opt-in IDs, RBAC before storage,
corrupt event rejection and sanitized upstream errors. They do not run Alloy,
Loki or real auth storage. Prior four auth-wiring tests use existing local auth
dependencies and need to be run on Windows. A prior actual Phase 36.4 Loki
delivery was reported by the user, not proof of later integration. Observed
sample: HTTP ID 1083b579-ef3e-4563-be1b-b236578c03ec, RAG ID
4a9c092f-be90-4bcc-aa89-3e9b709aba81, HTTP 4289.319ms, pipeline 4249.065ms,
one generation attempt, known 2765 input and 294 output tokens; one matching
payload. This is a single logged request, not a performance benchmark.

Windows CMD at project root:

```cmd
docker compose up -d
docker compose ps
.venv\Scripts\python.exe -m scripts.test_observability_stack
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_observability*.py" -v
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_admin_monitoring*.py" -v
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_monitoring_*.py" -v
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --env-file .env --no-access-log
```

Expected 60 observation + 35 admin (includes 4 real auth-wiring fixture tests)
+ 69 dashboard/integration tests = 164 if installed suites match package versions.
Only 160 were executed in the isolated overlay. The Windows live test additionally
needs actual access tokens and a fresh successful synthetic request already
ingested. In Swagger /docs select a normal user and a dedicated admin account;
do not promote arbitrary accounts or expose tokens. Submit an answerable
synthetic question and copy the X-Request-ID response header. Use existing
verify_rag_observation to verify ingestion first. Then run:

```cmd
.venv\Scripts\python.exe -m scripts.verify_monitoring_integration --request-id YOUR-HTTP-UUID
```

The read-only helper asks for distinct admin and ordinary user tokens via
hidden prompts (use an interactive terminal). It tests 401/403 on all eight
routes and 200/no-store for allowed reads, reconciliation in a fixed window,
and 403 for payload inspection disabled. To verify optional inspection in the
trusted local synthetic case only, run with --expect-payload after both flags
are explicitly enabled and matching payload was ingested.
No token or payload text printed. If a narrow window is needed use --minutes;
dense ranges reject as designed. The script assumes a fresh successful event
and stable ingested logs; if late arrivals change counts, wait for ingestion,
narrow the interval or repeat with another fresh test. It does not generate
requests, change roles, open ports or modify data. A passing test demonstrates
sample behavior, not exactly-once delivery or production load capacity.

### Troubleshooting

- Startup/503: docker compose ps; inspect Loki/Alloy logs with
  docker compose logs --tail 100 loki alloy; curl http://127.0.0.1:3100/ready.
  Check service bind conflicts and existing container state.
- Empty results: confirm flags loaded with --env-file .env, inspect local
  events.jsonl privately, copy HTTP rather than RAG ID, wait for ingestion,
  use valid timezone-aware interval. Verify current server instance.
- 401/403: renew access token via login/refresh as appropriate; check existing
  account role, do not grant admin publicly. Payload inspection defaults off.
- 422 dense: choose a shorter interval, not a larger unbounded query.
- Cache rates null: inspect state counts; disabled or untouched is expected.
- Missing usage: provider did not report or result unavailable; never impute.
- Local disk: inspect volumes/rotation and retention; no unconditional deletion.

## 10. Limitations and next steps

This is local, bounded, best-effort RAG observability. No full traffic metrics,
cross-service tracing, alert rules, SLOs, automated remediation, storage quotas,
billing reconciliation or production readiness claim. A later stage may
introduce Prometheus/OpenTelemetry or pre-aggregations for larger traffic,
secure remote collection, durable access audits, strict retention and payload
deletion, concurrency/load testing and an operator dashboard.

Frontend integration should share a stable time window, use explicit empty,
unknown, error and loading states, cancel stale requests, handle 401/403
correctly, and restrict payload inspection by role and policy. Do not put
tokens or raw logs into client-side analytics or expose Loki directly.
Next project work: remaining admin backend requirements (document management
and ingestion lifecycle), followed by the actual admin portal and Flutter
end-user interface, with cloud deployment considered separately.

## 11. Interview takeaways

- Explain why RAG diagnostics differ from HTTP metrics, and why request IDs
  and internal pipeline IDs are correlated.
- Explain how async queue isolation reduces blocking but loses durability,
  and how bounded work controls resource use.
- Explain structured logs, low-cardinality labels, collection, retention,
  correlation, percentile latency, missing data and operation denominators.
- Explain why provider attempt failure, pipeline failure and abstention differ.
- Explain the security boundary: authentication proves identity; authorization
  checks current role; sanitization is defense-in-depth, not anonymization.
- Explain why a local log-backed solution is suitable at this scale and what
  would need redesign before high-volume or production use.
