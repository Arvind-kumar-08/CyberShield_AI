# CyberShield AI — Phase 37: Document Ingestion and Knowledge Base Management

**Documentation milestone:** 37.6  
**Implementation scope:** 37.1–37.5 (revised direct deletion)  
**Purpose:** Engineering reference, local operations guide, and AI Engineering / SDE Backend interview notes.

> This document describes the delivered implementation bundles and the observed local run outputs. It does not certify deployment readiness or that every automated integration test passed on the developer's Windows machine. Phase 37.5 direct deletion supersedes the earlier archive proposal. The original fixed RAG evaluation snapshot is intentionally unchanged.

---

## 1. Motivation and requirements

CyberShield AI originally served questions from a curated cybersecurity corpus. Documents went through extraction, chunking and embedding using manual scripts. The original corpus had two ready, non-current versions containing 171 embedded chunks (32 + 139).

Phase 37 adds a backend that an administrator can eventually use through a web portal:

- Create and inspect trusted publisher/source records.
- Upload a PDF with provenance metadata and queue durable processing.
- Execute slow extraction, OCR, chunking and embedding in a separate background process.
- Monitor jobs and version status; review omitted pages, approve valid previews, and retry eligible failures.
- List documents and version history.
- Delete eligible documents and empty sources directly.
- Preserve the original RAG evaluation corpus and its reproducible results.

**Out of scope:** frontend development, AWS hosting, distributed deployment, automatic publication of newly ingested versions, switching live retrieval to new documents, and restore/archive workflows. Ready ingestion is not the same as publication.

## 2. High-level architecture

```mermaid
flowchart TD
    A[Admin web portal - future] --> B[FastAPI admin routes]
    B --> C[Authentication and admin authorization]
    C --> D[Upload service]
    C --> R[Source, catalog, monitoring, review and delete services]
    D --> F[Private PDF files]
    D --> P[(PostgreSQL)]
    R --> P
    W[Separate ingestion worker] -->|Claim and renew job| P
    F --> W
    W --> E[Docling subprocess and OCR]
    E --> Q[Chunking and structural validation]
    Q --> V[Private preview artifacts]
    V --> H{Any omitted pages?}
    H -->|Yes| J[Awaiting review]
    J -->|Admin approval and requeue| W
    H -->|No| G[Gemini embedding provider]
    W -->|Approved preview reuse| G
    G --> T[Atomic fenced finalization]
    T --> P
    P --> S[Ready staged version]
    U[End-user RAG API] --> X[Fixed evaluation snapshot]
    X --> P
```

The diagram assumes preparation has passed the structural gate. Failed gates lead to failed jobs rather than the omitted-page approval flow.

### Component responsibilities

| Component | Responsibility |
|---|---|
| FastAPI API process | Authentication, upload validation, administrative requests, short database transactions and response contracts |
| PostgreSQL | Source/document/version metadata, durable job queue, status, leases and chunk records |
| pgvector | Stores numerical embeddings in the document chunk table; the existing retrieval layer queries the selected corpus |
| Private upload directory | Original generated-name PDFs |
| Docling environment | Native extraction, OCR, layout/table extraction and existing chunking |
| Ingestion worker | Claims jobs, coordinates subprocess, checks review identity, embeds and finalizes |
| Gemini embedding provider | Produces normalized 768-dimensional vectors using the existing configuration |
| Existing Redis caches | RAG cache layers from earlier phases; not used as ingestion queue or admin catalog cache |
| Existing Loki/Alloy monitoring | Observability from Phase 36; worker currently emits structured JSON to stdout, not a new dedicated Loki ingestion pipeline |

### Why a separate worker?

An HTTP upload request should not block for four minutes waiting for OCR and another minute for provider calls. A job queue separates **request acceptance** from **execution**. The API acknowledges the durable insert with HTTP 202, and the operator polls job state. The worker can run independently of Uvicorn and recover abandoned leases after a crash. PostgreSQL already exists in this project, so an additional broker such as Celery/Redis/RabbitMQ is unnecessary for the current single-worker scale.

## 3. Database design

```mermaid
erDiagram
    KNOWLEDGE_SOURCES ||--o{ DOCUMENTS : owns
    DOCUMENTS ||--o{ DOCUMENT_VERSIONS : has
    DOCUMENT_VERSIONS ||--o{ DOCUMENT_CHUNKS : contains
    DOCUMENT_VERSIONS ||--o| INGESTION_JOBS : processed_by
    USERS ||--o{ INGESTION_JOBS : requested_by
    DOCUMENT_CHUNKS ||--o{ CHUNK_CATEGORIES : labeled_by
    FRAUD_CATEGORIES ||--o{ CHUNK_CATEGORIES : classifies
```

