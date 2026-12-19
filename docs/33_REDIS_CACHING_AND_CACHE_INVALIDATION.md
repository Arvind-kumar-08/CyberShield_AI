# Phase 33 — Redis Caching and Cache Invalidation

**Project:** CyberShield AI | **Completed:** 19 December 2026  
**Scope:** Local, fixed public-document RAG snapshot. All three cache layers implemented and live benchmark completed.

## 1. Objective

Reduce repeated-query latency, external API calls and model token consumption without changing the underlying retrieval/generation logic or losing citations. Build independently measurable caching layers, then verify each layer and their combined behaviour. This is a backend performance optimization, not a new retrieval-quality model.

### Existing pipeline

- Docling extraction, hybrid chunking and Gemini document embeddings already completed.
- PostgreSQL + pgvector stores 171 chunks from two staged document versions.
- Query embedding: `gemini-embedding-2`, 768 dimensions, input format `qa-v1`.
- Dense retrieval: 10 candidates; final 5 passages after optional reranking with Groq `openai/gpt-oss-20b`.
- Generation: Groq `openai/gpt-oss-120b` primary, Groq `openai/gpt-oss-20b` first fallback, Gemini `gemini-3.5-flash-lite` second fallback.
- Context construction, source mapping, citation validation, orchestration and evaluation already exist.

Phase 32 knowledge-base publication was deliberately skipped. This phase runs against the evaluation snapshot, not a published production knowledge base. The cache implementation is opt-in for public, non-sensitive queries.

## 2. What is caching?

A cache stores reusable results of expensive work in a faster storage layer. A cache **hit** means a matching, valid value exists; a **miss** means the application must compute the result. For CyberShield, remote model calls are more expensive in latency than looking up a small Redis value.

Redis is an in-memory data store supporting key/value access, expiration and other data structures. PostgreSQL remains the authoritative store for documents, versions, chunks and vectors. Redis is disposable optimization state: removing a cache entry must not delete the document or its original embedding.

### Cache-aside (lazy loading)

1. Construct a key describing the inputs to a stage.
2. Read Redis.
3. Validate the value if present.
4. If absent or malformed, execute the original stage.
5. Store an eligible result with an expiration.
6. Return the result.

Unlike write-through caching, the value is filled when requested, not every time the authoritative database changes. Cache-aside avoids precomputing all possible queries but requires a deliberate invalidation policy.

### Exact versus semantic caching

Exact caching reuses results when the relevant input identity matches. Semantic caching would retrieve a similar past question using an embedding threshold. Two similar questions may require different evidence, scope, time periods or advice; an incorrect semantic hit is especially dangerous for a cybersecurity assistant. We use exact, configuration-aware keys instead. Paraphrases are not guaranteed to hit.

## 3. Architecture

```mermaid
flowchart TD
    Q[Query] --> RC{Retrieval cache hit?}
    RC -->|Yes| VS[Verify DB snapshot and return ranked chunks]
    RC -->|No| EC{Embedding cache hit?}
    EC -->|Yes| EV[Validate cached vector]
    EC -->|No| GEM[Gemini query embedding]
    GEM --> EW[Write eligible vector to Redis]
    EV --> DB[PostgreSQL dense search]
    EW --> DB
    DB --> RR[Groq reranking if enabled]
    RR --> RW[Cache eligible final ranking]
    RW --> CTX[Build context and source mapping]
    VS --> CTX
    CTX --> AC{Answer cache hit?}
    AC -->|Yes| VAL[Validate cached citations]
    AC -->|No| LLM[LLM orchestrator and fallbacks]
    LLM --> CV[Validate generated response]
    CV --> AW[Cache eligible primary answer]
    AW --> RESP[Return response and fresh diagnostics]
    VAL --> RESP
```

The wrappers sit around existing service contracts rather than duplicating model calls or SQL. With all caches disabled, the original RAG path remains available for evaluation. With a retrieval hit, the embedding stage is bypassed; with an answer hit, generation is bypassed. Context is rebuilt on each request.

