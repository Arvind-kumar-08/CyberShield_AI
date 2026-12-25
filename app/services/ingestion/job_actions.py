"""Admin actions reuse the worker's queue and exact preview validation."""
import hashlib
import logging
from pathlib import Path

from app.services.ingestion.worker_repository import (
    read_job, item_from_row, ref_from_row, approve_review, WorkerStateError,
)
from app.services.ingestion.document_preparation import source_path, PreparationError

logger = logging.getLogger(__name__)
RETRYABLE = frozenset({"prepare_failed", "embedding_failed", "lease_attempts_exhausted"})
ERRORS = {
    "job_not_found": (404, "Ingestion job not found."),
    "job_state_changed": (409, "Job has changed. Refresh the job details and try again."),
    "review_not_available": (409, "This job is not awaiting a valid review."),
    "review_identity_mismatch": (409, "Run ID, chunk hash or reviewed pages do not match the current preview."),
    "retry_not_allowed": (409, "Only eligible failed, unpublished jobs can be retried."),
    "preview_unavailable": (409, "Stored source or preview failed integrity validation."),
    "ingestion_unavailable": (503, "Ingestion administration is temporarily unavailable."),
}

class ActionFailure(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code

def sql(query):
    from sqlalchemy import text
    return text(query)

def read_state(conn, job_id, *, lock=False):
    if lock:
        conn.execute(sql("SET LOCAL lock_timeout = '5s'"))
        conn.execute(sql("SET LOCAL statement_timeout = '10s'"))
        from app.services.ingestion.upload_service import INGESTION_LOCK
        conn.execute(sql("SELECT pg_advisory_xact_lock(:key)"), {"key": INGESTION_LOCK})
        # Lock job before version, matching worker lock order.
        conn.execute(sql("SELECT id FROM ingestion_jobs WHERE id=:id FOR UPDATE"), {"id":job_id})
    row = read_job(conn, job_id)
    if row is None:
        raise ActionFailure("job_not_found")
    stamp = conn.execute(sql("SELECT updated_at, lease_token FROM ingestion_jobs WHERE id=:id"),
                         {"id":job_id}).mappings().one()
    return dict(row) | dict(stamp)

def unleased(row):
    return (row["active"] and not row["is_current"] and not row["chunk_count"]
            and row["lease_token"] is None and row["lease_expires_at"] is None)

def review_state(row):
    ref = ref_from_row(row)
    if (not unleased(row) or row["job_status"] != "awaiting_review" or row["version_status"] != "pending"
            or not ref or not ref.gate_passed or ref.approved or not ref.omitted_pages):
        raise ActionFailure("review_not_available")
    return ref

def retry_state(row):
    ref = ref_from_row(row)
    if (not unleased(row) or row["job_status"] != "failed" or row["version_status"] != "failed"
            or row["error_code"] not in RETRYABLE or (ref and not ref.can_embed)):
        raise ActionFailure("retry_not_allowed")
    return ref

def guard_stamp(row, expected):
    if row["updated_at"] != expected:
        raise ActionFailure("job_state_changed")

def retry_transition(conn, row):
    from app.services.ingestion.job_repository import _version_transition
    retry_state(row)
    _version_transition(conn, row["version_id"], "failed", "pending")
    n = conn.execute(sql("""UPDATE ingestion_jobs SET status='queued',attempt_count=0,error_code=NULL,
        started_at=NULL,finished_at=NULL,updated_at=clock_timestamp()
        WHERE id=:id AND status='failed' AND lease_token IS NULL AND lease_expires_at IS NULL
        AND updated_at=:stamp"""), {"id":row["job_id"],"stamp":row["updated_at"]}).rowcount
    if n != 1:
        raise ActionFailure("job_state_changed")

def validated_preview(project, item, ref):
    from app.services.ingestion.preview_indexing import load_preview, IndexingError
    try:
        return load_preview(project,item,ref.run_id,ref.digest,ref.omitted_pages)
    except (IndexingError, PreparationError, OSError, ValueError, TypeError, KeyError) as exc:
        raise ActionFailure("preview_unavailable") from None

class JobActions:
    def __init__(self, engine, project):
        self.engine = engine
        self.project = Path(project).resolve()

    def snapshot(self, job_id):
        with self.engine.connect() as conn:
            conn.execute(sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            conn.execute(sql("SET LOCAL statement_timeout = '10s'"))
            return read_state(conn,job_id)

    def review(self, job_id):
        row = self.snapshot(job_id)
        ref = review_state(row)
        item = item_from_row(row)
        preview = validated_preview(self.project,item,ref)
        return dict(job_id=job_id,version_id=item.version_id,updated_at=row["updated_at"],
                    run_id=ref.run_id,chunks_sha256=ref.digest,omitted_pages=ref.omitted_pages,
                    page_count=item.page_count,accepted_chunks=len(preview.rows),quality_gate_passed=True)

    def source(self, job_id):
        row = self.snapshot(job_id)
        review_state(row)
        item = item_from_row(row)
        # Bound memory independently of configuration; verify bytes actually sent.
        if item.file_size_bytes > 100 * 1024 * 1024:
            raise ActionFailure("preview_unavailable")
        try:
            path = source_path(self.project,item)
            with path.open("rb") as f:
                data = f.read(item.file_size_bytes + 1)
            if len(data) != item.file_size_bytes or hashlib.sha256(data).hexdigest() != item.content_hash:
                raise PreparationError("source_integrity_mismatch")
        except (OSError,PreparationError):
            raise ActionFailure("preview_unavailable") from None
        return data

    def mutate(self, job_id, payload, actor_id, action):
        if action not in ("approve","retry"):
            raise ValueError("Invalid action")
        row = self.snapshot(job_id)
        guard_stamp(row,payload.expected_updated_at)
        ref = (review_state if action == "approve" else retry_state)(row)
        item = item_from_row(row)
        if action == "approve" and (payload.run_id != ref.run_id or payload.chunks_sha256 != ref.digest
                or tuple(payload.reviewed_pages) != ref.omitted_pages):
            raise ActionFailure("review_identity_mismatch")
        # No DB transaction held during artifact I/O.
        if ref:
            validated_preview(self.project,item,ref)
        else:
            try: source_path(self.project,item)
            except (PreparationError,OSError): raise ActionFailure("preview_unavailable") from None
        with self.engine.begin() as conn:
            current = read_state(conn,job_id,lock=True)
            guard_stamp(current,row["updated_at"])
            if current != row:
                raise ActionFailure("job_state_changed")
            if action == "approve":
                review_state(current)
                approve_review(conn,job_id,item,ref)
            else:
                retry_transition(conn,current)
            updated = read_state(conn,job_id)
            result = dict(job_id=job_id,version_id=item.version_id,status="queued",version_status="pending",
                          updated_at=updated["updated_at"],action=action)
        logger.info("ingestion_admin_action action=%s actor_id=%s job_id=%s version_id=%s",
                    action,actor_id,job_id,item.version_id)
        return result
