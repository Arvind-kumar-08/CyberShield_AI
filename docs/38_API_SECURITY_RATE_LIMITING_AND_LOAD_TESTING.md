# CyberShield AI — Phase 38: API Security, Rate Limiting and Load Testing

**Documentation milestone:** 38.5  
**Implementation scope:** 38.1–38.4 (including compatibility and TTL verification corrections)  
**Purpose:** Engineering reference, local operations guide and AI Engineering / SDE Backend interview preparation.

> The live results below are from the developer's Windows machine. They demonstrate the listed checks, not sustained production capacity, complete security coverage or a full project regression run. The original RAG evaluation corpus, database schema and ingestion process remain unchanged.

## 1. Why this module exists

CyberShield exposes an authenticated RAG endpoint and authentication endpoints. Inference, embedding generation, password hashing, database access and document processing have different resource costs. A valid JWT does not imply an unlimited request allowance. The service needs to reject excessive requests and malformed input early, expose useful browser responses for the future admin portal, and collect reproducible performance evidence.

Phase 38 adds four complementary layers:

| Subphase | Responsibility |
|---|---|
| 38.1 | Distributed request quotas using existing Redis |
| 38.2 | Ordinary HTTP request-body size and receive deadlines |
| 38.3 | Browser CORS policy and HTTP response security headers |
| 38.4 | Bounded concurrency benchmark and verification |

No additional runtime service, database tables, gateway or cloud infrastructure was introduced. Existing Redis, PostgreSQL, FastAPI, Starlette, HTTPX and the HTTP error/observability contracts are reused. The compatibility version of Phase 38.1, rather than the initial rejected installer, is authoritative.

## 2. High-level architecture

```mermaid
flowchart TD
    A[Browser or native client] --> B[HTTP observation when enabled]
    B --> C[Security response headers]
    C --> D[CORS middleware]
    D -->|Preflight| E[Standard OPTIONS response]
    D -->|Ordinary HTTP| F[Request context and correlation]
    F --> G[Request size and read deadline]
    G --> H[FastAPI routes, validation and auth]
    H --> I{Protected policy?}
    I -->|Yes| J[Atomic Redis quota decision]
    J --> K[(Shared Redis)]
    J -->|Allowed| L[Route business logic]
    J -->|Rejected| M[429 or 503]
    I -->|No| L
    L --> N[Existing RAG, auth, health or admin services]
```

The diagram simplifies routing/dependency ordering. Protected RAG requests authenticate before the quota check and acquire the expensive resource lease afterward. Authentication routes apply their IP quota before their costly business operation. CORS preflight can return before request context/body protection; the outer security layer supplies correlation metadata when absent. HTTP responses unwind back through the middleware. Oversized ordinary requests can be rejected without starting business logic.

Middleware is code that surrounds request processing. Dependencies provide route-specific behavior (e.g. authenticated identity, database or RAG resource lease). They are complementary: a global body guard is useful even before identity is known; a quota based on user ID needs authenticated identity.

## 3. Phase 38.1 — Distributed rate limiting

### 3.1 Core concepts

**Rate limiting** controls how many operations a client can attempt in a time window. **Concurrency limiting** controls how many operations may be in progress at once. A request rate, a concurrent operation count and a model token budget are different units.

An in-memory dictionary would produce separate counters for different application workers and would lose state when a worker restarts. A shared Redis counter gives workers a common decision state. Redis is already deployed and has key expiration, integer increment and server-side Lua support.

Rate limiting is defense in depth: it limits selected abuse and costs, but it does not replace authentication, authorization, input validation, a global cost ceiling or edge DDoS protection.

### 3.2 Alternatives and decision

| Algorithm | Idea | Trade-off |
|---|---|---|
| Fixed window | Count requests in a bounded interval | Simple; allows bursts around window boundary |
| Sliding log | Store each recent event timestamp | More precise; state grows with event count |
| Sliding counter | Estimate count using neighboring windows | Smoother; approximate |
| Token bucket | Refill credits over time and spend one per request | Supports controlled bursts; additional state |
| Leaky bucket | Drain work at a configured rate | Smooth output; may queue or drop requests |

We selected a first-request-anchored fixed window: a small state footprint, straightforward testing, no new runtime dependencies. This is not an aligned wall-clock window, sliding window or token bucket. A client can use remaining quota just before expiration and immediately consume a fresh allowance.

