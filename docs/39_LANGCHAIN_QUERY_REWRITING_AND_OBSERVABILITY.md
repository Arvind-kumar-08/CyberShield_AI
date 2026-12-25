# CyberShield AI — Phase 39: LangChain Query Rewriting and Observability

**Checkpoint:** 24 December 2026 (IST)  
**Current phase:** 39.4 — implementation packaged; Windows/Loki verification not yet reported.  
**Next phase:** 39.5 — controlled comparative RAG evaluation, after completing 39.4 verification.

## 1. Project context and progress checkpoint

CyberShield AI is a cybersecurity-focused, citation-grounded RAG application designed to demonstrate AI engineering and backend development skills. The backend is built around FastAPI, PostgreSQL/pgvector, Redis, Gemini embeddings, Groq generation/reranking, provider fallback, and structured monitoring using Grafana Alloy and Loki. The planned clients are an admin web portal and an end-user Flutter application. AWS, load balancing and API gateway deployment are deferred to a later infrastructure phase.

Previously implemented capabilities include document preparation/ingestion, embedding indexing, RAG retrieval and generation, grounded citations/abstention, offline evaluation, Redis caching, authentication and admin authorization, admin monitoring APIs, document/source management, Redis rate limiting, request limits, CORS/security headers and local API load tests. These are prior milestones, not a fresh audit of the whole backend. The earlier publication workflow was not adopted as the live workflow; benchmark and smoke outputs still use an evaluation snapshot.

| Subphase | Work | Status at checkpoint |
|---|---|---|
| 39.1 | Rewriting concept and design | Completed |
| 39.2 | Standalone LangChain query rewriter | 14 Windows tests passed; three live smoke cases reported |
| 39.3 | RAG integration | Two live CLI requests returned success; six fixture tests passed; integrated trace rewrite field not yet shown by user |
| 39.4 | Rewriting telemetry, usage aggregation, admin API fields | Installer delivered; nine new and 96 existing tests passed in reconstructed environment; Windows install/test and live Loki receipt unconfirmed |
| 39.5 | Compare off/conditional/always | Pending; evaluator compatibility change required |
| 40 | NeMo Guardrails | Planned; not installed or integrated here |
| Later | Optional LangChain/RAGAS evaluation and hosting | Deferred; do not assume framework choice or deployment completed |

### Resume prompt

> Continue CyberShield AI from Phase 39.4 verification, then implement Phase 39.5 comparative query rewriting evaluation. Refer to 39_LANGCHAIN_QUERY_REWRITING_AND_OBSERVABILITY.md. Preserve existing RAG/cache/monitoring contracts and frozen dataset checks. Do not add NeMo until the rewrite comparison is complete.

If live verification is already completed by the developer when resuming, show the actual output and proceed directly to 39.5. Do not repeat completed modules.

## 2. Why query rewriting is needed

Retrieval depends on how the question is expressed. Embedding search compares a query representation to representations of indexed chunks; lexical search matches words; reranking estimates relevance among retrieved candidates. A short, conversational or imprecise question may not align well with the wording of a document.

Example:

- Original user question: `fake mails help`
- Effective retrieval query: `Help with fake emails` (observed model output)
- Potential benefit: better semantic alignment with document wording about fraudulent email. Actual benefit must be measured, not presumed.

Query rewriting is a retrieval-oriented preprocessing stage. It should preserve the user’s intent instead of inventing facts, expanding the request into unrelated topics, forcing a cybersecurity interpretation, or generating the final answer.

### Key distinctions

| Concept | Purpose |
|---|---|
| Query rewriting | Reformulate one query for retrieval |
| Query expansion | Add useful synonyms or related terms to the search representation |
| Multi-query retrieval | Search multiple query variants and combine results |
| HyDE | Generate a hypothetical document for retrieval representation |
| Reranking | Reorder retrieved candidate passages |
| Prompt construction | Assemble instructions, user question and evidence for generation |
| Guardrails | Enforce policy/validation boundaries; not equivalent to rewriting |
| Evaluation | Quantify retrieval/answer quality and operational cost |

Only single-query rewriting is implemented in this phase. The other techniques are concepts for comparison, not implemented features.

## 3. Architecture

