# Phase 39.3 — Optional query rewriting in the RAG pipeline

## Flow
The shared `RAGPipeline._execute` invokes an optional QueryRewriter before retrieval.
RetrievalRequest carries the effective query, including embedding and reranking.
The raw retrieval result stays unchanged for cache reuse and private evaluation
trace. A copy with the original query feeds ContextBuilder and generation. The
public answer contract exposes the original question. A Phase 39.2 timeout,
invalid result or missing chain uses the original query. Existing source
resolution remains unchanged. Generation cache sees the original question
and actual evidence. Existing cache keys already include the exact retrieval
query or exact generation prompt/evidence, so no key migration is required.
No rewrite result is cached in this phase. Do not use rewrite status or
model latency as a substitute for retrieval/answer latency.

## Lifecycle
The request-scoped resource stack owns the LangChain client when mode is
enabled. Off mode does not open model clients. Conditional mode can initialize
clients even when the heuristic skips an actual model call. This is simple
and compatible with current ownership but may add overhead; shared client
optimization can follow. Provider initialization errors yield a missing-chain
fallback. Invalid setting values are configuration errors. No provider
exception or raw query is emitted in the new diagnostic log. Total latency
includes rewriting; stage retrieval-only latency does not.

The diagnostic mapping `query_rewriting` includes status, reason, attempted,
latency, model, prompt version and known/unknown usage. Original and effective
query text is excluded from diagnostics. Private trace request and context
retain original; trace retrieval.query records effective. The existing
operational Loki structured analytics does not yet aggregate rewrite usage;
this is a subsequent subphase. Standard logger writes safe numeric metadata.

## Verification
Stop server during installation. First run standalone and pipeline tests.
Run with temporary environment override only in current PowerShell session:
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_query_rewriting_integration.py" -v
$env:QUERY_REWRITE_MODE = "conditional"
try {
    .\.venv\Scripts\python.exe -m scripts.run_rag --query "fake mails help" --retrieval-timeout 20 --save-trace --trace-output "data/evaluation/rag/traces/rewrite_smoke.json"
    $t = Get-Content -Raw -LiteralPath "$project\data\evaluation\rag\traces\rewrite_smoke.json" | ConvertFrom-Json
    $t.request.query
    $t.retrieval.query
    $t.context.query
    $t.response.diagnostics.query_rewriting | ConvertTo-Json -Depth 8
} finally {
    Remove-Item Env:QUERY_REWRITE_MODE -ErrorAction SilentlyContinue
}
```
If an existing environment override was set, save and restore it instead.
Use synthetic questions. Model calls may consume quota. Trace contains raw
query/context/answer; protect it. Test original mode separately with
QUERY_REWRITE_MODE=off. Public API behavior stays off by default. Do not
enable in production before quality/security evaluation.

## Compatibility boundary
Existing semantic benchmark validators require the retrieval query to equal
the original question. They are intentionally unchanged in 39.3. Keep
existing frozen benchmark runs in off mode; update trace validation and
benchmark manifests in the comparative evaluation subphase before using
rewritten traces in the full semantic evaluator. The private smoke can
inspect the effective query now. No claims of better retrieval yet.
