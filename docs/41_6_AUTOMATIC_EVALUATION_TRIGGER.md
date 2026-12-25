# Phase 41.6 — Transactional automatic evaluation trigger

## Objective
Create exactly one initial continuous evaluation job for every newly successfully indexed document version. The existing Phase 41.2 job queue and semantic evaluation methods are reused. No new evaluation framework, migrations, model calls or auto-publication.

## Transaction boundary
Both manual indexing and background ingestion call `preview_indexing.finalize(conn, lease, item, preview, rows)` inside a caller-owned `engine.begin()` block. The finalizer verifies its live lease, stores and validates chunks, changes the version to ready (not current), marks ingestion succeeded, then calls `evaluation.job_repository.enqueue(conn, item.version_id)`.

All database writes commit together. An enqueue failure must propagate so the caller rolls back the chunk insertion and both state transitions. Existing ingestion lease expiry/recovery handles uncertain finalization; this does not promise immediate recovery. Never catch the queue insert error and proceed with a partial commit.

## Concepts
- Atomicity: chunks, version status, ingestion status and evaluation job cannot become visible separately.
- Idempotency: (version_id, profile, run_key) is unique; continuous-v1/initial reuses the existing job.
- Transactional queue / outbox-like pattern: durable database work is scheduled without holding a database transaction during LLM calls.
- Separation of concerns: ingestion is responsible for indexing and scheduling; evaluation worker will claim and run jobs asynchronously. Queue creation alone is not an evaluation.
- Lease fencing: expired, missing or reassigned ingestion leases cannot finalize.
- Provenance: evaluation job references its version and, where present, succeeded ingestion job.
- Fail-safe: neither evaluation enqueue nor worker will implicitly publish a version.
- Backfill: already indexed documents are not automatically enqueued on install. Explicit CLI dry run and apply supports one version at a time; reruns are idempotent. Existing failed/canceled/completed initial jobs are not reset.

## Verification
Run `python -m unittest discover -s tests -p "test_evaluation_enqueue.py" -v` to verify the integration source contract. Run `python -m scripts.test_evaluation_enqueue_database` for real PostgreSQL/pgvector transactional coverage (Docker Compose, postgres admin role and app DB config required; creates and drops a unique temporary test database). No provider calls or real corpus changes.

Optional existing document:
`python -m scripts.enqueue_document_evaluation --version-id <UUID>`
then add `--apply` to commit. Repeat to confirm same job ID. This does not evaluate or change retrieval scope.

## Remaining work
Phase 41.7 must implement the evaluation worker, pin evaluation settings/dataset and scope, collect scoped + paired regression results, persist bounded summaries/artifacts, recover expired leases and respect deletion. Then expose results to the admin dashboard. Until there is a worker, jobs remain queued, and no automatic quality verdict is produced.