### 3.3 Default route policies

| HTTP route | Identity | Limit | Window |
|---|---|---:|---:|
| POST /api/v1/rag/ask | Authenticated user UUID | 10 | 60 s |
| POST /api/v1/auth/login | Socket peer IP | 10 | 60 s |
| POST /api/v1/auth/register | Socket peer IP | 5 | 300 s |
| POST /api/v1/auth/refresh | Socket peer IP | 30 | 60 s |

All roles share the RAG policy, with separate counters per identity and policy. Validated attempts consume quota even when the downstream operation fails, abstains or hits the application cache. Invalid bodies and unauthorized RAG calls do not reach these quota call sites. Health routes and the general admin route family do not have a blanket Phase 38.1 quota.

Key layout:

```text
cybershield:ratelimit:v1:<policy>:<sha256(identity)>
```

Hashing avoids raw identifiers in Redis key names; it is not equivalent to anonymization. IPv4/IPv6 socket peers are normalized, including grouping IPv6 privacy addresses by /64. Multiple users behind NAT may share an IP quota, so an IP is not a reliable account identifier. Direct local access disables proxy header interpretation. A future reverse proxy must have an explicit trusted forwarding configuration; arbitrary client headers must not determine identity.

### 3.4 Atomic decision and race condition

Imagine two requests each read a count of 4 at a limit of 5. If read, check and update are separate operations, both may be allowed. Also, creating a counter and setting its expiry in separate commands introduces a failure interval between operations.

We execute the decision as one short Lua script on Redis:

```text
GET key
if missing:
    SET key = 1 with PX window_ms
    return allowed, limit - 1, window_ms
read count and PTTL
reject invalid counter state
if count >= limit:
    return denied, 0, remaining_ms
INCR key
return allowed, limit - new_count, remaining_ms
```

- SET with PX creates the counter with millisecond expiry.
- PTTL reads remaining time in milliseconds.
- INCR updates an allowed counter while retaining its expiry.
- Rejected requests neither increment nor refresh the counter.
- The server executes the Lua read/decision/update without interleaving other client commands. Atomic execution is not general rollback for arbitrary script errors.
- Once expired, the next request starts a new window.
- Retry-After is derived from the remaining TTL, rounded up to seconds, with minimum one second.

Example at a limit of five: first five requests are allowed with remaining quotas 4, 3, 2, 1 and 0. Requests six through twenty are rejected until the window resets.

### 3.5 Failure policy and async execution

| Outcome | HTTP | Behavior |
|---|---:|---|
| Allowed | Route's normal response | Continue |
| Quota exceeded | 429 | Existing rate_limited error contract, Retry-After |
| Redis error or invalid configuration/state | 503 | Fail closed; Retry-After: 5 |

Fail closed means the protected operation is not allowed simply because the quota store is unavailable. This protects costly paths at the expense of availability. The existing health contract can report degraded Redis availability. The RAG wrapper sends the synchronous Redis check to a threadpool, rather than blocking the async event loop. Sync auth paths already execute in a worker thread. Shared Redis does not replace the RAG resource lease or pool controls.

Redis eviction, restart or failover may lose counters. These quotas are protective controls, not durable usage accounting. Rate limit logs contain policy, correlation ID and safe retry information rather than query/password/token content.

### 3.6 Expiration test correction and live result

The first re-verification failed at the estimated sleep followed by an allowed-request assertion. A fixed local sleep did not establish that Redis had actually observed expiry. The exact timing cause was not established.

The smoke script was corrected to poll PTTL on the unique test key with a 15-second monotonic deadline, sleeping 100 ms between polls. PTTL = -2 indicates the key is absent; -1 indicates an existing key without expiry and causes failure. After disappearance, the test verifies a fresh request is allowed, remaining quota is 4 and the new counter has a positive TTL. No production limiter algorithm was changed. The test removes only its own isolated keys.

Final observed output:

```text
Concurrent calls: 20 | accepted: 5 | blocked: 15
Independent identities and policies: PASS
Rejected attempts do not extend TTL: PASS
Waiting for expiration...
Quota resets after TTL: PASS
REDIS RATE LIMITER VERIFIED
```

Earlier, the user confirmed 14 rate-limit tests passed. This live smoke validates the atomic Redis decision directly, not HTTP 429 behavior at scale. Actual route-level stress with real model calls was not performed here.

