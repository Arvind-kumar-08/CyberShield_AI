# Phase 41.2 — Evaluation job foundation

Adds evaluation_jobs, model registration and a caller-owned PostgreSQL repository. Parent migration b37a0304c001; new revision b41a0201c001. No new dependencies, providers, ingestion trigger, worker, live retrieval changes, or dashboard endpoints. Existing data is not automatically backfilled.

Identity: unique (version_id, profile, run_key); initial is the default run key. An intentional new run uses a different key, preserving prior attempts/results. The persisted max_attempts controls retry exhaustion. Claims use FOR UPDATE SKIP LOCKED, leases and clock_timestamp; heartbeat/final/retry require a live token; expired jobs recover with bounded backoff. A job may enter completed or needs_review after pinning immutable scope/dataset digests and persisting a report digest plus whitelisted numeric summary (null = unknown). Neither status guarantees quality. Review approval and artifact handling come later. No raw queries/answers are stored in the queue.

Deletion: evaluation jobs cascade when their target version is deleted; deleting the ingestion job clears the nullable provenance. A deleted/canceled job fences stale completion. This deliberately deletes target job summaries too, consistent with direct document deletion. Future worker must invalidate candidate scope jobs that include deleted non-target versions and handle external artifact staging/cleanup. No artifacts are produced in this phase.

Use engine.begin() around each repository operation, never around external inference. Later, call enqueue in the same transaction as successful ingestion finalization. It requires ready/published active version and a succeeded ingestion job if one exists; legacy ready versions without a job can be explicitly enqueued later.

## Installation
Stop API and ingestion worker. Run the provided installer from project root via the absolute project path. It prevalidates files and backs up model registry, refuses unrelated edits; it does not migrate. Check alembic heads should give b41a0201c001, then alembic upgrade head. Downgrade refuses nonempty evaluation_jobs.

## Verification
```powershell
.\.venv\Scripts\python.exe -m alembic heads
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic current
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_evaluation_job_contract.py" -v
.\.venv\Scripts\python.exe -m scripts.test_evaluation_job_database
```
Database test creates a randomly named isolated schema (requires CREATE schema privilege), runs the actual migration atop minimal synthetic prerequisite tables, checks concurrent claims, retry, expiry, cancellation, pinning, finish, and cascade deletion, then drops only that schema. No production documents or provider calls. Stop if the migration head does not match. The package was syntax-checked and pure Python tests run in the build workspace; PostgreSQL/SQLModel runtime verification is required on your Windows machine.
