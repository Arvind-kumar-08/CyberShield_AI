# Module 41 — Continuous RAG evaluation
CyberShield AI | December 2026 | Implementation and validation guide

## 1. Objective

A static RAG benchmark measures a particular snapshot of a corpus and pipeline. A knowledge base changes as documents are ingested, so a new document can introduce useful facts, irrelevant retrieval candidates or contradictory evidence. Continuous evaluation automatically schedules quality checks for each newly indexed version. CyberShield uses its existing Gemini semantic judge and existing evaluation metrics, not a second evaluation framework. This is an asynchronous offline evaluation process, not evaluation of every end-user request.

The admin portal will display the results of these checks alongside, but separate from, request observability. Evaluation jobs use PostgreSQL; live telemetry uses the existing observability stack.

## 2. Architecture and phase responsibilities

```mermaid
flowchart TD
  A[Admin uploads PDF] --> B[Ingestion and approved preview]
  B --> C[Chunking and embeddings]
  C --> D[Atomic finalization and evaluation enqueue]
  D --> E[(PostgreSQL evaluation_jobs)]
  E --> F[Background evaluation worker]
  F --> G[Target-only evaluation]
  F --> H[Paired regression evaluation]
  G --> I[Validate and store bounded report]
  H --> I
  I --> E
  E --> J[Admin evaluation read APIs]
  J --> K[Future admin dashboard]
```

| Phase | Responsibility |
|---|---|
| 41.1 | Audit existing evaluator, corpus, jobs and integration points |
| 41.2 | Durable evaluation job queue and lease repository |
| 41.3 | Provisional, evidence-linked candidate questions |
| 41.4 | Evaluate a single new document scope |
| 41.5 | Baseline versus baseline-plus-target regression |
| 41.6 | Transactional trigger at ingestion finalization |
| 41.7 | Polling worker, retry, heartbeat, bounded report persistence |
| 41.8 | Admin-only read APIs |
| 41.9 | Offline contract tests and disposable PostgreSQL lifecycle verification |

## 3. Dataset design and evidence

The original frozen v2 benchmark contains six test questions; the earlier evaluation used a two-document corpus with 171 chunks. Frozen labels are not overwritten when documents arrive. Candidate questions for a new document are generated from sampled indexed passages using Gemini, then checked structurally against available evidence. A source hash, sample hash, dataset hash, version ID, embedding model and input format record evaluation identity.

Generated candidates are **provisional**, not human-verified ground truth. Structural validation is not semantic verification. A human may still need to inspect a question, its reference facts and the original PDF. Successful worker reports retain metrics, hashes and identifiers rather than full generated question/answer evidence. This limits report size and sensitive content, but prevents exact replay from the stored report alone.

## 4. Two evaluation scopes, one framework

**Target-only evaluation:** retrieve only from the newly indexed version. This tests whether the new document itself supports its generated questions. It is a diagnostic run, not a measurement of ordinary production queries.

**Regression evaluation:** use paired questions from the frozen benchmark, with the same evaluation policy, model routing and settings where possible. Compare the fixed baseline with the baseline plus the new document. This tests interference with the original retrieval/answer behavior. A model-route change is flagged and incompatible semantic pairs are excluded from semantic deltas. Status and retrieval comparisons are separately reported.

Defaults: 3 target questions and 3 regression pairs (6 baseline/candidate pipeline calls), for 9 RAG calls per job, plus candidate generation and applicable judge calls. The regression subset includes answerable and unanswerable cases; it is not the full six-question test set. The full paired test can be configured when capacity permits.

**Important boundary:** this is independent testing against the frozen baseline plus one candidate version, not a cumulative test against every newly ingested document. Existing serving scope remains the evaluation snapshot until deliberately changed. The module does not publish documents or modify the serving corpus. A former out-of-domain question becoming answerable after a new source is added may be valid; flag the label for review rather than automatically count it as a regression.

## 5. Metrics and interpretation

| Metric | Interpretation |
|---|---|
| Faithfulness | Fraction/score of claims supported by retrieved context under judge rubric |
| Answer relevance | How well the answer addresses the question |
| Answer completeness | How much expected reference content is covered |
| Citation correctness | Whether cited evidence supports associated claims |
| Citation coverage | Extent to which claims are backed by citations under the rubric |
| Context relevance | Relevant retrieved-context proportion under judge rubric |
| Retrieval hit rate | Fraction of measured questions with a gold-page hit |
| Page recall | Fraction of expected evidence pages present in retrieved chunks |
| MRR | Mean reciprocal rank of first evidence hit |
| Answerable success rate | Successful answer status among the stated denominator |
| Abstention | Separate outcome for insufficient evidence, not a semantic score |
| Operational errors | Provider/worker/pipeline failure, not a zero quality score |