### Entity separation and meanings

- **Knowledge source:** publisher or organization such as CERT-In or Ministry of Home Affairs. Its active flag controls availability for new uploads and is checked by ingestion.
- **Document:** a logical title/provenance record, owned by a source. Its active flag is distinct from the source flag.
- **Document version:** a particular immutable byte content, identified by SHA-256. Tracks version number, storage key, source URL, size, date, page count and lifecycle status.
- **Chunk:** extracted text with provenance/page range, metadata, embedding model, vector and generated lexical search vector.
- **Job:** one durable processing record per managed version, requested by an authenticated user. Original staged versions can have no job.
- **Knowledge base state:** existing revision metadata. Phase 37 ingestion does not increment the revision or change `is_current`.

Document-version uniqueness prevents duplicate version numbers or duplicate content for the same document. Upload also checks exact content across versions under the shared ingestion advisory lock. A partial unique index in the pre-existing schema restricts current versions to one per document.

### Ingestion job fields

| Field | Meaning |
|---|---|
| id, version_id, requested_by | Unique job, version FK (unique per job/version relationship), requester user FK |
| status | queued, running, awaiting_review, succeeded or failed |
| attempt_count | Attempts in the current processing cycle, reset at approval or explicit retry |
| error_code | Machine-readable failure reason; not a raw exception |
| created_at, updated_at | Creation and most recent state modification |
| started_at, finished_at | Timing of the latest attempt |
| lease_token, lease_expires_at | Random ownership token and server-clock expiration |
| preview_run_id, preview_chunks_sha256 | Exact preparation artifact identity |
| preview_omitted_pages, preview_gate_passed | Omitted page numbers and structural gate result |
| preview_approved_at | Time at which the exact preview's omitted pages were approved |

### Alembic migration chain

| Revision | Phase | Change |
|---|---|---|
| b35a0201c001 | 35 | Existing authentication migration prerequisite |
| b37a0201c001 | 37.2 | Creates ingestion_jobs and status/index/uniqueness/FK constraints |
| b37a0301c001 | 37.3.1 | Adds lease and attempt timing fields, consistency constraints and expiry index |
| b37a0304c001 | 37.3.4 | Adds preview identity, review approval, awaiting_review state and corresponding checks |

37.3.2, 37.3.3 and the 37.4–37.5 admin APIs do not add migrations. Apply migrations in order with the API and worker stopped. Avoid downgrading while jobs exist.

## 4. Phase 37.2 — PDF upload and durable queue

Endpoint: `POST /api/v1/admin/documents/upload` (admin only; multipart/form-data).

### Request contract

| Field | Required | Meaning |
|---|---|---|
| file | Yes | PDF file |
| source_id | Yes | Existing active source UUID |
| title | Yes | Document title |
| source_url | Yes | HTTP(S) provenance URL, any valid domain |
| language | No | Defaults to en |
| jurisdiction | No | Defaults to IN |
| publication_date | No | ISO date YYYY-MM-DD |

URLs are stored as metadata and are not fetched by the upload service. A bare `www.example.com` is not a complete HTTP(S) URL; use `https://example.com`. The user can select a real source UUID through the source list API instead of the placeholder UUID generated by Swagger. URL domain allowlisting to RBI is not required.

### Upload flow

1. Authenticate and authorize administrator before accepting ingestion.
2. Validate bounded multipart form, permitted extension/MIME, PDF header, generated server-side filename, maximum file size, structural probe, encryption and page limit.
3. Copy bytes while calculating SHA-256. Probe the file using a time-limited PyMuPDF subprocess.
4. Acquire the same transaction-level advisory lock used by the cooperating importer.
5. Verify active source; reject duplicate file bytes across document versions.
6. Find the matching logical document or insert a new one. Existing title/URL matches must have consistent metadata; a new distinct file for an existing document receives the next version number.
7. Insert pending version and queued ingestion job in one transaction.
8. Return HTTP 202 only after the database commits.

Example (illustrative values, not an actual upload response):

```json
{
  "document_id": "11111111-1111-4111-8111-111111111111",
  "version_id": "22222222-2222-4222-8222-222222222222",
  "job_id": "33333333-3333-4333-8333-333333333333",
  "status": "queued",
  "document_status": "pending",
  "version_number": 1,
  "content_hash": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "file_size_bytes": 2836686,
  "page_count": 39
}
```

