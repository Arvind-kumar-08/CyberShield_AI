# Phase 41.7 — Background continuous evaluation worker

## Goal
A document indexed successfully in Phase 41.6 now has a durable queued evaluation job. This worker consumes that job and reuses the existing candidate generator, target-only RAG evaluator, paired frozen regression evaluator, and semantic judge. No new broker, model provider, or evaluator is introduced.

## Execution
1. Recover expired leases (only requested job if --job-id is supplied, otherwise the continuous-v1 profile).
2. Claim one available job with FOR UPDATE SKIP LOCKED, atomically increment attempts and receive a fresh token.
3. Validate the staged document, sample, frozen v2 dataset and fixed baseline/candidate corpus. Pin the stable input digest plus frozen dataset digest before provider calls. Pin selected question IDs, count, delay, generator/judge models, rewrite settings, generation settings digest and rail config digest.
4. Generate provisional candidates in memory. Run target-only evaluation, then baseline-vs-(baseline + target) regression. Defaults are 3 target questions, 3 regression pairs (9 RAG requests in total, plus reference generation and judges). Both paths use rails, reranking and no caches.
5. Validate scope, runtime configuration, report shape and no operational errors. Revalidate inputs before finishing. Persist one bounded report with its SHA-256 and summary in the same fenced transaction as the needs_review terminal state.
6. Never auto-publish, change document status, or modify serving scope.

## Concurrency and reliability
The heartbeat runs in a separate thread, extending the lease every one-third lease duration; evaluation case boundaries check the lease and stop signal. A stale/expired/deleted job cannot persist its results. Network calls are outside DB transactions. In-flight provider calls cannot be forcibly recalled; no next case proceeds after a detected lost lease. Transient failures retry with 60/120/240 second backoff (bounded), existing attempt budget defaults to 3; integrity failures fail closed. If final commit outcome is ambiguous, the fence prevents overwriting a terminal row, and expiration recovery handles remaining running leases. Incomplete attempts do not produce misleading terminal quality reports.

## Storage
One nullable JSONB report column in evaluation_jobs, limited to 64 KiB canonical serialization in application and 128 KiB text in PostgreSQL. Only metric reports, config, IDs, hashes and numeric usage; no questions, answers, prompts, raw source text or credentials. The new terminal report is transactionally stored with the SHA-256. Existing earlier terminal jobs may have NULL report. Cascading deletion removes the report and job together without requiring artifact cleanup. The bounded summary holds target-only quality scores; pipeline/judge latency covers measured target + regression executions; known token counters are candidate dataset generation and semantic judge only. The full report holds separate regression deltas and missing-usage counts. Failed/aborted provider attempts and RAG, reranking, rewriting and rail token usage are not included here. Existing live telemetry remains separate.

## Reproducibility boundaries
The fixed reviewed v2 baseline remains 171 chunks across two documents, not all newly indexed documents. Each new version is evaluated independently against that baseline plus itself. Automatic generated candidates are provisional: their content lives in memory, and the generated dataset hash is recorded on successful completion. Retries regenerate candidates rather than persisting raw evidence; stable source sample, frozen test labels, scopes and settings are pinned across attempts. Do not change evaluation settings for a queued retry. All operationally completed reports remain needs_review: no claim of human-verified labels or universal pass. Scope checks do not promise protection against arbitrary malicious direct DB edits to unsampled chunks.

## Run
Stop workers before upgrading. Install and run alembic upgrade head. Offline tests: python -m unittest discover -s tests -p "test_evaluation_worker.py" -v. Real DB synthetic transaction tests: python -m scripts.test_evaluation_worker_database. This creates a disposable Docker PostgreSQL database using the same admin workflow as Phase 41.6; no provider calls.

Run one existing queued job:
python -m scripts.run_evaluation_worker --once --job-id YOUR_JOB_UUID --allow-model-calls --delay 30

Continuous polling (only once smoke test is verified):
python -m scripts.run_evaluation_worker --allow-model-calls --delay 30

CTRL+C requests cooperative stop. Polling requires the local DB and configured model credentials. This phase does not add a Docker worker service; launch it in a separate terminal. The next phase exposes admin read APIs and report display.

## Concepts
Durable queues, lease fencing, heartbeat, at-least-once execution vs one terminal result, idempotency, exponential backoff, short SQL transactions, bounded JSONB reports, integrity hashes, immutable regression labels, cooperative cancellation, cascade cleanup, provider usage observability.