Scores lie in [0,1] when measured. Null means unavailable, not zero. A mean without its evaluated-question count is misleading. Regression deltas are candidate minus baseline on comparable pairs; a positive delta for faithfulness generally indicates improvement. A negative latency delta indicates faster execution but latency is not a semantic score.

The LLM judge is not infallible; scores can vary with prompt, model or generated answer. Do not infer statistical significance or universal safety from three questions. Gold-page retrieval scores measure page overlap, not exact passage relevance. Automated scores assist manual review, rather than replace it.

## 6. Durable queue and database design

The evaluation_jobs table references document_versions (cascade delete) and ingestion_jobs (set null on deletion). Relevant job columns include profile, run_key, status, attempt_count, max_attempts, available_at, lease_token, lease_expires_at, input hashes, compact summary and report.

Unique identity: (version_id, profile, run_key). An initial job uses continuous-v1 / initial. Re-running the initial enqueue returns the same job, preventing duplicates. Newly indexed versions schedule a job automatically. Previously indexed versions require explicit backfill through the enqueue CLI, dry run by default.

Job lifecycle: queued -> running -> needs_review on an operationally complete run. Temporary failures may return to queued with backoff; exhausted or permanent failures may reach failed. The schema accommodates completed and canceled, but no review or cancellation endpoint is implemented here. A job in needs_review is not human-approved.

### Transactional scheduling
Successful ingestion finalization stores chunks, marks the version ready, marks ingestion succeeded and enqueues evaluation in one SQL transaction. On failure, the transaction rolls back; no partially indexed document is presented as ready. This is an outbox-like durable database queue, without adding a separate message broker.

### Claiming, ownership and retry
The worker uses row locks with FOR UPDATE SKIP LOCKED to claim available jobs. Attempt counts and lease tokens change at claim time. The lease is a time-bounded ownership indicator; a heartbeat renews it and a fencing check prevents an expired/reassigned worker from writing results. Recovery can requeue expired work. Retry backoff is exponential (60, 120, 240 seconds, bounded), subject to the attempt budget. Default max attempts is 3. Provider calls execute outside database transactions. A provider call already in flight may consume tokens even after a crash or lost lease. This is at-least-once processing with fenced terminal writes, not exactly-once provider billing.

The worker verifies pinned scope and runtime policy again before persisting results. Deleting a version cascades its job; stale worker completion is fenced. No destructive operations are exposed by the monitoring API.

## 7. Reports, integrity and observability

One bounded JSONB report per job (64 KiB canonical application limit; 128 KiB DB textual limit) is committed together with terminal state and report SHA-256. No raw question, answer, passage or prompt is intentionally included. The admin read path checks the stored report digest and identity before projecting known fields. This detects inconsistent/corrupted stored data; a hash is not a signature or protection against an attacker who can rewrite both report and hash. Lease tokens are not returned to clients.

Compact job summaries expose target-only quality; mean and p95 pipeline timing cover measured target and regression executions. Evaluation token usage is known input/output/reported total for candidate generation and semantic judges only. Missing usage is tracked. It excludes RAG generation, reranking, query rewrite, guardrail and embedding usage, and can omit failed attempts. Normal traffic remains monitored separately in Loki; do not use evaluation tokens as a total billing counter.

No passing threshold or automatic publication gate has been introduced. Successful operational reports are marked needs_review; a low score is not an execution error. New documents remain staged/ready.

## 8. Admin API contracts

Base: /api/v1/admin/evaluation/jobs (all routes use existing administrator authentication).

| Method | Path | Return |
|---|---|---|
| GET | base | Paginated list, target summary, review flag, metadata |
| GET | /summary | Status counts, reports available, expired running leases |
| GET | /{job_id} | Job metadata and summary |
| GET | /{job_id}/report | Verified typed target and regression reports |

List filters: status, document_id, version_id, source_id, profile, lease_expired. Pagination: limit 1–100, offset 0–100000. Summary supports document/version/source/profile filters. The list/count use a consistent snapshot within one endpoint; separate requests can see different state if work changes concurrently. Report projection exposes scope versions, metrics, per-case outcomes, configuration and usage counts without raw internal inputs. Auth failures are 401/403; invalid IDs/filter inputs 422; missing jobs/reports 404; queued/running report 409; corrupted report/database unavailable 503.