### Important errors

| HTTP | Error code | Reason |
|---|---|---|
| 404 | knowledge_source_not_found | Source missing/inactive |
| 409 | duplicate_document_content | Same SHA-256 already recorded |
| 409 | document_metadata_conflict | Metadata inconsistent with existing document |
| 413 | upload_too_large | File or request exceeds limit |
| 415 | pdf_required | File extension/type not allowed |
| 422 | invalid_upload_form, invalid_pdf, encrypted_pdf, pdf_page_limit, pdf_validation_timeout | Form/content violates validation |
| 503 | ingestion_upload_busy, ingestion_upload_unavailable | Temporary processing/database problem |

### Storage and consistency

```text
data/knowledge_base/uploads/<generated-uuid-hex>.pdf
```

Relative server-generated storage keys prevent callers from controlling arbitrary file paths. Upload saves the file before the database transaction and removes it after known pre-commit failures. A lost commit acknowledgement or process crash can leave an orphan file; do not delete in an ambiguous transaction outcome. Local file operations and PostgreSQL commits are not one distributed atomic transaction.

Default limits: 25 MiB, 200 PDF pages, 15-second PDF probe timeout. Override in .env using INGESTION_MAX_UPLOAD_MIB, INGESTION_MAX_PDF_PAGES or INGESTION_PDF_PROBE_TIMEOUT_SECONDS. Validation is not malware scanning or OS-level sandboxing.

## 5. Phases 37.3.1–37.3.4 — Worker lifecycle

### 5.1 State machine

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running: claim
    running --> awaiting_review: gate passes but pages omitted
    awaiting_review --> queued: approve exact preview
    running --> queued: transient failure or lease expires within budget
    running --> failed: structural failure or exhausted budget
    running --> succeeded: fenced atomic chunk commit
    failed --> queued: eligible explicit admin retry
```

| Job status | Version status | Meaning |
|---|---|---|
| queued | pending | Waiting to be processed |
| running | processing | Claimed by a live lease owner |
| awaiting_review | pending | Exact preview needs omitted-page approval |
| succeeded | ready | Embeddings committed; not published |
| failed | failed | Terminal failure for current cycle |

### 5.2 Claiming, leases and recovery

A transaction claims a queued row using `FOR UPDATE OF j SKIP LOCKED`, allowing competing workers to skip locked jobs instead of claiming the same job. The claim simultaneously sets the version to processing, creates a fresh random lease token, increments attempt count and sets lease expiry using PostgreSQL server time.

The default lease is 120 seconds. The worker heartbeats every 30 seconds through separate short transactions. If its process exits, the lease eventually expires. Recovery requeues the job within the three-attempt budget or marks it failed. A stale worker holding a previous token cannot finalize a job after another worker claims it.

**Fencing:** checking the token and valid lease inside the final write transaction is essential. A heartbeat alone cannot prevent a paused worker from resuming after ownership changed. The finalizer locks the job first, then dependent version/document/source rows, verifies state and identity, and commits chunks and success together.

Do not hold a database transaction throughout OCR or Gemini requests. That would keep locks and connections occupied for minutes.

### 5.3 Document preparation (37.3.2)

A separate `.venv-docling` environment runs the existing extractor and chunker. This isolates dependency stacks and avoids forwarding provider/DB credentials to the subprocess. The child runs with bounded timeout (default 1,800 seconds), allowed environment variables, and default four threads. It is not an OS security sandbox.

Existing mixed mode uses native PDF extraction plus OCR (RapidOCR CPU where needed); scanned mode is available. Layout, tables and native text are processed by Docling. The existing BGE tokenizer limits chunks to 384 tokens. Each invocation writes a distinct run directory:

```text
data/knowledge_base/processing/<version-id>/<run-id>/
    extraction/<source-sha256>/<mode>/full/
        document.json
        document.md
        document.txt
        manifest.json
    chunking/
        chunks.jsonl
        rejected.jsonl
        chunking_report.json
    processing.log
    preparation_summary.json