```mermaid
flowchart TD
  U[Original user question] --> P{Rewrite policy}
  P -->|Off or skip| O[Original retrieval query]
  P -->|Candidate| L[LangChain prompt and Groq model]
  L --> V{Validate structured output}
  V -->|Accepted rewrite| E[Effective retrieval query]
  V -->|Keep or fallback| O
  E --> R[Embedding and retrieval / Redis caches]
  O --> R
  R --> K[Candidate reranking]
  K --> C[Context assembly]
  U --> C
  C --> G[LLM generation / answer cache]
  G --> S[Citation validation and public response]
  P --> D[Rewrite diagnostics]
  L --> D
  V --> D
  D --> M[Existing RAG metrics / Loki]
```

The existing RAG pipeline is not replaced by a LangChain RAG chain. LangChain is used for the isolated query transformation stage, which reduces migration risk and preserves existing retrieval, caching, citation validation, provider fallback and evaluation infrastructure.

## 4. LangChain concepts used

### 4.1 Prompt templates

`ChatPromptTemplate` separates the fixed system instruction from the untrusted query. The query is serialized as JSON data rather than concatenated into the system instruction. The prompt requests an action and query, preserves language, topic, exact identifiers, dates, numbers, negations and constraints, and forbids answering the question.

This separation helps organize inputs but is not a security boundary by itself.

### 4.2 LCEL (LangChain Expression Language)

LCEL composes compatible runnables with the pipe operator. In this project, the prompt feeds the bound ChatGroq model:

```python
prompt = ChatPromptTemplate.from_messages([
    ("system", SYSTEM_PROMPT),
    ("human", "{query_json}"),
])
chain = prompt | model.bind(response_format={"type": "json_object"})
response = await chain.ainvoke({
    "query_json": json.dumps({"query": query}, ensure_ascii=False)
})
```

This is an explanatory excerpt, not a replacement file. Pydantic validates the returned JSON separately. The composition is small and does not give the model database access, tools, agents or autonomous control over retrieval.

### 4.3 Async execution and timeout

The query rewriter invokes the chain asynchronously. With asyncio, waiting on the remote provider need not block the event loop. The call is bounded by an explicit outer timeout plus owned HTTPX client timeouts. No model retries are configured for rewriting; existing generation and reranking have separate policies. Cancellation is allowed to propagate, rather than being treated as a regular provider fallback.

### 4.4 Structured output and validation

The expected model output has two fields:

```json
{"action":"rewrite","query":"Help with fake emails"}
```

or:

```json
{"action":"keep","query":"OTP fraud prevention"}
```

The strict Pydantic schema rejects unexpected keys, empty or overlong queries, control characters and invalid actions. A keep decision must reproduce the original exactly. A conservative rule checks whether certain protected lexical terms remain in the proposed rewrite: uppercase acronyms, numeric identifiers, quoted spans and common negators.

These are deterministic format/lexical validations, not a proof of semantic equivalence. A semantically harmful rewrite can still pass. Prompt injection resistance and topic/safety enforcement require separate work.

### 4.5 Provider and configuration

| Environment variable | Default | Meaning |
|---|---|---|
| QUERY_REWRITE_MODE | off | off, conditional, always |
| QUERY_REWRITE_MODEL | openai/gpt-oss-20b | Groq rewrite model |
| QUERY_REWRITE_TIMEOUT_SECONDS | 5 | Outer timeout seconds, valid >0 and <=30 |
| QUERY_REWRITE_MAX_OUTPUT_TOKENS | 512 | Valid 128–2048 |
| GROQ_API_KEY | existing secret | Provider authentication |

Dependencies: `langchain-core`, `langchain-groq`; LangSmith comes transitively. The rewriter disables LangSmith tracing around its invocation; no LangSmith cloud monitoring was introduced. The query is still sent to Groq on attempted requests. Keep secrets and real private customer queries out of test data. Actual installed package versions must be recorded in the project's dependency management; the checkpoint does not invent them.

## 5. Rewrite policies and graceful degradation

| Mode | Semantics |
|---|---|
| off | Original question, no rewrite chain construction or model call |
| conditional | Cheap local heuristic skips clear questions, attempts fragments or selected conversational patterns |
| always | Model called for each valid question; model may still decide to keep original |