## 4. Redis infrastructure and lifecycle

Existing Docker Compose Redis service: `redis:7-alpine`. The local configuration maps host port 6380 to Redis port 6379. Shared client in `app/db/redis.py` uses `get_redis()` and `close_redis()` to manage resources.

Relevant local configuration (not credentials):

```dotenv
REDIS_URL=redis://127.0.0.1:6380/0
REDIS_KEY_PREFIX=cybershield:
CACHE_TTL=3600
```

The implementation uses a synchronous Redis client and offloads blocking work from the asynchronous event loop. Connection pooling reuses sockets; socket/connect and pool limits prevent unlimited waiting. Clients, worker adapters and the SQL engine are closed in their appropriate lifecycle order. The CLI initializes provider clients even on warm requests, so a hit does not eliminate Python startup or client initialization overhead.

| Layer | Default effective TTL | Key prefix |
|---|---:|---|
| Query embedding | 3600 s (1 hour) | `cybershield:cache:embedding:v1:` |
| Ranked retrieval | 900 s (15 min) | `cybershield:cache:retrieval:v1:` |
| Generated answer | 600 s (10 min) | `cybershield:cache:answer:v1:` |

The retrieval and answer TTLs are capped by 900 and 600 seconds respectively using the configured CACHE_TTL. The embedding cache uses CACHE_TTL. TTL is a lifetime, not a guarantee a value stays resident: eviction, deletion or restart can remove it earlier. GET does not renew the TTL in these wrappers. SET with expiration attaches the expiry when writing; the cache does not rely on a separate EXPIRE step.

## 5. Layer 1 — Query embedding cache

**File:** `app/services/cache/embedding_cache.py`  
**Wrapper:** `CachedQueryEmbedder`

An embedding maps the query to a numeric vector in the same space as the document embeddings. The query input for the model is formed as:

```text
task: question answering | query: <trimmed query>
```

The identity includes the model, dimension, input format and exact prepared query. A stable JSON encoding and SHA-256 digest are used to keep keys fixed-length and distinguish incompatible embedding spaces. Changing a model or dimension must not reuse an old vector.

The returned vector is checked for expected shape, finite values and normalized representation through the existing embedding validation logic. A malformed value becomes a miss. A valid hit avoids a Gemini query request, but SQL search and reranking still execute if retrieval is not cached.

The cached vector is **not** the persistent document embedding. Again, deleting the Redis entry never deletes pgvector data.

### Live embedding smoke test

`scripts.test_embedding_cache` used a dedicated test entry with TTL 120 seconds.

| Metric | Cold | Warm |
|---|---:|---:|
| Embedding latency | 923.218 ms | 4.341 ms |
| Hits/misses | 0/1 | 1/0 |

Vectors identical; dimension 768; 0 errors; **212.65x** speedup and **99.53%** latency reduction for this isolated embedding operation.

RAG integration smoke test (query: What is spear phishing?, reranking disabled):

| Metric | Cold | Warm |
|---|---:|---:|
| Retrieval | 1418.99 ms | 73.00 ms |
| Total pipeline | 2557.09 ms | 1026.17 ms |

Both requests abstained. This validates the cache path, not corpus coverage of spear phishing. The retrieval-stage speedup was 19.44x; whole pipeline speedup was 2.49x.

## 6. Layer 2 — Retrieval cache

**File:** `app/services/cache/retrieval_cache.py`  
**Wrapper:** `CachedRetriever`

A retrieval cache stores final ranked chunks and enough metadata to reconstruct a RetrievalResponse, not just the query vector. A valid hit therefore avoids query embedding, dense vector search and LLM reranking entirely.

### Key identity

- Exact request query.
- Sorted corpus version identifiers, source hashes and verified chunk counts.
- Corpus epoch.
- Embedding model, dimension and input format.
- Candidate count (10) and final top-k (5).
- Effective reranking flag and reranker model.
- Cache namespace/schema version.

Keys are hashes of canonical JSON (sorted object keys and consistent separators). This prevents the same query under two different model configurations or corpus snapshots from colliding by design.