```

Structural checks include source identity and page coverage, matching extraction/chunk report hashes, valid unique chunk indexes, nonempty content, page provenance within original PDF, token budget, rejected chunk consistency and unresolved table references. The summary includes exact chunks SHA-256, accepted/rejected chunk counts and omitted page numbers. No embeddings or state changes occur in the standalone read-only preview command.

Full extraction can succeed even when blank, logo-only or otherwise non-substantive pages produce no chunks. Omitted pages need human review, not blanket approval. If substantive content was lost, do not approve. A structural gate is not a semantic correctness, fact verification or source authenticity evaluation.

### 5.4 Exact preview approval and embedding (37.3.3)

The approved input is identified by version ID, preparation run ID, chunk bytes SHA-256 and exact omitted-page list. The indexer revalidates stored source hash and manifest/report consistency; altered artifacts fail closed. Embedding uses the validated exact bytes, not regenerated content.

Gemini embeddings are requested in batches (default 8, local provider limit 15 RPM), validated through the existing 768-dimensional normalized vector contract. All vectors are prepared before the final write. In the final transaction the worker verifies the lease and source/version identity, inserts chunks and checks their count, embedding dimension/model/format, preview digest and generated lexical vectors. The job becomes succeeded and its version ready; the version remains `is_current=false`.

If a provider failure occurs midway, prior successful provider batches may be called again on retry because there is no partial embedding checkpoint. The transaction prevents partially committed or duplicate chunks, but **provider calls are not exactly-once**. Finalization failures with ambiguous commit outcomes are recovered via lease expiry; inspect committed state before retry.

### 5.5 Continuous worker (37.3.4)

The worker repeatedly recovers expired leases, claims eligible queued work, prepares or reuses a valid stored preview, pauses if review is needed, and embeds/finalizes. A failed structural gate stops before embedding. Approval requeues the exact preview with a fresh attempt budget. A fully covered passing preview can proceed automatically. It does not automatically publish.

Default settings:

| Parameter | Value |
|---|---|
| Poll interval | 5 seconds |
| Extraction threads | 4 |
| Preparation timeout | 1800 seconds |
| Embedding batch size | 8 |
| Provider RPM limit | 15, process-local |
| Lease | 120 seconds |
| Heartbeat | 30 seconds |
| Attempts per cycle | 3 |

Start one worker for the current local deployment. The lease prevents duplicate persisted ownership, but provider quotas, disk budgets, and process resources are not coordinated across multiple worker processes.

## 6. Phase 37.4 — Admin API reference

All paths below use the prefix `/api/v1/admin`. Existing admin bearer authorization is required. The API process does not execute OCR or provider calls inline for approval or retry.

| Method | Path relative to prefix | Success | Purpose |
|---|---|---:|---|
| GET | /sources | 200 | Paginated sources and counts |
| GET | /sources/{source_id} | 200 | Source detail |
| POST | /sources | 201 | Create a source |
| PATCH | /sources/{source_id} | 200 | Update source metadata |
| POST | /documents/upload | 202 | Queue PDF |
| GET | /documents | 200 | Paginated document catalog |
| GET | /documents/{document_id} | 200 | Document detail |
| GET | /documents/{document_id}/versions | 200 | Version history |
| GET | /documents/{document_id}/versions/{version_id} | 200 | Version detail |
| GET | /ingestion/jobs | 200 | Paginated ingestion jobs |
| GET | /ingestion/jobs/summary | 200 | Counts by status and expired running jobs |
| GET | /ingestion/jobs/{job_id} | 200 | Job detail |
| GET | /ingestion/jobs/{job_id}/review | 200 | Validated exact review metadata |
| GET | /ingestion/jobs/{job_id}/review/source | 200 | Authorized original PDF download |
| POST | /ingestion/jobs/{job_id}/approve | 202 | Approve exact preview and queue job |
| POST | /ingestion/jobs/{job_id}/retry | 202 | Requeue eligible failed job |
| DELETE | /documents/{document_id} | 200 | Direct document deletion |
| DELETE | /sources/{source_id} | 200 | Direct deletion of empty source |

### 6.1 Source management (37.4.1)

POST fields: name, website_url, optional description and is_active (default true). PATCH allows metadata changes and nullable description. Case-insensitive duplicate source names are rejected. Source links must be valid HTTP(S) metadata URLs, but are not fetched. Populated source activation changes through PATCH are protected (409); empty source activation remains available as existing source metadata functionality, not as a deletion workflow.

Source list: search (case-insensitive name substring), is_active, limit 1–100 (50 default), offset 0–100000 (0 default), with total count and deterministic ordering.

### 6.2 Document catalog (37.4.2)

List filters: search by title substring, source_id, is_active and status of latest version, plus limit/offset. Latest version means greatest version_number; current version means explicitly published current version. They may differ. Latest version summary includes chunk counts, embedded count, job_id and job_status when available. Embedded counts mean non-null vectors, not necessarily compatible with current retrieval configuration.

The separate version history endpoint prevents embedding unbounded history inside a document response. Version detail exposes provenance data, not raw vectors, storage paths or extracted text. List and total count use the same read-only REPEATABLE READ snapshot. Parameterized SQL and stable ordering prevent common query/paging problems; large offset values can still be inefficient at scale.

### 6.3 Job monitoring (37.4.3)

Filters: status, document_id, version_id, source_id, lease_expired and limit/offset. Summary can filter source_id/document_id and returns counts for all five statuses. Expired running is a subset of running, not a sixth state. Reads never perform recovery or mutate job status.

latest_attempt_elapsed_seconds is wall-clock time for the latest attempt, not total CPU time or sum of all retries; queued/review may return null. The observation timestamp makes status comparisons explicit. Preview is null for jobs without saved previews. The service does not expose raw exception strings, secrets, lease tokens or filesystem paths. There is no durable stage percentage or attempt-history table.

### 6.4 Review and retry (37.4.4)

**Approve:** GET review, download the original PDF via the authorized source endpoint, inspect every listed omitted page. Use returned updated_at, run_id, chunks_sha256 and exact omitted pages in the approval payload.

Illustrative body (replace all values with the current review response):

```json
{
  "expected_updated_at": "2026-12-23T12:00:00Z",
  "run_id": "0123456789abcdef0123456789abcdef",
  "chunks_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "reviewed_pages": [2, 5]
}
```

Approval validates artifacts outside the write transaction, then takes the shared ingestion lock and job row lock, rechecks the exact persisted snapshot and queues the job. A stale update timestamp, different run/hash, incomplete page list, or invalid state returns 409. A successful 202 means queued, not already embedded.

**Retry:** POST body contains only expected_updated_at from job details. Eligible terminal errors are prepare_failed, embedding_failed and lease_attempts_exhausted, provided the job/version is consistent, unpublished, active, has no existing chunks or active lease, and any stored preview remains valid for embedding. Invalid preview and structural gate failures are not retryable through this endpoint. Valid approved previews are retained; explicit retry resets the cycle's attempt count, with no lifetime retry cap. Do not use repeated retries to hide structural loss.

Domain errors: job_not_found (404), job_state_changed, review_not_available, review_identity_mismatch, retry_not_allowed, preview_unavailable (409), ingestion_unavailable (503). Source PDF downloads are authorized, no-store and bounded (100 MiB configuration ceiling); implementation buffers the PDF rather than streams it.

## 7. Phase 37.5 — Direct deletion (final design)

The earlier archive proposal was explicitly rejected. The final implementation performs ordinary DELETE operations, without archive flags, restore endpoints or cascade query options.

### Document deletion

- Validate administrator identity and existence.
- Protect the serving snapshot, current/published versions and unmanaged legacy versions.
- Block queued, running, awaiting_review or inconsistent job/version states and outstanding leases.
- Acquire the shared advisory lock, lock managed jobs before parent records and read fresh state.
- Within one transaction, delete chunk-category associations, chunks (including their vectors), ingestion jobs, document versions and document record in foreign-key-safe order.
- On successful commit, remove private generated-name uploaded PDFs and version-specific processing artifacts on a best-effort basis. Shared storage keys or unsafe paths are not deleted.

The response is:

```json
{
  "message": "Document deleted.",
  "deleted": true,
  "cleanup_pending": 0
}
```

cleanup_pending counts failed/refused cleanup operations. A nonzero result does not undo the database commit. Crashes between commit and cleanup may leave orphan files. No automatic garbage collector is installed. Logs identify affected versions. Do not use direct SQL as a shortcut to remove protected data.

### Source deletion

A source may be deleted only when it has no documents. Delete eligible child documents first; source_has_documents (409) prevents accidental bulk destruction. An empty source can be deleted without modifying another source. A repeated DELETE returns 404; the resulting absence remains idempotent even though the response status differs.

Key errors: document_not_found/source_not_found (404), delete_snapshot_protected, delete_published_protected, delete_legacy_protected, delete_ingestion_in_progress, delete_inconsistent_state, source_has_documents, delete_dependency_conflict (409), delete_scope_unavailable/delete_unavailable (503).

### Why protect baseline documents?

The original serving scope is pinned to exact version UUIDs, hashes and chunk counts. Deleting any of them would make scope verification fail and could invalidate cached results or reproducibility. Newly ingested ready documents are not in this scope. The current design does not require changing or flushing Redis keys. Any future live corpus publication or removal needs coordinated scope and cache changes; it was deliberately deferred.

## 8. Security, reliability and operational boundaries

| Concept | Application in CyberShield |
|---|---|
| RBAC | Admin-only upload, catalog, review, retry and deletion; ordinary users cannot operate these APIs |
| Input validation | Typed UUIDs, schema constraints, metadata checks, bounded PDF and probe |
| Parameterized SQL | Bound values; server-owned SQL fragments and whitelisted identifiers |
| Transaction atomicity | Version/job creation and chunk finalization are atomic within PostgreSQL |
| Advisory lock | Coordinates cooperating upload/source/action/delete writers across API processes |
| Row lock / SKIP LOCKED | Serializes per-job ownership and avoids waiting on other claimed jobs |
| Lease and heartbeat | Recover abandoned work while allowing long extraction calls outside DB transaction |
| Fencing token | Prevents stale worker commit after ownership changes |
| Optimistic concurrency | expected_updated_at and exact preview identity prevent stale approval/retry |
| Fail closed | Unknown scope, altered preview or inconsistent state cannot be approved/deleted |
| Idempotency | No duplicate commit; deduplication by content hash; repeat DELETE leaves resource absent |
| Least privilege | Private files, admin routes, no credentials forwarded to Docling child |
| Auditability | Structured IDs and action logs; no new persistent audit-event table |
| Timeout | PDF probe, Docling operation, DB statement/lock waits; no unbounded DB transaction during provider calls |

Production considerations not implemented yet: TLS/reverse proxy limits, malware scanning and resource-isolated parsing, distributed provider quotas, upload/processing disk quotas, automatic orphan reconciliation, durable audit retention, backup/restore, rate limiting for review downloads, horizontal worker coordination, and dynamic publication/corpus version invalidation. The upload/Docling processes are not malware detectors. Use trusted PDF inputs and private directories; never expose raw upload or preview paths via a static file mount.

**Logging privacy:** Phase 36 RAG payload logging is separate from document ingestion. Ingestion logs are intended to record IDs/status/metrics rather than PDF text, credentials or raw exception details. Private processing logs may contain diagnostic paths and must remain access-controlled.

## 9. Code map

```text
app/
  api/routes/
    admin_documents.py              # upload
    admin_sources.py                # sources
    admin_document_catalog.py       # catalog/history
    admin_ingestion_jobs.py         # monitoring
    admin_ingestion_actions.py      # review/approval/retry
    admin_deletion.py               # final direct deletion
  schemas/
    document_upload.py
    knowledge_sources.py
    admin_document_catalog.py
    admin_ingestion_jobs.py
    admin_ingestion_actions.py
    admin_deletion.py
  models/ingestion_job.py
  services/
    ingestion/
      upload_config.py
      upload_storage.py
      upload_service.py
      upload_errors.py
      pdf_upload_probe.py
      job_repository.py
      document_preparation.py
      preview_indexing.py
      worker_repository.py
      background_worker.py
      job_monitoring_service.py
      job_monitoring_repository.py
      job_actions.py
    knowledge_base/
      source_service.py
      source_repository.py
      document_catalog_service.py
      document_catalog_repository.py
      deletion_service.py
      deletion_repository.py
