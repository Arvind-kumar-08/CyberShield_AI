# Phase 39.4 — Query rewriting observability

## Architecture
Phase 39.3 adds rewrite diagnostics to every returned RAG result. The existing
HTTP observation middleware projects these diagnostics into the typed
`rag_http_completed` event. The existing JSONL writer, Alloy and Loki transport
the event; the existing admin RBAC and bounded Loki scan deliver it. There
are no new databases, services, model calls, metrics labels or public RAG
response fields. This change is additive within the version-1 event contract;
all API processes/readers must be restarted together before new logs appear.

## Admin API fields
- GET /api/v1/admin/monitoring/requests: each item has optional
  `query_rewriting`.
- GET /api/v1/admin/monitoring/requests/{http_request_id}: `rag.query_rewriting`.
- GET /api/v1/admin/monitoring/token-usage: `query_rewriting` and
  `buckets[].query_rewriting`. Existing generation and reranking values are
  unchanged and do not include rewriting. Keep these three stages separate
  when presenting token consumption. Embedding tokens remain unavailable.

Per request: status, allowlisted reason, attempted, latency_ms, model,
prompt_version, input_tokens, output_tokens, total_tokens. No original or
rewritten query, prompt, or provider exception is added to metrics logs.
Existing opt-in payload logging is unchanged.

## Rates and usage
Observed + unknown = returned RAG requests. Old events and malformed
optional metadata count as unknown. Requests rejected or failing before a
pipeline result are excluded; their count remains in the existing HTTP
coverage and requests_without_returned_metrics. Disabled + enabled = observed.
Enabled = skipped + kept + rewritten + fallback. Attempted includes
kept, rewritten, and attempted fallbacks; chain initialization fallback
may happen without an attempt.
- Skip rate = skipped / enabled.
- Attempted success rate = (kept + rewritten) / attempted.
- Fallback rate = fallback / enabled.
- Empty denominator = null, not 0%.
- Known usage sums provider-reported values; missing counts only include
  attempted rewrites. Provider-reported total is not reconstructed.
- Stage latency samples enabled requests; attempted stage latency excludes
  skips and non-attempted fallback. Both measure the existing rewriter stage,
  not pure provider network time, and exclude request resource initialization.
- Rewrite usage is current-request usage even when generation hits Redis.
- These are best-effort retained log metrics, not billing records or quality
  scores. A successful rewrite does not prove better retrieval. Existing
  Loki scan cap and window constraints apply.

## Install and verify
Stop Uvicorn. Use install_phase39_4.py --project <root>; installer patches
verified anchors and backs up originals. Run:
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_query_rewriting_observability.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_observability_metrics.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_monitoring_usage.py" -v
```
Existing .env: QUERY_REWRITE_MODE=conditional and OBSERVABILITY_ENABLED=true.
No additional payload flags necessary. Remove temporary PowerShell override.
Restart Uvicorn with --env-file .env and use an authenticated HTTP RAG
request (CLI run_rag does not emit HTTP observations). Copy X-Request-ID
from the response, not the RAG body ID.
```powershell
.\.venv\Scripts\python.exe -m scripts.verify_query_rewrite_observation --request-id <HTTP-ID>
```
For a clear question, add --expect-status skipped. For a fragment, either
kept or rewritten is valid; fallback means degraded rewrite, not a verified
model success. Admin Swagger can inspect /token-usage and request details.
Old logs retain null rewrite fields. Use a fresh time range for smoke test.
