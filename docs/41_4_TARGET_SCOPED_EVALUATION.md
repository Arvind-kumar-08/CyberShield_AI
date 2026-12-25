# Phase 41.4 — Document-scoped diagnostic

Phase 41.3 generates provisional questions from a particular indexed version. This
phase evaluates those questions against ONLY that version, not the public corpus
or the old frozen two-document snapshot. It uses the existing RAG service's
injected load_scope/verify_scope hooks; reranking and both NeMo guardrails stay on,
caches off; established query rewriting configuration is recorded. No publication
or modification of global scope, database, job state or frozen datasets.

## Workflow
One explicit model-authorized CLI run reads a source, generates a fresh in-memory
dataset, revalidates it through the Phase 41.3 contract, then answers questions
sequentially using the existing request-scoped RAG service. Each RAG execution
captures an in-memory trace. Exact scope, returned hashes, query, request IDs,
rewrite behavior and citation IDs are validated. Source sample fingerprint and
compatible chunk counts are checked before each case, before sending a successful
answer to the judge and after each case. The fingerprint covers selected text,
not all indexed content. Scope verification is fail-closed. No model call runs
while a database read transaction is open. No lease or artifact durability yet.

The established GeminiJudge and MetricCalculator score only returned successful
answers. Faithfulness, answer relevance, completeness, citation correctness,
citation coverage, and context relevance retain their previous definitions. An
abstention or guardrail rejection is not an ordinary answered question. Provider,
guardrail availability, RAG execution and judge failures are operational errors
and excluded from metric means. Report measured denominators, unknown page
metrics and delivery success over all attempted/decided cases. Page hit, recall,
and reciprocal rank reuse the prior page-evidence helper on chunk page ranges;
these are diagnostic overlap measures, not verified semantic retrieval relevance.

## Outputs and boundaries
Report status needs_review means execution ended without operational errors,
NOT a passed quality or safety gate. An incomplete report includes operational
errors. Trace/source mismatch aborts instead of returning a misleading report.
Questions/reference facts/answers/traces/judge raw responses stay in memory;
only IDs, digests, counts, metrics and configuration are printed. The CLI
suppresses logging; this does not change application-wide logging. As in
Phase 41.3, authorized corpus content and RAG context are transmitted to
configured external model providers. Use appropriate non-sensitive documents.

No framework replacement, no second semantic evaluator, no migrations, no
background job yet. This diagnostic regenerates new questions each invocation;
its hash is not comparable to an earlier separate preview. Worker and immutable
artifact integration, reviewed regression and candidate-corpus comparison are
forthcoming. Local smoke test only; existing RAG service local environment
guard stays in place. Rate limits remain possible. Use --count 1 first,
then --count 3 --delay 30 if quotas allow.