scripts/
  preview_ingestion_document.py
  prepare_ingestion_document_child.py
  index_ingestion_preview.py
  run_ingestion_worker.py
  review_ingestion_job.py
  test_ingestion_job_lifecycle.py
  test_worker_review_database.py
  test_source_management_database.py
  test_document_catalog_database.py
  test_ingestion_monitoring_database.py
  test_ingestion_actions_database.py
  test_deletion_database.py
```

The routes with factory helpers also have corresponding *_factory.py files for dependency-injected testing. The existing API router includes all phase routers under /api/v1. The final direct-deletion installer replaces the earlier archive router registration if present; old archive files may remain dormant. Do not install the older archive bundle over the revised implementation.

## 10. Local runbook (Windows PowerShell)

Run from the CyberShield_AI project root. Ensure PostgreSQL/pgvector and Redis are running and .env is configured privately. Ensure main Python venv has python-multipart and pymupdf; keep Docling and its OCR/tokenizer dependencies in .venv-docling.

```powershell
docker compose up -d
.\.venv\Scripts\python.exe -m alembic current
.\.venv\Scripts\python.exe -m alembic heads
```

If needed, stop the API and worker before applying pending migrations:

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
```

Expected Phase 37 migration head is b37a0304c001, assuming no later migrations.

Start API in one terminal:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --env-file .env --no-access-log
```

Open http://127.0.0.1:8000/docs, login as admin and authorize using the access token (do not paste real tokens into documentation). Create/list source if needed, upload a distinct PDF, copy job_id. Start worker in separate terminal:

```powershell
.\.venv\Scripts\python.exe -m scripts.run_ingestion_worker --threads 4 --poll-seconds 5
```

For a controlled one-job run, instead of continuous mode:

```powershell
$job = "REPLACE_WITH_JOB_UUID"
.\.venv\Scripts\python.exe -m scripts.run_ingestion_worker --once --job-id $job
.\.venv\Scripts\python.exe -m scripts.review_ingestion_job --job-id $job
```

Review through the admin API or CLI (only if awaiting review). Before approving, open the source PDF and inspect omitted pages. After approval, restart the one-shot worker or let continuous worker process the job. For debugging preparation without writes, stop worker and use the original preview script against a fresh queued job. Do not run old manual indexing tools concurrently with the worker. Ctrl+C requests worker drain; abrupt termination may leave a lease until expiry.

## 11. Verification and observed evidence

### Unit test commands

Run these suites from the project root after installing the respective implementation bundles:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_document_upload*.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_ingestion_job_repository.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_document_preparation.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_preview_indexing.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_background_worker.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_admin_sources.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_admin_document_catalog.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_admin_ingestion_jobs.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_admin_ingestion_actions.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_admin_deletion.py" -v
```