### Value and validation

`CachedRanking` stores retrieval strategy, candidate count and final chunk objects. On hit, check the expected strategy, candidate bounds, number of returned chunks, unique chunk keys, rank consistency and non-empty content. Verify the database scope before returning the ranking: version status, active document/source, hash, count and embedding compatibility are checked by the staged retrieval validation.

No empty result or degraded dense fallback is cached. A valid live fallback can still be returned to the caller; not caching it avoids repeatedly serving a degraded ranking after the reranker recovers.

The returned request ID is fresh. The recorded strategy describes the origin of the ranking, while reranking_attempted and reranking_applied are false on a hit. Token usage for skipped reranking is zero. Do not replay the original request's latency or usage.

### Live integration smoke test

Query: How can students protect their privacy on social media?

| Metric | Cold retrieval | Warm retrieval |
|---|---:|---:|
| Retrieval latency | 3379.33 ms | 232.97 ms |
| Total pipeline | 4386.90 ms | 1435.93 ms |
| Reranker reported tokens | 3710 | 0 |
| Generator reported tokens | 3001 | 2979 |
| Combined reported tokens | 6711 | 2979 |

Both successful, five cited sources each. Retrieval 14.51x faster; whole pipeline 3.06x faster, 67.27% reduction. Reported text tokens reduced 55.61%. The generated answers differed because answer generation still executed. They were not independently semantically judged in this cache experiment.

## 7. Layer 3 — Answer cache

**File:** `app/services/cache/answer_cache.py`  
**Wrapper:** `CachedAnswerGenerator`

Answer caching reuses an eligible generated answer when the full generation identity is unchanged. It is not a simple question-to-answer dictionary.

### Key identity

The key includes exact query, scope, epoch, system/user prompt and prompt version, context JSON, ordered passages, source mapping, model routes and maximum output tokens. Canonical JSON plus SHA-256 is used. Request IDs, timings and diagnostics are excluded because those are request-specific, not stable semantic inputs.

Example: the same query with a different top-ranked passage can have a different [S1]. Reusing an answer without matching the citation mapping could cite the wrong document. Including actual context and source mappings prevents that form of aliasing.

### Eligibility

Cache only successful non-empty answers from the primary configured route with valid non-empty citations, matching prompt version, no error and no fallback. Do not cache abstentions, generation failures or fallback answers. On every hit, verify provider/model, prompt version, and citations against the current ContextBundle. Citation checking verifies reference integrity, not factual entailment of every claim.

The cache value contains only answer text, provider/model provenance, prompt version and citation IDs. Reconstruct a new GenerationResponse with the current request ID. Diagnostics set cache_hit true; attempts is empty; no new model tokens are claimed. The provider/model indicates the origin of the reused answer, not a fresh API call.

### Live integration smoke test (earlier in the day)

First run used an already-warm embedding, so it was partially warm, not a fully uncached baseline.

| Metric | Prime | Fully warm |
|---|---:|---:|
| Retrieval | 1677.99 ms | 162.01 ms |
| Context | 1.62 ms | 1.41 ms |
| Generation | 1100.15 ms | 6.32 ms |
| Total | 2779.98 ms | 169.91 ms |
| Reported reranking + generation tokens | 6741 | 0 |

Total 16.36x faster, 93.89% lower latency. Generation 174.07x faster. The answer and five cited sources were unchanged; request IDs differed. No provider generation attempts on the warm run.

## 8. Cache invalidation and consistency

Invalidation means making an old value no longer eligible for reuse. Expiry means automatic removal or inaccessibility when the TTL ends. They are related but different.

A versioned key implements logical invalidation: changing the identity causes a miss while the old entry can expire naturally. It avoids deleting unrelated keys.