## 9. Running the system locally

From the existing project root in PowerShell. PostgreSQL and Redis stay in Docker Compose, FastAPI and workers remain separate local processes.

```powershell
docker compose up -d
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --env-file .env --no-access-log
```

In a separate terminal (provider calls incur usage):

```powershell
.\.venv\Scripts\python.exe -m scripts.run_ingestion_worker
.\.venv\Scripts\python.exe -m scripts.run_evaluation_worker --allow-model-calls --delay 60
```

Run the ingestion and evaluation workers in different terminals; each blocks while polling. To evaluate an already-indexed document, use enqueue_document_evaluation --version-id UUID for dry run, then add --apply to enqueue explicitly. The worker picks up queued work; never re-enqueue a completed initial job by editing the database manually. Stop workers using Ctrl+C. The module does not yet add a worker container or external scheduler.

## 10. Verification in Phase 41.9

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_evaluation_end_to_end.py" -v
.\.venv\Scripts\python.exe -m scripts.test_evaluation_lifecycle_database
.\.venv\Scripts\python.exe -m scripts.verify_evaluation_admin_database --job-id fbbbd448-ff1a-4c44-9f67-1593e54031dd
```

The first test is offline, covering worker report construction and projection, usage, corruption rejection, and pending job behavior. The second creates a unique disposable PostgreSQL database on local Docker port 55433, exercises the real ingestion finalizer, actual queue and actual worker persistence with synthetic model-stage results, then calls the admin route factory through ASGI with simulated authorization. It checks rollback, idempotency, report status, report hash round-trip, dashboard counts, usage reconciliation, no publication, corruption and cascade deletion. It drops only the created disposable database in finally. It does not upload a PDF or invoke any models. The fake baseline and scores are synthetic and are not benchmark evidence.

The third command reads the existing real job's report without modifying it. Separately use real admin JWT via Swagger and verify all four endpoints, 401 without credentials and 403 with normal user credentials. The synthetic ASGI test does not validate real authentication or external provider availability.

No new migration or runtime changes in Phase 41.9. Full production deployment, cumulative corpus regression, candidate human-review workflow and admin UI remain separate tasks.

## 11. Reported project measurements (historical, not synthetic)

English BEAWARE: indexed 65 chunks. In the user's actual worker run fbbbd448-ff1a-4c44-9f67-1593e54031dd, attempt 1 reached needs_review with 3 target cases evaluated and zero operational errors.
- Faithfulness, answer relevance, completeness, citation correctness: 1.0 each.
- Citation coverage: 0.75; context relevance: 0.3333.
- Hit rate, page recall, MRR and answerable success rate: 1.0 each.
- Mean measured pipeline: 6220.444 ms; p95: 9704.955 ms; mean judge: 4086.152 ms.
- Known evaluation-model input/output tokens: 16622 / 7236. Not a total per-user cost.

An earlier separate 3-pair regression experiment showed mean faithfulness +0.1428, citation coverage +0.1428 and context relevance +0.1 across two semantically comparable pairs, with unchanged statuses and retrieval metrics. One of the three pairs was unanswerable. These are limited-scope results from separate experiments; do not combine the earlier regression scores with the later worker report as if the same execution.

## 12. Interview preparation

- Why asynchronous evaluation? Ingestion and API request latency should not depend on repeated judge calls. A durable queue supports background work and retry.
- Why PostgreSQL first? The existing database can atomically finalize ingestion and enqueue work. A dedicated broker becomes valuable when throughput and independent scaling warrant it, not solely for a resume keyword.
- How avoid duplicate processing? Unique job identity plus claim locks and lease fencing. Duplicate provider attempts are still possible after failure.
- Why two scopes? Isolate new-document answerability, then detect interference with earlier evidence; both reuse the same metrics and judge.
- How measure quality responsibly? Pair comparisons, frozen labels, explicit sample sizes, unknown usage, separate operational errors and provisional labels.
- Why no automatic publication? A small and provisional dataset is not sufficient proof of readiness. Evaluation is a diagnostic stage, not a serving-scope update.
- How would this evolve? Expand human-reviewed datasets, store privacy-reviewed evidence for replay if needed, test cumulative corpus changes, define thresholds with review, deploy workers independently with monitored quotas and queue age, and expose the admin dashboard.