Reported bundle checks include 7 lifecycle tests, 10 preparation tests, 14 worker tests, 21 catalog tests, 23 monitoring tests, 17 admin action tests and 25 revised deletion tests. These were authoring-environment checks (mock-based or isolated filesystem/route tests), not a claim that every PostgreSQL test ran locally. Earlier uploads and real worker flows were exercised on the user's machine.

### Database checks

Stop competing worker processes before running rollback-only job probes. The lifecycle and review scripts require a **fresh queued job**; never pass an already succeeded job. The later admin DB tests use existing reads or synthetic rows and roll back where applicable:

```powershell
.\.venv\Scripts\python.exe -m scripts.test_source_management_database
.\.venv\Scripts\python.exe -m scripts.test_document_catalog_database
.\.venv\Scripts\python.exe -m scripts.test_ingestion_monitoring_database
.\.venv\Scripts\python.exe -m scripts.test_ingestion_actions_database
.\.venv\Scripts\python.exe -m scripts.test_deletion_database
```

The deletion probe exercises actual schema and FK dependencies with synthetic documents/chunks, uses the existing snapshot and active admin, does not invoke file cleanup/providers and rolls back. The latest live PostgreSQL output for direct deletion has not been provided in the conversation. No actual document must be deleted merely for testing.

### Recorded real observations