| Change | Required handling |
|---|---|
| New embedding model, dimension or input format | New embedding key, new retrieval identity; rebuild persistent vectors as appropriate |
| New source version or verified chunk count | New retrieval/answer scope identity |
| Different candidate_k, final_top_k or reranker model | New retrieval identity |
| Changed prompt, passages, mapping, model routes or output budget | New answer identity |
| In-place change to snapshot content | Do not mutate the fixed snapshot; if unavoidable use a new epoch and revalidate/rebuild as needed |
| Cache serialization or unrepresented algorithm changes | Bump cache namespace version (or epoch for retrieval/answer) |

The `--cache-epoch` parameter affects retrieval and answer keys, not embedding keys. An epoch is a logical namespace and not a Redis deletion command. If changing the embedding algorithm without changing model/format identity, its own namespace version needs an update.

Current scope validation cannot detect every arbitrary in-place edit preserving source hash and chunk count; therefore immutable versions are essential. TTL is not sufficient by itself to guarantee correctness. A stronger production design would bind caches to immutable published corpus revisions and enforce authorization scope. The publication module is deferred for this project.

### Fail-open versus fail-closed

Redis read/write errors and malformed entries should not prevent normal computation: fall back to the original path and track errors. This is fail-open for an optional performance layer, not for authorization. Failed database scope checks must not return stale rankings; they fail closed. If the database is unavailable, a warm cache is not a substitute for source eligibility checks.

### Security and privacy

SHA-256 keys do not make queries anonymous: predictable inputs can be guessed, and cached payloads may contain sensitive source content. Only public non-sensitive questions are enabled in these local experiments. For a deployed service, use authenticated private Redis access, TLS when appropriate, restricted network binding, access control, bounded payloads and approved retention. Tenant/user authorization must be included in identity where answers are not globally shareable. Never rely on key hashing for authorization. Avoid flushing a shared Redis database to refresh one cache.

## 9. Integration and file map

```text
app/
  db/redis.py
  services/
    cache/
      embedding_cache.py
      retrieval_cache.py
      answer_cache.py
    retrieval/
      retrieval_schemas.py
      retrieval_orchestrator.py
    generation/
      generation_schemas.py
      llm_orchestrator.py
    rag/
      rag_pipeline.py
scripts/
  test_embedding_cache.py
  run_rag.py
  benchmark_rag_cache.py
data/evaluation/cache/benchmark_runs/
```

`run_rag.py` is the CLI composition point. Inject the embedding wrapper into the existing async adapter, retrieval wrapper around the retrieval orchestrator, answer wrapper around the generation orchestrator. The RAG pipeline still uses its original retrieval → context → generation contract. Retrieval and generation schemas expose cache hit and lookup metrics; each wrapper owns its hit/miss/error counters. No database schema changes were required for caching. Published mode is incompatible with the current retrieval and answer caches.

### Async considerations

Redis and PostgreSQL operations used here are synchronous. Blocking I/O must not block the asyncio event loop. Existing adapters execute blocking work in worker threads; cache wrappers use a shared helper for offloading. A timeout of an await does not forcibly terminate a running SQL/thread operation. Shielded tasks may complete after the caller times out, so cleanup must wait for outstanding worker operations before closing their clients. SQL sessions belong in the worker that uses them.

## 10. Reproducible commands (Windows CMD)

Run from the CyberShield_AI project root.

```cmd
docker compose ps
docker compose exec postgres pg_isready -U postgres -d cybershield_db
docker compose exec redis redis-cli ping
.venv\Scripts\python.exe -m scripts.test_embedding_cache
```

Uncached baseline:

```cmd
.venv\Scripts\python.exe -m scripts.run_rag --query "How can students protect their privacy on social media?" --retrieval-timeout 20 --save-trace
```

Enable all caches and run twice with the same epoch:

```cmd
.venv\Scripts\python.exe -m scripts.run_rag --query "How can students protect their privacy on social media?" --cache-embeddings --cache-retrieval --cache-answers --cache-epoch redis-retest-1 --retrieval-timeout 20
```

Inspect only application-specific keys (non-destructive):

```cmd
docker compose exec redis redis-cli --scan --pattern "cybershield:cache:*"
```