## 4. Phase 38.2 — HTTP request-body protection

Rate limiting alone cannot constrain how large a single request is or how long a sender takes to complete its body. A malicious or defective client could use an unnecessarily large JSON body before normal schema validation. Restrict encoded bytes at the HTTP boundary and keep existing Pydantic field validation downstream.

### 4.1 Defaults and upload exception

- Ordinary encoded body limit: 65,536 bytes (64 KiB), inclusive.
- Total ordinary body receive deadline: 10 seconds.
- Exact POST /api/v1/admin/documents/upload retains the Phase 37 authentication-first multipart path, file limit (default 25 MiB), envelope allowance, streaming and existing file/page/metadata checks.
- This upload exemption is not based on a client-provided Content-Type or arbitrary path prefix. Framing and content-encoding checks remain applicable. It does not introduce a new upload deadline.
- Request body compression other than identity is rejected; compression inside an uploaded PDF is unrelated.

### 4.2 ASGI and body counting

ASGI provides a scope (request metadata), receive events and send events. The HTTP server is responsible for wire framing; the middleware receives decoded HTTP request events. The guard checks available framing headers; rejects an oversized declared Content-Length before reading the body; counts real bytes across all http.request events; enforces one total receive deadline; checks declared length consistency; and replays the bounded body for downstream processing. Client disconnect stops business processing. A chunk's size cannot bypass the total limit.

This is not a complete HTTP request-smuggling defense. Header/URL limits, raw framing, connection limits, upload deadlines, aggregate memory budgets and ingress protection need separate deployment controls. Ordinary body buffering still consumes bounded memory per concurrent request. A body deadline is distinct from a model execution timeout, client timeout and gateway timeout.

### 4.3 Error contract

| Response | Meaning |
|---|---|
| 413 payload_too_large | Encoded body exceeds limit |
| 400 bad_request | Invalid available framing or body length mismatch |
| 415 unsupported_media_type | Unsupported request Content-Encoding |
| 408 | Body read deadline exceeded (existing central error mapping) |
| 503 service_unavailable | Invalid ordinary request-limit configuration |

The guard uses the existing sanitized error response, Cache-Control: no-store and HTTP request ID. Routing may not have occurred for early rejections; an unmatched route in access logs does not imply the request bypassed protection.

Live verification confirmed an oversized unauthenticated RAG request returned HTTP 413, API error/correlation checks passed and health returned HTTP 200.

## 5. Phase 38.3 — Browser security

### 5.1 CORS (Cross-Origin Resource Sharing)

An origin is scheme + hostname + port. Thus http://localhost:5173 and http://localhost:8000 are distinct. Browser JavaScript generally needs the server's CORS permission to read a cross-origin API response. For certain requests (including Authorization headers), the browser first sends an OPTIONS preflight with Origin, Access-Control-Request-Method and applicable requested headers.

- Allowed preflight: standard HTTP 200.
- Disallowed preflight: standard HTTP 400 (plain-text CORS response; not the business JSON contract).
- Requests without Origin work normally.
- An allowed origin is not an authenticated user. CORS is not authentication, authorization, CSRF protection, network ACL or general request blocking. Some cross-origin requests still reach the service, and native Flutter/curl are not governed by browser CORS.
- Cloud hosting does not remove the need for CORS when frontend/backend have different origins. If deployed behind one same-origin gateway, cross-origin configuration may not be needed for that portal.

We use Starlette's CORSMiddleware with exact allowed origins rather than implementing a second origin parser in the request path. Local defaults are http://localhost:5173 and http://127.0.0.1:5173; non-local defaults are empty. Port 5173 is a development assumption, not a committed frontend framework. HTTPS production UI origins must be configured explicitly. No wildcard, arbitrary patterns, URL paths or duplicate origins. Explicit bearer Authorization is permitted; ambient cross-origin credential mode is disabled.

Allowed methods: GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS. Allowed headers: Authorization, Content-Type, Accept (plus CORS safelisted headers handled by the middleware). Exposed response headers: X-Request-ID, X-Process-Time-Ms, Retry-After. Preflight cache duration defaults to 600 seconds.

### 5.2 Security headers