| Observation | Result |
|---|---|
| Original staged corpus | Two versions; 32 + 139 = 171 embedded chunks |
| English BEAWARE upload | 39 pages, 2,836,686 bytes, queued |
| English BEAWARE preparation | 39 processed pages, 65 accepted chunks, 0 rejected; max 373/384 tokens |
| Omitted pages | 2, 5, 20, 27, 39; user reported they contained only RBI logos |
| Preparation runtime | 228.67 s extraction, 0.49 s chunking, 242.22 s total elapsed |
| Embedding / finalization | 65 inserted chunks, 768 dimensions, 34.99 s elapsed; ready, not published |
| Synthetic worker test | 8 accepted chunks, page 2 omitted, awaiting_review |
| Synthetic review completion | Job succeeded, version ready, chunk count 8, no live lease, is_current=false |

These are individual historical local runs, not throughput or latency benchmarks under load. Do not combine them into a claimed average or extrapolate to production capacity. New English BEAWARE plus original baseline had 236 embedded chunks at that point, but serving snapshot remained 171. The synthetic job was later separately observed; no claim about current DB row counts after deletion is made.

## 12. Engineering interview notes

**Q1. Why not perform extraction in POST upload?**  
It is slow, resource-intensive and failure-prone. Returning 202 after a durable database insert decouples HTTP lifecycle from long processing. The job survives API restart; separate worker controls execution and concurrency.