The conditional heuristic recognizes common interrogative prefixes plus a question mark, with special patterns for cues such as “fake mails” and “help me”. It is inexpensive but does not fully cover multilingual, Hinglish, ambiguous, or technically complex questions.

### Status values

- **disabled:** mode off.
- **skipped:** local heuristic decides no rewrite needed.
- **kept:** valid model decision to keep, or identical rewritten text.
- **rewritten:** accepted new retrieval query.
- **fallback:** missing chain, timeout, provider error, invalid output, keep mismatch or loss of protected lexical terms.

Fallback preserves availability by reverting to the original query. It does not imply the original question is safe or answerable. A chain initialization fallback may occur without a model call; an attempted timeout may have unknown token usage. A model-kept result still consumes model latency and tokens.

## 6. RAG pipeline integration and resource lifecycle

Files changed in 39.3:

- `app/services/rag/rag_pipeline.py`
- `app/services/rag/rag_schemas.py`
- `app/services/rag/rag_service.py`

The optional dependency `query_rewriter` is injected when constructing RAGPipeline. Both normal execution and trace execution use the same internal pipeline. The request-scoped resource stack owns the asynchronous and synchronous HTTPX clients for LangChain; it closes resources during cleanup. Off mode never opens rewrite model clients. Conditional mode can initialize clients even when the heuristic skips actual invocation, so total HTTP/wall time may have additional resource overhead not represented by rewrite-stage timing.

The retrieval request contains the effective query; its embedding, dense search and reranking operate on that text. The retrieved response remains unchanged for trace/cache use. A copied retrieval response has its query field restored to the original user question before ContextBuilder assembles the context. The generation prompt therefore answers the original intent using actual evidence. Existing citation validation continues unchanged.

Trace identities:
- `request.query`: original.
- `retrieval.query`: effective retrieval query.
- `context.query`: original.
- `response.query`: original.
- `response.diagnostics.query_rewriting`: safe status/timing/usage metadata.

**Compatibility issue:** existing semantic benchmark validation requires all four query fields to equal the dataset question. That assumption is correct for baseline (off), but not rewritten traces. Phase 39.5 must explicitly validate the effective query and retain strict original-query, trace provenance, dataset hash and corpus scope checks. Do not bypass validation wholesale.

Private evaluation traces record original and effective text, retrieved context and answer. They are not operational content-free metrics and should be handled accordingly.

## 7. Redis cache behavior

Existing embedding and retrieval identity already depends on the effective query; the answer cache uses generation prompt/original question and evidence identity. No key migration or new rewrite cache is introduced.

| Cache | Identity relevant to this phase |
|---|---|
| Embedding | Exact effective retrieval query and embedding configuration |
| Retrieval | Effective query plus corpus/configuration identity |
| Answer | Original question plus actual generation prompt/evidence and configuration |

Rewriting happens before retrieval caches. Even if the retrieval or answer cache hits, a rewrite model call can already have been made in the current request. Hence a cached answer does not imply zero rewrite tokens. For experimental comparisons disable caches consistently, or explicitly measure cold/warm behavior as separate conditions.

## 8. Observability (39.4)

```
RAG diagnostics
  -> capture_rag_metrics (allowlisted projection)
  -> existing HTTP request observation middleware
  -> typed HTTPRequestMetric / rag_http_completed
  -> bounded async queue, JSONL sink
  -> Grafana Alloy
  -> Loki
  -> existing admin-only monitoring APIs
  -> future admin web dashboard
```

No extra service, DB migration, model call for monitoring, metric label or new public RAG response field. The addition extends the version-1 event contract; restart all API readers/writers before emitting new fields. Older events are readable with null rewrite metadata. Malformed optional rewriting diagnostics are isolated instead of discarding the base observation. Telemetry is best effort, bounded and based on retained events, not a durable billing record.

### 8.1 Per request fields

```json
{
  "status": "rewritten",
  "reason": "validated_format",
  "attempted": true,
  "latency_ms": 1058.374,
  "model": "openai/gpt-oss-20b",
  "prompt_version": "rewrite-v1",
  "input_tokens": 249,
  "output_tokens": 258,
  "total_tokens": 507
}
```

