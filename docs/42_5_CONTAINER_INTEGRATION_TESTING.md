# Phase 42.5 — Container integration testing

No new infrastructure or application change. Run from the project root with
the API container running on loopback port 8001. Use existing normal user and
admin accounts. The HTTP script logs in, checks RBAC and admin APIs, then logs
out only the new test sessions. It does not print credentials, tokens, answers
or payloads. The default mode does not call models; --allow-model-calls makes
one grounded query and polls Loki for its correlated event for up to 60 seconds.
Existing auth sessions, document records and corpus are not modified except
creation/revocation of test auth sessions and normal request telemetry.

    .\.venv\Scripts\python.exe -m scripts.verify_container_http
    docker compose run --rm --no-deps api python -m scripts.verify_rate_limiter
    .\.venv\Scripts\python.exe -m scripts.verify_container_http --allow-model-calls

Run live RAG separately after basic checks. A rate limit or provider failure
must be reported, not bypassed. If logging is disabled, enable it for the test.
A cache hit is not guaranteed: normal runtime cache settings apply.

Optional synthetic PDF ingestion:
    .\.venv\Scripts\python.exe -m scripts.create_container_smoke_pdf

Use Swagger as admin: upload this PDF to a separately labeled synthetic test
source (do not attribute it to an official source). Copy the returned job ID.
Ensure continuous workers are stopped to prevent racing a one-shot test.
Then explicitly run:
    docker compose run --rm --no-deps ingestion-worker python -m scripts.run_ingestion_worker --once --job-id <JOB_ID>

This may download public Docling assets, call the embedding provider and create
a staged document. Review omitted pages/approve through existing review API if
needed, and rerun the one-shot command for the same approved job. Inspect job
status using admin GET /api/v1/admin/ingestion/jobs/{job_id}. Locate the matching
evaluation job by version_id through /api/v1/admin/evaluation/jobs and explicitly
run only that job when ready:
    docker compose run --rm --no-deps evaluation-worker python -m scripts.run_evaluation_worker --once --job-id <EVALUATION_JOB_ID> --allow-model-calls --delay 60

Evaluation uses paid or quota-limited model calls. Verify report through GET
/api/v1/admin/evaluation/jobs/{job_id}/report. A needs_review result is valid
and must not be mislabeled approved. Uploaded documents are staged, not added
to the fixed serving snapshot. Do not publish or delete existing corpus for tests.

Restart persistence: stop only the API, start it again, repeat the health,
schema/corpus and read-only admin checks; verify the test document/job still
exists. Never use down -v. Worker logs are available with docker compose logs
for long-running services; one-shot job output is printed in the terminal.