Use Redis TTL with an exact returned key to see remaining lifetime (positive seconds, -1 for no expiry, -2 for missing key). Use a fresh epoch to isolate retrieval/answer test state; do not FLUSHALL or FLUSHDB. The embedding key may still be warm.

Final benchmark:

```cmd
.venv\Scripts\python.exe -m scripts.benchmark_rag_cache --limit 1 --delay 45 --retrieval-timeout 20
.venv\Scripts\python.exe -m scripts.benchmark_rag_cache --limit 2 --delay 45 --retrieval-timeout 20
```

## 11. Benchmark methodology

Two public dev questions: social media privacy and cyberbullying response. Five modes for each question; sequential execution in separate CLI subprocesses. A unique epoch isolates the retrieval/answer entries for the benchmark. The prime run fills those entries; embedding entries can already exist from earlier work. Warm-all follows prime without a deliberate delay; the other stages follow configured delays. No held-out quality scoring or concurrent load test is performed.

| Mode | Embedding cache | Retrieval cache | Answer cache | Purpose |
|---|---|---|---|---|
| baseline | off | off | off | Uncached control |
| prime | on | on | on | Populate eligible entries |
| warm_all | on | on | on | Hit retrieval and answer |
| warm_retrieval | on | on | off | Isolate benefit of ranking reuse |
| warm_embedding | on | off | off | Isolate benefit of vector reuse |

The benchmark validates successful cited responses, primary route, expected cache state, no fallback, stable corpus scope and new request IDs. Warm retrieval must match the prime context; warm answer must match the prime answer and citations. Invalid rows are not silently included as successful zero-latency measurements.

Outputs:

```text
data/evaluation/cache/benchmark_runs/<run_id>/
  results.csv
  summary.json
  logs/
  traces/
```

CSV supports spreadsheet review; JSON contains per-mode aggregates and paired comparisons. Logs and traces retain diagnostic evidence. They may contain user queries and source text, so avoid distributing them indiscriminately.

## 12. Final observed results — 19 December 2026

Source: user-provided terminal outputs for successful runs below. Earlier failed runs are not part of these successful measurements.

### Single-question smoke benchmark

Run ID: `20261219_172723-cbda7b2a`. All 5 rows valid.

| Mode | Pipeline latency (ms) | Reported text tokens |
|---|---:|---:|
| baseline | 3273.490 | 6731 |
| prime | 3198.201 | 6747 |
| warm_all | 90.051 | 0 |
| warm_retrieval | 1595.464 | 2998 |
| warm_embedding | 2550.137 | 6722 |

Fully warm speedup 36.35x; 97.25% reduction. This is one observation, not the headline aggregate.

### Two-question benchmark (main comparison)

Run ID: `20261219_173022-b58a055f`. All 10 rows valid.

| Mode | Privacy (ms) | Bullying (ms) | Mean pipeline (ms) | Mean CLI wall (ms) | Total reported text tokens |
|---|---:|---:|---:|---:|---:|
| baseline | 2601.173 | 3407.884 | 3004.528 | 7454.405 | 12680 |
| prime | 1997.98 | 2830.39 | 2414.186 | 7548.993 | 12662 |
| warm_all | 273.790 | 144.501 | 209.146 | 6075.205 | 0 |
| warm_retrieval | 1289.300 | 1635.252 | 1462.276 | 6423.427 | 5681 |
| warm_embedding | 2366.827 | 2325.034 | 2345.931 | 7859.365 | 12684 |

Prime per-question values are rounded to two decimals as printed in the progress output. Mean values use the reported aggregate. One prime embedding hit and one miss occurred, so prime is not uniformly cold.

### Calculations

```text
Speedup = baseline latency / warm latency
Latency reduction (%) = (baseline latency - warm latency) / baseline latency * 100
Hit ratio = hits / (hits + misses), only when there were actual accesses
Reported token savings (%) = (baseline reported tokens - warm reported tokens) / baseline reported tokens * 100
```