Illustrative event projection using the reported standalone smoke values. An actual integrated Loki event has not yet been supplied.

Only recognized reasons are stored; unknown reason maps to other. Model name and usage fields are validated. Original/rewritten text, prompt, raw provider output and exception text are not added to metric events. Existing separate opt-in sanitized payload logging is unchanged. Logs without the field or invalid metadata count as unknown, not as zero or skipped.

### 8.2 Aggregate dashboard metrics

| Metric | Definition |
|---|---|
| Observed | Returned RAG requests with validated rewrite metadata |
| Unknown | Returned requests without valid rewrite metadata |
| Enabled | Observed excluding disabled |
| Attempted | Enabled requests with attempted=true |
| Skipped | Enabled requests with skipped status |
| Rewrite / kept / fallback | Counts by corresponding status |
| Successful attempts | Kept + rewritten; not retrieval quality |
| Skip rate | 100 × skipped / enabled |
| Attempt success rate | 100 × successful attempts / attempted |
| Fallback rate | 100 × fallback / enabled |
| Stage latency | Enabled request rewrite latency statistics |
| Attempted stage latency | Only attempted rewrites; includes local stage overhead |
| Known tokens | Sum provider-reported non-null input/output/total independently |
| Missing usage | Number of attempted requests missing respective usage field |

Zero denominator gives null. Do not fabricate provider totals from input/output, or treat unknown usage as known zero. Requests rejected or failing before a pipeline result have no rewrite metric; existing HTTP coverage still reports those outcomes. The latency stats use nearest-rank P50/P95/P99. These observations exclude provider/resource initialization overhead from the rewrite stage, and are not full HTTP response latency.

Example: 100 enabled observations, 65 skipped, 25 rewritten, 8 kept and 2 attempted fallbacks yield 35 attempted, 65% skip rate, 94.2857% attempt success rate and 2% fallback rate. This is hypothetical, not a measured CyberShield result.

### 8.3 Admin API contract

| Endpoint | New additive field |
|---|---|
| GET /api/v1/admin/monitoring/requests | items[].query_rewriting |
| GET /api/v1/admin/monitoring/requests/{http_request_id} | rag.query_rewriting |
| GET /api/v1/admin/monitoring/token-usage | query_rewriting, buckets[].query_rewriting |

Retain existing authorization, window restrictions, no-store headers, bounded Loki scan and error handling. Existing generation and reranking token counters remain separate from rewriting; embedding tokens remain unavailable. A later dashboard should present these three text-model stages separately and display unknown coverage clearly. Dashboard UI is not built by this phase.

### 8.4 Files delivered

```
app/services/query_rewriting/
  __init__.py
  query_rewriter.py
app/services/rag/
  rag_pipeline.py
  rag_schemas.py
  rag_service.py
app/services/observability/
  telemetry_schemas.py
  metrics.py
  monitoring_usage.py
app/schemas/
  monitoring.py
  monitoring_usage.py
scripts/
  test_query_rewriting.py
  verify_query_rewrite_observation.py
tests/
  test_query_rewriter.py
  test_query_rewriting_integration.py
  test_query_rewriting_observability.py
```

Installers for 39.2, 39.3 and 39.4 were delivered separately. The 39.4 installer patches known anchors, validates before writes, creates a temporary backup, and restores previously touched files on installation failure. It does not modify .env or Compose.

## 9. Actual test evidence through checkpoint

### 9.1 Standalone rewrite tests (user-reported Windows)

14 tests passed in 3.278 seconds.

| Input | Mode | Actual status | Effective query | Attempted | Latency (ms) | Input / output / total tokens |
|---|---|---|---|---|---:|---|
| What is phishing? | conditional | skipped | What is phishing? | no | 0.448 | null / null / null (no call) |
| fake mails help | conditional | rewritten | Help with fake emails | yes | 1058.374 | 249 / 258 / 507 |
| OTP fraud prevention | always | kept | OTP fraud prevention | yes | 999.792 | 249 / 116 / 365 |

The two attempted live calls together reported 872 total tokens. The skipped case reported null usage (no call); it did not require rewrite model tokens. These single requests demonstrate functional behavior, not a statistical performance estimate.