| Header | Purpose / selected policy |
|---|---|
| X-Content-Type-Options | nosniff discourages content-type guessing |
| X-Frame-Options | DENY prevents framing in supporting browsers |
| Referrer-Policy | no-referrer reduces outgoing referrer disclosure |
| Permissions-Policy | Disables camera, microphone and geolocation |
| Content-Security-Policy | Restricts ordinary API response document capabilities |
| Vary: Origin | Keeps origin-dependent cached responses distinct |
| Strict-Transport-Security | Optional HTTPS-only policy; disabled in local default |

Ordinary API CSP: default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'. Swagger/ReDoc/OAuth redirect HTML receives a narrower frame/base policy to preserve existing docs scripts. This is not a complete frontend CSP or XSS guarantee. Existing intentional CSP is preserved. HSTS is only emitted when enabled and the ASGI scheme is HTTPS; it does not provide encryption on its own. Configure trusted TLS termination/proxy forwarding before changing HSTS. Responses generated outside FastAPI need equivalent edge protection.

Live verification: allowed preflight 200, exposed headers/actual response PASS, untrusted preflight 400, Swagger HTML and security headers PASS, health/security headers PASS. An earlier 405 was corrected by restarting the server with the updated middleware.

## 6. Phase 38.4 — Load testing and performance measurement

### 6.1 Concepts

- **Load testing:** observe behavior under defined traffic.
- **Stress testing:** increase load beyond capacity to observe degradation/failure.
- **Soak testing:** sustain load to detect resource leaks or degradation over time.
- **Throughput:** completed requests per second (here, valid response count / measured stage wall seconds).
- **Concurrency:** number of in-flight operations, not unique users or requests per second.
- **Latency:** elapsed time for one operation. Client-observed latency includes transport and server work; X-Process-Time-Ms is server-side timing when available.
- **P50/P95/P99:** nearest-rank empirical latency percentiles. P95 is the smallest sample value at rank ceil(0.95 * N) after sorting. At N=30 or N=20, p99 equals the largest sample. Small samples cannot estimate stable tail latency.
- **Success criteria:** check status and response contract, not only whether a socket returned bytes.

Example: 30 valid requests in 0.05 seconds gives 600 valid requests/second for that short interval. It does not establish capacity for a sustained 600 requests/second.

### 6.2 Benchmark design

The HTTPX benchmark uses a bounded asynchronous worker pool. Each worker issues a new request after the previous one finishes (closed-loop workload). It tests loopback only, with proxies and redirects disabled; no credentials, provider calls or automatic retries in the default modes. A separate warmup/preflight is excluded from measurements. The ramp stops on a failed stage and persists a report with status counts, transport errors, all/valid latency distributions, server timing where available and aggregate throughput. No raw payload, answer or tokens are written by the benchmark itself; server logging follows existing configuration.

Maximum 20 in-flight requests, 100 requests per stage and five stages (500 measured requests; oversized mode capped at 150). Readiness check validates dependency health including DB, Redis, RAG resources and corpus. Oversized mode expects 413 with the error/request-ID contract; that rejection counts as a valid result. Liveness does not execute RAG. The health endpoints have different costs; their performance is not interchangeable.

### 6.3 Actual local benchmark results (2026-12-23 UTC report names)

**Liveness: 120/120 valid, no failed measured requests.**

| Concurrency | Valid | Valid req/s | P95 ms |
|---:|---:|---:|---:|
| 1 | 30/30 | 390.782 | 3.981 |
| 5 | 30/30 | 645.143 | 13.322 |
| 10 | 30/30 | 905.723 | 27.382 |
| 20 | 30/30 | 622.525 | 44.684 |

Report: data/evaluation/api_load/20261223_184458_5ecb42c1.json

**Readiness: 90/90 valid.**

| Concurrency | Valid | Valid req/s | P95 ms |
|---:|---:|---:|---:|
| 1 | 30/30 | 38.739 | 34.998 |
| 5 | 30/30 | 160.270 | 69.746 |
| 10 | 30/30 | 154.740 | 74.240 |

Report: data/evaluation/api_load/20261223_184527_bef587b9.json

**Oversized guard: 60/60 expected valid rejections.**

| Concurrency | Valid | Valid req/s | P95 ms |
|---:|---:|---:|---:|
| 1 | 20/20 | 463.027 | 3.211 |
| 5 | 20/20 | 500.143 | 17.431 |
| 10 | 20/20 | 653.100 | 28.974 |

Report: data/evaluation/api_load/20261223_184550_2a1ba955.json