| Comparison (ratio of mean latencies) | Speedup | Reduction |
|---|---:|---:|
| Baseline vs warm embedding | 1.28x | 21.92% |
| Baseline vs warm retrieval | 2.05x | 51.33% |
| Baseline vs warm all | **14.37x** | **93.04%** |

Privacy full-hit speedup 9.50x, 89.47% reduction; bullying 23.58x, 95.76%. Ratio of means is not the arithmetic mean of per-question speedups.

### Provider work and observed cache accesses

| Mode (2 questions) | Embedding provider steps | Dense search steps | Reranker attempts | Generation attempts | Emb hit/miss | Retrieval hit/miss | Answer hit/miss |
|---|---:|---:|---:|---:|---|---|---|
| baseline | 2 | 2 | 2 | 2 | — | — | — |
| prime | 1 | 2 | 2 | 2 | 1/1 | 0/2 | 0/2 |
| warm_all | 0 | 0 | 0 | 0 | — | 2/0 | 2/0 |
| warm_retrieval | 0 | 0 | 0 | 2 | — | 2/0 | — |
| warm_embedding | 0 | 2 | 2 | 2 | 2/0 | — | — |

A dash means no cache accesses (disabled or bypassed); the hit ratio is undefined, not zero. The benchmark hit ratios are deliberately warm scenarios, not an estimate of real traffic hit rates. Counts are logical steps/attempts, not a measurement of every underlying HTTP retry.

Warm retrieval saved 6999 of 12680 reported tokens (55.20%). Full caching saved all 12680 reported reranking/generation text tokens. Embedding-only tokens increased by four overall because the text models ran again and their generated usage varied. This is not evidence that embedding caching increases cost in general. Embedding provider token usage is not included in reported text-token sums. No monetary savings have been measured.

### Pipeline latency versus CLI wall time

Pipeline timing measures the RAG stages and their cache work. CLI wall timing includes process creation, imports, configuration, provider and database initialization, cleanup and trace writing. Fully warm mean CLI wall time was 6075.205 ms vs 7454.405 ms baseline: only **1.23x**, or **18.50%** reduction. Embedding-only wall time was higher than baseline in this run, even though its pipeline time decreased. Therefore 14.37x is a pipeline-stage speedup, not an observed API or command-line end-to-end speedup. A long-lived FastAPI worker can avoid repeated startup, but that benefit needs a separate benchmark.

## 13. Troubleshooting and lessons learned

Initial combined benchmarks (`20261219_163620-d1d97e45`, `20261219_163905-b0f3a53c`) failed in baseline mode. No later cache modes were measured for affected questions. Log inspection located the exception in the dense retrieval await inside RetrievalOrchestrator, not Redis or Groq reranking:

```text
asyncio.wait_for(...)
AsyncDenseSearchAdapter.search(...)
asyncio.shield(task)
CancelledError -> TimeoutError
```

The CLI and benchmark were updated to accept and forward `--retrieval-timeout 20`. The SQL statement timeout of 4000 ms remains separate. The async deadline covers waiting for the adapter, including potential connection acquisition and scope verification, not only the vector SQL statement. The subsequent baseline and all successful benchmark rows completed. The actual source of the earlier delay (e.g. connection acquisition, DB readiness or thread scheduling) is not established. Increasing the deadline is a mitigation, not a proven root-cause fix.

After earlier TTL expiry, the new epoch's first all-cache run recorded misses in all three layers and successful retrieval/answer writes. This demonstrates cold population; it does not establish why any specific previously existing key disappeared without its TTL/eviction logs.

If failures return, inspect service health, connection latency, pool acquisition, scope verification, SQL runtime and thread scheduling separately. Preserve exception logs; don't silently tune timeouts upward or count failed rows as zero latency. For the cache benchmark, wait for a successful uncached baseline before interpreting warm results.

## 14. Limitations and next production steps

