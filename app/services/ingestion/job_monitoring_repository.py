"""Pure read queries; never acquire leases or change job state."""
import re
from uuid import UUID

ERRORS = {
    "ingestion_job_not_found": (404, "Ingestion job not found."),
    "ingestion_monitoring_unavailable": (503, "Ingestion monitoring is temporarily unavailable."),
}


class MonitoringFailure(Exception):
    def __init__(self, code):
        if code not in ERRORS:
            raise ValueError("Unknown monitoring error")
        self.code = code
        super().__init__(code)


def _text(sql):
    from sqlalchemy import text
    return text(sql)


STATUSES = ("queued", "running", "awaiting_review", "succeeded", "failed")
FROM = """
    FROM ingestion_jobs j
    JOIN document_versions v ON v.id=j.version_id
    JOIN documents d ON d.id=v.document_id
    JOIN knowledge_sources s ON s.id=d.source_id
"""
FIELDS = """
    j.id, d.id AS document_id, d.title AS document_title, s.id AS source_id,
    s.name AS source_name, v.id AS version_id, v.version_number,
    v.status AS version_status, v.is_current, j.requested_by,
    j.status, j.attempt_count, j.error_code,
    j.created_at, j.updated_at, j.started_at, j.finished_at, j.lease_expires_at,
    j.preview_run_id, j.preview_chunks_sha256, j.preview_omitted_pages,
    j.preview_gate_passed, j.preview_approved_at,
    transaction_timestamp() AS observed_at
"""


def _where(*, status=None, document_id=None, version_id=None, source_id=None, lease_expired=None):
    clauses, params = [], {}
    for name, column, value in (
        ("status", "j.status", status), ("document_id", "d.id", document_id),
        ("version_id", "v.id", version_id), ("source_id", "s.id", source_id),
    ):
        if value is not None:
            clauses.append(f"{column}=:{name}")
            params[name] = value
    if lease_expired is not None:
        # False matches all nonexpired jobs, including those not running.
        clauses.append("(j.status='running' AND coalesce(j.lease_expires_at<=transaction_timestamp(),false))=:lease_expired")
        params["lease_expired"] = lease_expired
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), params


def _view(row):
    row = dict(row)
    preview = {k[8:]: row.pop(k) for k in list(row) if k.startswith("preview_")}
    row["preview"] = preview if preview["run_id"] is not None else None
    # A defensive redaction in case any legacy row has freeform error text.
    code = row["error_code"]
    if code is not None and not re.fullmatch(r"[a-z][a-z0-9_]{0,99}", code):
        row["error_code"] = "unclassified_failure"
    row["lease_expired"] = bool(row["status"] == "running" and row["lease_expires_at"] is not None
                                and row["lease_expires_at"] <= row["observed_at"])
    row["review_required"] = row["status"] == "awaiting_review"
    # This is wall time since the latest claim, NOT cumulative worker CPU time.
    # A queued/review job may retain an earlier started_at, so do not count waiting time.
    end = row["observed_at"] if row["status"] == "running" else (
        row["finished_at"] if row["status"] in ("succeeded", "failed") else None)
    start = row["started_at"]
    row["latest_attempt_elapsed_seconds"] = (
        max(0.0, (end - start).total_seconds()) if start is not None and end is not None else None
    )
    return row


def list_jobs(conn, *, status=None, document_id=None, version_id=None, source_id=None,
              lease_expired=None, limit=50, offset=0):
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 100000:
        raise ValueError("Invalid pagination")
    where, params = _where(status=status, document_id=document_id, version_id=version_id,
                           source_id=source_id, lease_expired=lease_expired)
    counts = conn.execute(_text("SELECT count(*) AS total, transaction_timestamp() AS observed_at"
                               + FROM + where), params).mappings().one()
    rows = conn.execute(_text("SELECT " + FIELDS + FROM + where
                              + " ORDER BY j.created_at DESC, j.id DESC LIMIT :limit OFFSET :offset"),
                        {**params, "limit": limit, "offset": offset}).mappings().all()
    return dict(items=[_view(r) for r in rows], total=counts["total"],
                limit=limit, offset=offset, observed_at=counts["observed_at"])


def get_job(conn, job_id: UUID):
    row = conn.execute(_text("SELECT " + FIELDS + FROM + " WHERE j.id=:job_id"),
                       {"job_id": job_id}).mappings().one_or_none()
    if row is None:
        raise MonitoringFailure("ingestion_job_not_found")
    return _view(row)


def summarize_jobs(conn, *, source_id=None, document_id=None):
    where, params = _where(source_id=source_id, document_id=document_id)
    # Status identifiers are server-owned constants; no user interpolation.
    counts = ", ".join(f"count(*) FILTER (WHERE j.status='{s}') AS {s}" for s in STATUSES)
    row = conn.execute(_text("SELECT count(*) AS total, " + counts
                             + ", count(*) FILTER (WHERE j.status='running' AND j.lease_expires_at<=transaction_timestamp()) AS expired_running"
                             + ", transaction_timestamp() AS observed_at" + FROM + where), params).mappings().one()
    return dict(total=row["total"], counts={s: row[s] for s in STATUSES},
                expired_running=row["expired_running"], observed_at=row["observed_at"])
