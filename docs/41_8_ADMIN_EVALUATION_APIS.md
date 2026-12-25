# Phase 41.8 — Admin evaluation APIs

## Purpose
Expose continuous document evaluation job metadata and verified evaluation results to the admin portal. Reuse the existing PostgreSQL evaluation_jobs table and administrator authorization. No new migration, provider calls, task scheduling, or extra observability stack.

## Endpoints
All paths below are relative to /api/v1/admin/evaluation/jobs and require an administrator access token.

| Method | Path | Purpose |
|---|---|---|
| GET | (base path) | Paginated jobs with document/source/version metadata, status, attempt and compact summary |
| GET | /summary | Counts by status, expired running leases and stored report availability |
| GET | /{job_id} | One job with summary |
| GET | /{job_id}/report | Verified typed report including target metrics, paired regression and evaluation-model token counters |

List filters: status, document_id, version_id, source_id, profile, lease_expired. Pagination uses limit (1–100, default 50) and offset (0–100000, default 0). Ordering is newest created first with UUID as deterministic tiebreaker. Summary filters: document_id, version_id, source_id, profile. Both responses include observed_at; separate HTTP calls can see different snapshots during job processing. Individual reads use read-only repeatable-read transactions, with SQL parameters and bounded database statement/lock timeouts.

## Dashboard interpretation
- Job states: queued, running, needs_review, completed, failed, canceled. Expired running leases are surfaced as a flag; GET does not change state or reclaim work.
- needs_review means the worker produced a report, not that a human approved it or that the document is published.
- Job summary quality metrics describe target-only evaluation. Pipeline/judge timing summaries cover measured target and regression executions.
- Target evaluation uses provisional model-generated questions; semantic labels are not verified. Regression compares the same frozen questions against baseline and candidate corpora; candidate answerability is not verified.
- For charts use target.summary.metrics and regression.summary.semantic_deltas / retrieval_deltas. Include evaluated_questions or paired_questions. Null means not measured; do not display as zero.
- evaluation_model_usage counts only reported candidate-generation and semantic-judge usage, not all RAG or guardrail tokens. Missing counts are explicit. Do not interpret input+output as a verified complete provider total.
- Latencies in the report are milliseconds; latest_attempt_elapsed_seconds is in seconds. Individual job summaries are not a global average or a production traffic metric.

## Report safety and compatibility
Original bounded canonical report is SHA-256 checked against the persisted digest; job, version, attempt, frozen dataset and scope identity are verified. Baseline/candidate scope hashes are checked. Response is a typed projection of the original, not the original JSONB: unknown fields, raw inputs, question/answer contents, and lease tokens are never exposed. Scope maps become lists of version_id/source_sha256/chunk_count. stored_report_sha256 authenticates consistency with the stored report, not a digest of the response payload or a cryptographic signature. Legacy jobs lacking a stored report remain visible in list/detail. This phase does not approve, publish, retry, delete, or enqueue documents.

Errors: 401 not authenticated, 403 not admin, 422 invalid filter or ID, 404 evaluation_job_not_found or evaluation_report_not_found, 409 evaluation_report_not_ready, 503 evaluation_report_integrity_error or evaluation_monitoring_unavailable. Existing API error handling remains in place for auth/validation. Successful responses and route-specific errors use no-store.

## Verify
Run from the project root:
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_admin_evaluation.py" -v
.\.venv\Scripts\python.exe -m scripts.verify_evaluation_admin_database --job-id fbbbd448-ff1a-4c44-9f67-1593e54031dd
```
The smoke script is read-only and checks actual database report projection. The route unit tests use simulated authorization and database results. Restart FastAPI and use Swagger with a real administrator token to confirm all four routes; verify a regular user gets 403 and missing authentication gets 401. The evaluation worker can continue independently.