### 9.2 Integrated RAG smoke (user-reported Windows)

Both requests used the evaluation snapshot (two corpus versions in saved traces), reranking enabled, all caches disabled, generation on openai/gpt-oss-120b. The conditional mode was intended for these runs. The CLI did not print rewrite metadata, so status/effective query for each integrated request still needs trace verification.

| Question | RAG status | Retrieval ms | Context ms | Generation ms | Pipeline ms | Cited sources | Generation input/output |
|---|---|---:|---:|---:|---:|---:|---|
| fake mails help | success | 3146.76 | 4.58 | 880.31 | 4841.48 | 4 | 2812 / 278 |
| What is phishing? | success | 3575.97 | 0.65 | 611.73 | 4189.58 | 2 | 2423 / 152 |

First request: reranker initially returned 5 IDs when 10 were required, then recovered on the second validation attempt. This is an observed retry, not an execution failure. No generation fallback reported in either run. Extra pipeline latency must not be assumed to be exactly rewrite latency without reading diagnostics.

Trace filenames:
- `data/evaluation/rag/traces/trace_20261223_193103_135870.json`
- `data/evaluation/rag/traces/trace_20261223_193123_138652.json`

No semantic judge score or controlled quality comparison has yet been produced for these smoke runs.

### 9.3 Fixture verification (assistant-side reconstructed backend)

| Suite | Passing tests |
|---|---:|
| Query rewriting integration (39.3) | 6 |
| Query rewriting observability (39.4) | 9 |
| Existing observability metrics | 19 |
| Existing monitoring usage | 19 |
| Existing monitoring analytics | 25 |
| Existing HTTP observability | 13 |
| Existing monitoring reliability | 20 |

39.4: 105 total (9 new + 96 regression). The fixture was reconstructed from earlier delivered files, not the actual Windows checkout. Tests used local fixtures/mocks where appropriate. This is not proof of live Loki delivery or production readiness. The 39.4 installer was also verified for repeat installation.

## 10. Resume: exact Windows verification steps

From PowerShell, go to the project root:

```powershell
$project = "$env:USERPROFILE\OneDrive\Desktop\Resume Project[RAG]\Backend\CyberShield_AI"
Set-Location -LiteralPath $project
```

If 39.4 is not yet installed, download the delivered ZIP, stop Uvicorn, then:

```powershell
$zip = "$env:USERPROFILE\Downloads\CyberShield_Phase_39_4_Query_Rewriting_Observability.zip"
$stage = Join-Path $env:TEMP "CyberShield_39_4_$([guid]::NewGuid())"
Expand-Archive -LiteralPath $zip -DestinationPath $stage
& "$project\.venv\Scripts\python.exe" "$stage\install_phase39_4.py" --project "$project"
```