**Total: 270/270 measured requests met their expected contracts (100%).** These include expected HTTP 413 rejections, not 270 successful business responses. Warmups and isolated Redis smoke calls are not in this total.

Interpretation:
- Liveness observed peak 905.723 valid req/s at concurrency 10, declining at 20 while latency increased. Contention or scheduling overhead is plausible, but the small test cannot isolate a bottleneck.
- Readiness has lower throughput because it executes dependency checks; its modest decrease from concurrency 5 to 10 is consistent with overhead or resource sharing. No DB pool saturation is proven.
- All oversized requests were rejected as intended. This is guard-path throughput, not upload or inference throughput.
- Hardware, Uvicorn worker count during these measurements, CPU/memory telemetry, repeated trial variance and individual P50/P99 results were not included in the supplied console output. Do not invent them.
- No model tokens were consumed by these modes. The 905.723 req/s observation must not be advertised as RAG throughput or 905 concurrent users.

### 6.4 When to conduct additional tests

Before production: measure cold/warm RAG, queue/lease waits, token use, DB pool metrics and error codes under bounded authorized traffic. Repeat runs with documented host resources, worker count and cache state. Use a representative corpus and qualified service objectives. A realistic workload mix and longer controlled duration are needed for scaling decisions. Do not change or bypass safety limits merely to improve headline throughput. Model-provider constraints and quotas differ from local API capacity.

## 7. File map

| Files | Responsibility |
|---|---|
| app/core/rate_limit_config.py | Validated cached rate settings |
| app/services/security/rate_limiter.py | Redis Lua, identity/key normalization, decision |
| app/api/rate_limits.py | HTTP integration and mapped rejection |
| app/core/request_limit_config.py | Body size and deadline settings |
| app/api/request_limits.py | ASGI body protection |
| app/core/web_security_config.py | Browser allowlist and header configuration |
| app/api/web_security.py | Standard CORS and response header wrapper |
| app/api/http_middleware.py | Existing HTTP context plus middleware registration |
| scripts/verify_rate_limiter.py | Live isolated Redis smoke (corrected TTL poll) |
| scripts/verify_request_limits.py | Live HTTP body/correlation smoke |
| scripts/verify_web_security.py | Live CORS/header smoke |
| scripts/benchmark_api_load.py | Bounded local concurrency benchmark |
| tests/test_rate_limit*.py | Quota behavior and route wiring |
| tests/test_request_limits.py | Body guard cases |
| tests/test_web_security.py | Browser policy/header cases |
| tests/test_api_load_benchmark.py | Benchmark bounds, statistics, contracts |

## 8. Configuration and reproducibility

Defaults work without modifying .env. Optional configuration (one entry per key; restart after changes):

```dotenv
RATE_LIMIT_ENABLED=true
RATE_LIMIT_RAG_REQUESTS=10
RATE_LIMIT_RAG_WINDOW_SECONDS=60
RATE_LIMIT_LOGIN_REQUESTS=10
RATE_LIMIT_LOGIN_WINDOW_SECONDS=60
RATE_LIMIT_REGISTER_REQUESTS=5
RATE_LIMIT_REGISTER_WINDOW_SECONDS=300
RATE_LIMIT_REFRESH_REQUESTS=30
RATE_LIMIT_REFRESH_WINDOW_SECONDS=60
REQUEST_LIMIT_MAX_BODY_BYTES=65536
REQUEST_LIMIT_BODY_TIMEOUT_SECONDS=10
WEB_SECURITY_ALLOWED_ORIGINS=["http://localhost:5173","http://127.0.0.1:5173"]
WEB_SECURITY_PREFLIGHT_MAX_AGE=600
WEB_SECURITY_HSTS_ENABLED=false
WEB_SECURITY_HSTS_MAX_AGE=31536000
```

Values above are local defaults/example overrides, not a production .env. Admin frontend deployment origins, TLS, proxy settings and payload logging require appropriate environment-specific choices. Do not log credentials or secrets. The existing ingestion upload settings are separate. Do not disable rate limiting except for explicitly isolated mock testing that requires it.

Run from project root (PowerShell):

```powershell
Set-Location -LiteralPath "$env:USERPROFILE\OneDrive\Desktop\Resume Project[RAG]\Backend\CyberShield_AI"
docker compose up -d postgres redis
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_rate_limit*.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_request_limits.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_web_security.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_api_load_benchmark.py" -v
.\.venv\Scripts\python.exe -m scripts.verify_rate_limiter
```

