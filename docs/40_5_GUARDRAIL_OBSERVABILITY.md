# Phase 40.5 — Guardrail observability

## Motivation
Guardrails can reject a request before it has a RAG trace. A dashboard based only on returned RAG results misses these requests. Extend the existing HTTP observation envelope; retain the same Loki/Alloy stack and RBAC.

## Data contract
Optional top-level `guardrails` contains input/output status, allowlisted reason, attempted flag, stage latency, known policy version and model. Rejection code/stage are recorded from GuardrailRejected before the route maps it to HTTP. Old records remain valid; absent observations are unknown, not allowed. Exceptions still propagate unchanged. The projection excludes prompts, candidates, classifier output and credentials; rejected payloads are not written by the existing payload mechanism.

## Admin API
- GET /api/v1/admin/monitoring/requests: each summary includes guardrails.
- GET /api/v1/admin/monitoring/requests/{http_request_id}: full metrics include guardrails.
- GET /api/v1/admin/monitoring/guardrails: observed/unobserved counts, rejection codes, input/output status counts, attempted check counts, latency percentiles and returned answer-cache hit revalidation.
- Optional timezone-aware start/end, default last hour; same bounded 1000-event scan and existing range-too-dense handling.
- Requires existing administrator dependency; no-store; no new database tables, services or dependencies.

## Usage and latency
A cached answer can skip generation but still require both guardrail evaluations. Guardrail attempted-check counts are not exact provider-call counts; the existing NeMo integration does not expose per-call tokens. Report unknown usage, never assume zero. Output guard latency is included in existing generation-stage time; do not add it again. Historical unobserved events and operational errors without diagnostics are not classified as passed. An output rejection has no normal RAG metrics, so this phase does not recover lost generation token usage for that request.

## Verification
Run `python -m unittest discover -s tests -p "test_guardrail_observability.py" -v`. Restart the API, enable existing OBSERVABILITY_ENABLED, query a benign cybersecurity question and a synthetic system-instruction extraction prompt as authenticated user, then read the two HTTP IDs and guardrail aggregate as an administrator. Expect 200 plus allowed/allowed, and 403 plus blocked/not_run. Allow delivery time for Alloy/Loki. Verify actual HTTP request IDs (not internal RAG IDs). No live deployment tests are bundled.