- Only two repeated public dev questions, sequential execution; no large sample, p95/p99, throughput or concurrency results.
- Timing depends on laptop, network, database readiness and model provider load. Single-query 36.35x is not a general guarantee.
- Exact keys intentionally miss paraphrases. No semantic cache or distributed single-flight lock (cache stampede protection).
- Cache expiry is fixed, no sliding TTL. Eviction policy/memory sizing not benchmarked.
- Database scope check remains on retrieval hits. The cache is not a database availability fallback.
- Citation validation checks IDs and mapping, not complete factual correctness. Cache benchmark does not independently reassess faithfulness.
- No per-tenant auth or production publication integration. Do not enable answer/retrieval caches for sensitive user data without an access-aware policy.
- Provider clients are still initialized on warm CLI requests.
- Production observations should include latency histograms, key count and memory, eviction/expiry, hit ratios by layer, failures, avoided logical calls and actual provider billing data. Use representative mixed cold/warm traffic and concurrent workers.
- A single-flight solution can reduce duplicate work on simultaneous misses, but introduces lock expiry, error handling and distributed consistency concerns. Not implemented.
- Next phase: FastAPI endpoints, typed request/response schemas, dependency injection, lifespan-owned clients, error mapping, health checks, and API-level tests. Keep the evaluated RAG pipeline as a service; do not reimplement it inside route handlers.

## 15. Interview preparation

**Why Redis rather than an ordinary Python dictionary?** Redis can be shared between workers and processes, supports TTL and centralized cache management. A local dictionary is simpler but worker-local and disappears with the process.

**Why three cache layers?** A query vector is reusable independently of ranking. Ranking reuse additionally skips dense search and reranking. Answer reuse skips generation but needs matching evidence and prompt. Independent layers allow more conservative policies and measurable benefits.

**What happens on a retrieval hit?** Validate cached rank and source snapshot, then reconstruct a fresh response with unchanged ranked chunks and no new embedding/dense/reranker work. Context is still assembled.

**Why not cache every answer?** Failures, abstentions and temporary fallback output could remain after recovery or a change in knowledge. The module prefers eligible primary-model answers and validates citation identity on reuse.

**How do TTL and versioning differ?** TTL bounds retention time. Version/epoch identities isolate incompatible results immediately when the identity changes. Neither replaces correct source versioning.

**Why hash the cache keys?** Fixed-length deterministic identifiers and fewer raw inputs in key names. Hashing is not encryption or access control.

**How do you handle Redis failure?** Invalid or unavailable cache entries lead back to the existing computation; track failures. Scope verification failures are not bypassed.

**Why is cache hit ratio undefined for the embedding cache on a full hit?** Retrieval hit bypasses embedding cache access. Zero hits divided by zero accesses has no meaningful ratio.

**What is cache stampede?** Many concurrent requests miss the same key and perform duplicate expensive work. Possible mitigations include single-flight, short-lived bounded locks and TTL jitter; none were implemented in this phase.

**Why is 14.37x not the CLI speedup?** It is the ratio of mean internal RAG pipeline durations. Process startup and initialization remain outside that measurement; CLI wall speedup was 1.23x.

**What is the measurable result?** 10/10 valid rows in the two-question benchmark; mean pipeline 3004.528 ms down to 209.146 ms for fully warm exact requests; 93.04% lower pipeline latency and zero new reported reranking/generation tokens on those hits. This is a local microbenchmark, not a production SLA.

## 16. Completion checklist

- [x] Redis query embedding cache and smoke test.
- [x] Retrieval ranking cache and snapshot validation.
- [x] Citation-aware primary answer cache.
- [x] CLI opt-in flags, TTLs and epoch support.
- [x] Cold/warm integrated tests.
- [x] Single-question combined benchmark (5/5).
- [x] Two-question combined benchmark (10/10).
- [x] Document actual results, failure history and design limitations.
- [ ] Production publication integration (intentionally deferred).
- [ ] API integration and production-style load evaluation (future phase).

**Suggested resume bullet:** Implemented three-layer Redis caching for a citation-grounded RAG pipeline with version-aware invalidation and validated cache hits, reducing mean repeated-query pipeline latency by 93% (3.00 s to 209 ms) and avoiding all reported reranking/generation tokens on fully warm hits in a two-question local benchmark.