Start backend separately (direct local connection, no forwarded headers):

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --env-file .env --no-access-log --no-proxy-headers
```

Then:

```powershell
.\.venv\Scripts\python.exe -m scripts.verify_request_limits
.\.venv\Scripts\python.exe -m scripts.verify_web_security
.\.venv\Scripts\python.exe -m scripts.benchmark_api_load --mode live
.\.venv\Scripts\python.exe -m scripts.benchmark_api_load --mode ready --concurrency 1 5 10 --requests 30
.\.venv\Scripts\python.exe -m scripts.benchmark_api_load --mode oversized --concurrency 1 5 10 --requests 20
```

Optional if the previously installed Phase 35.9 benchmark exists: use scripts.benchmark_rag_api --mode rag --allow-inference --requests 2 --concurrency 2. This deliberately consumes provider quota if not cached; supply a fresh token through its hidden prompt and avoid sharing secrets. Not part of the reported measurements.

## 9. Completion criteria and remaining deployment work

| Check | Status |
|---|---|
| Redis quota atomicity, identity separation and expiry | Verified on user's live Redis |
| Request size and correlation contract | Verified over local HTTP |
| CORS preflight and security headers | Verified over local HTTP |
| 270 measured non-inference requests | All expected contracts passed |
| 14 rate-limit tests | User confirmed passed |
| 24 request-limit, 18 web security, 9 benchmark tests | Passed during bundle development in reconstructed/local test environment; full Windows rerun not separately confirmed |
| Production capacity, distributed API throughput, real browser portal integration, full project regression | Not established |

Phase 38 local functional milestone is complete based on the supplied results. Phase 39 will implement the Admin Web Portal using the existing auth, monitoring and ingestion APIs. Actual deployment, API gateway/load balancer, TLS and trusted proxy configuration, ingress limits, production payload logging/privacy review and sustained load tests remain future work. CORS is not the security boundary for admin operations; server-side authorization must remain enforced.

## 10. Interview preparation

**Why Redis instead of a Python dictionary?** Shared state across worker processes, inexpensive counter operations and expiry. It does not require persisting transient quota counters in PostgreSQL.

**Why Lua instead of GET and INCR separately?** The decision has to be coherent under concurrent requests. Execute read/check/update/expiry initialization as a single atomic script.

**Why can a fixed window burst?** A caller can use quota at the end of one window and again immediately after reset. Sliding or token-bucket approaches offer different smoothing trade-offs.

**What happens during a Redis outage?** Protected operations return a retryable 503 rather than bypassing quota; this favors abuse prevention over availability.

**429 versus 413?** 429 concerns number of attempts within a policy window; 413 concerns the size of one HTTP body.

**Why body limit before Pydantic?** Protect parsing/buffering and avoid business logic for basic oversized requests. Schema validation remains necessary.

**Does CORS secure an admin API?** No. Browser-origin access policy is distinct from bearer authentication and role-based authorization. A native app or HTTP client need not enforce browser CORS.

**What does p95 indicate?** In a measured sample, 95% of observations are at or below the nearest-rank p95. It describes tail latency more meaningfully than just the mean, but small samples have limited resolution.

**How many users does 905 req/s support?** Cannot infer this from a short liveness run. Users generate a workload mix at different rates, and RAG executes expensive operations not measured here.

**Why a load balancer later?** Distribute traffic across healthy instances, manage ingress/TLS and route to service pools. A shared Redis policy keeps the quota coherent across workers; deploying more instances does not remove provider limits or automatically increase RAG throughput.

## 11. References

- Redis fixed-window Lua atomicity: https://www.redis.io/learn/develop/java/spring/rate-limiting/fixed-window/reactive-lua
- Redis PTTL semantics: https://redis.io/docs/latest/commands/pttl/
- Redis INCR: https://redis.io/docs/latest/commands/incr/
- ASGI HTTP specification: https://asgi.readthedocs.io/en/stable/specs/www.html
- FastAPI CORS: https://fastapi.tiangolo.com/tutorial/cors/
- Starlette middleware: https://starlette.dev/middleware/
- OWASP HTTP security headers: https://cheatsheetseries.owasp.org/cheatsheets/HTTP_Headers_Cheat_Sheet.html

Project-specific facts come from the Phase 38 delivered implementation sources and provided terminal results; references explain the underlying technologies.