If installer reports an unexpected anchor, stop; do not bypass safeguards or overwrite unrelated local changes. Supply the affected existing source.

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_query_rewriting_integration.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_query_rewriting_observability.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_observability_metrics.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_monitoring_usage.py" -v
```

Confirm original/effective query in integrated trace:

```powershell
$t = Get-Content -Raw -LiteralPath "data\evaluation\rag\traces\trace_20261223_193103_135870.json" | ConvertFrom-Json
$t.request.query
$t.retrieval.query
$t.context.query
$t.response.diagnostics.query_rewriting | ConvertTo-Json -Depth 8
```

Local development .env settings (ensure one entry per variable):

```dotenv
QUERY_REWRITE_MODE=conditional
OBSERVABILITY_ENABLED=true
```

Code default remains off; set conditional for local smoke only until evaluation. No additional payload logging flag is needed for rewrite metrics. Remove the temporary process override left by the previous test if present:

```powershell
Remove-Item Env:QUERY_REWRITE_MODE -ErrorAction SilentlyContinue
docker compose up -d
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --env-file .env --no-access-log
```

Use authenticated Swagger at http://127.0.0.1:8000/docs to POST /api/v1/rag/ask with each synthetic question. Copy **HTTP X-Request-ID**, not the response's internal RAG request ID. In a second PowerShell at project root:

```powershell
.\.venv\Scripts\python.exe -m scripts.verify_query_rewrite_observation --request-id "<HTTP_REQUEST_ID>"
```

For the clear question append `--expect-status skipped`. For the fragment, kept or rewritten are valid model outcomes; fallback is degraded behavior and needs inspection. The expected script success message is `QUERY REWRITE LOKI DELIVERY VERIFIED`. Verify admin token-usage endpoint has the new aggregate fields and ordinary users still cannot access admin metrics. CLI run_rag is not an HTTP request and does not exercise this middleware.

## 11. Phase 39.5 plan — not yet implemented

Goal: show whether rewriting improves retrieval/answers enough to justify overhead.

1. Update existing semantic evaluator and benchmark runner to support explicit rewriting modes. Preserve original question equality for request/context/response and validate effective retrieval identity separately, including rewrite status and exact trace provenance. Maintain frozen dataset hash, corpus scope/version, and draft/held-out restrictions.
2. Use the same reviewed/frozen evaluation data and same retrieval/reranking/generation/configuration for paired comparisons. Ensure off/conditional/always are explicit in manifests; use dev data to tune, held-out data for final measurement. A particularly useful future dev subset contains realistic fragments and ambiguous questions with independently reviewed answers, not merely altered test questions optimized after seeing results.
3. Keep caches disabled for the main quality comparison; cache behavior can be a separate experiment. Keep original question as the judge input, and evidence as actually retrieved.
4. Measure retrieval relevance (e.g., evidence hit/recall@k or reciprocal rank if labels support them), answer faithfulness, completeness, citation correctness/coverage, relevance, abstention and execution errors.
5. Measure rewrite action distribution, fallback rate, end-to-end latency including p95, and known tokens by stage. Missing usage must be reported. Judge model/configuration should be fixed; a judge is an imperfect automated evaluator. Compare paired results and review failures manually.
6. Only choose default policy after comparing quality and cost. Do not use earlier off-mode results from a different corpus/configuration as a controlled baseline. Do not call Phase 39.5 complete until actual results exist.

Phase 40 follows: plan input/output guardrails, prompt injection handling, domain policy, safe abstention and telemetry/negative test suite. No NeMo dependency should be installed as part of this checkpoint. Reassess evaluation framework enhancements after those modules.

## 12. Interview preparation

**Why not rewrite every question?** A separate LLM invocation adds latency and token cost, and risks query drift. Conditional rewriting can avoid those calls for clear questions, but the policy must be evaluated.

**Why keep original and effective query separate?** The effective query optimizes search; the original expresses the user's question. Preserving both avoids changing generation intent and permits reproducible evaluation.

**Why use LangChain only for rewriting?** LCEL provides a small composable prompt/model abstraction without replacing tested production-oriented components.

**What if the rewrite provider fails?** The bounded stage returns a fallback with original text; retrieval can continue. Cancellation still propagates. Fallback is observable.

**How do you prevent invalid output?** Strict Pydantic validation, constrained output format, exact keep matching and protected lexical term checks. They do not guarantee semantic equivalence or safety.

**What is the impact of Redis?** Cached embeddings and rankings reuse the effective-query identity, while generation uses original/evidence identity. A rewrite may still run before a cache hit, and is counted independently.

**How are unknown tokens handled?** Retain nulls and count missing fields separately. Never treat an attempted failed provider invocation as necessarily free, or fabricate a total.

**Why Loki instead of storing every metric in PostgreSQL?** Existing JSONL/Alloy/Loki infrastructure handles operational logs; typed admin APIs reuse its retained event data. It avoids new transactional tables and services, but logs remain best effort and are not authoritative billing data.

**How do you establish effectiveness?** A fixed paired benchmark with same corpus, configuration, questions and metrics, comparing modes. Successful generation or valid JSON alone is not evidence of better retrieval.

## 13. Saved implementation artifacts

All three implementation archives were already delivered and saved in the project space:
- CyberShield_Phase_39_2_LangChain_Query_Rewriting.zip
- CyberShield_Phase_39_3_Query_Rewriting_Integration.zip
- CyberShield_Phase_39_4_Query_Rewriting_Observability.zip

This document is the consolidated study reference and resume checkpoint. The archives contain their subphase-specific documentation, as well as code and tests. The final comparative benchmark results will be added after 39.5 is executed.