**Q2. Why PostgreSQL instead of Redis/Celery for our queue?**  
This is a small system with PostgreSQL already storing document versions. Job creation and version creation commit together. PostgreSQL row locking and leases provide a durable queue without extra infrastructure. For higher throughput, distributed quotas, task prioritization or independently scaling consumers, reassess a dedicated broker; it is not universally better.

**Q3. Difference between advisory lock and row lock?**  
An advisory lock is an application-coordinated mutex across related operations (e.g. prevent upload/version allocation and delete racing). It protects only cooperating code. Row locking protects specific selected database records within a transaction. Both automatically release at transaction end in this design.

**Q4. What does SKIP LOCKED solve?**  
Instead of waiting behind another worker's claimed row, a candidate transaction can choose another unlocked queued row. This improves concurrent claiming; it does not provide strict FIFO under contention or exactly-once execution.

**Q5. Why use a lease token and expiry?**  
Expiry gives abandoned work a recovery path. The token fences an old owner that resumes after the new owner claims the job. Both token and expiry are checked inside the final write transaction so the old owner cannot commit.

**Q6. How do you prevent duplicate ingestion?**  
Hash exact PDF bytes with SHA-256, reject duplicate content during upload under the shared lock, keep version uniqueness constraints, and atomically claim/finalize one managed version. A retry may repeat external provider calls but cannot intentionally commit duplicate vectors for the same version. Hash equality does not identify semantically similar documents with different bytes.

**Q7. Why distinguish document, version and job?**  
Document is the stable logical identity, version identifies immutable content and its retrieval state, job represents processing of that content. A new PDF can update a document without destroying the older version, and an ingestion failure does not mean every version of the document is failed.

**Q8. Why check omitted pages manually?**  
A document can contain logo-only or blank pages, but OCR can also miss important text. Structural validation cannot prove semantic fidelity. Reviewing actual pages before embedding makes the exceptional flow explicit. Binding approval to the artifact hash prevents quietly embedding different content.

**Q9. Why use an exact updated_at for approval?**  
The admin can be reviewing state from an earlier GET. Another admin or worker may change the job before POST. Checking the timestamp and full identity under the lock is optimistic concurrency control; stale decisions receive 409 instead of overwriting new state.

**Q10. What is atomic finalization?**  
All chunk inserts, validation checks and successful state transitions commit together. A failure rolls back database writes. The external provider request and local filesystem are not part of the same transaction, so we do not claim distributed atomicity.

**Q11. How do you handle deletion?**  
Use the final direct DELETE endpoint, validate all versions, lock consistently, delete dependent rows before parent rows in a transaction, and after commit clean owned files safely. A source with documents must be emptied first. No archive/restore module is needed. Protect serving snapshot because removing it would invalidate scope and benchmark integrity.

**Q12. What is the difference between ready and published?**  
Ready means fully embedded/indexed and available for a future publication decision. Published/current indicates explicit serving activation. Our API uses a fixed snapshot, so the newly ready version is not automatically visible to end-user questions. This is the deliberate limitation of the project.

**Q13. How does the system behave if the database commits but the response is lost?**  
An upload may have succeeded despite a timeout; repeating identical bytes gives a duplicate conflict rather than duplicating content. A repeated DELETE returns 404 if already removed. An ambiguous worker finalization is resolved by inspecting persisted state or recovering expired lease, not by blindly reinserting vectors.

**Q14. Could we claim fault tolerance at production scale?**  
We implemented crash-recoverable ownership, short transactions, integrity checks, retries and admin controls in a single-node development deployment. Distributed rate limits, isolated parsing, storage durability and observability/load tests still need work before claiming production readiness.

## 13. Final phase status / next milestone

| Phase | Deliverable |
|---|---|
| 37.1 | Ingestion architecture and requirements |
| 37.2 | PDF upload + persistent queue |
| 37.3.1 | Job lifecycle and leases |
| 37.3.2 | Docling preparation and validation |
| 37.3.3 | Preview embedding + fenced indexing |
| 37.3.4 | Separate background worker |
| 37.4.1 | Source management |
| 37.4.2 | Document catalog |
| 37.4.3 | Job monitoring |
| 37.4.4 | Review, approval and retry |
| 37.5 | Direct document and source deletion (revised) |
| 37.6 | This consolidated documentation |

The admin backend now has implemented ingestion management endpoints in addition to authentication and observability. Before deployment, verify the outstanding local database tests. The next planned work can focus on user-facing and admin interfaces, then deployment hardening; dynamic corpus activation remains a separate explicit product decision. No additional deletion or publication mechanism is introduced by this documentation.
