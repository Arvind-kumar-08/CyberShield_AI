"""Transactional queue primitives; no OCR, API calls, or chunk writes here.

Use each operation inside a short engine.begin() transaction. Always lock job
before version. The random lease token fences stale workers; future indexing
must lock and verify the lease in the same transaction as the chunk writes.
"""
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import text

MAX_ATTEMPTS = 3
DEFAULT_LEASE_SECONDS = 120

class LostLease(RuntimeError):
    pass

class QueueInvariantError(RuntimeError):
    pass

@dataclass(frozen=True)
class JobLease:
    job_id: UUID
    version_id: UUID
    lease_token: UUID
    attempt_count: int
    lease_expires_at: datetime
    storage_key: str
    content_hash: str
    page_count: int | None


def _limits(lease_seconds=DEFAULT_LEASE_SECONDS, max_attempts=MAX_ATTEMPTS):
    if type(lease_seconds) is not int or not 15 <= lease_seconds <= 3600:
        raise ValueError('Lease must be 15–3600 seconds')
    if type(max_attempts) is not int or not 1 <= max_attempts <= 10:
        raise ValueError('Maximum attempts must be 1–10')


def _version_transition(conn, version_id, previous, target):
    n = conn.execute(text('''UPDATE document_versions SET status=:target
        WHERE id=:version_id AND status=:previous AND is_current=false'''),
        {'version_id':version_id,'previous':previous,'target':target}).rowcount
    if n != 1:
        raise QueueInvariantError('Unexpected document version state; transaction must roll back')


def claim_next(conn, *, lease_seconds=DEFAULT_LEASE_SECONDS, max_attempts=MAX_ATTEMPTS,
               job_id: UUID | None = None) -> JobLease | None:
    _limits(lease_seconds,max_attempts)
    # Optional target is used for tests/diagnostics. Never interpolate user values.
    target = ' AND j.id=:job_id' if job_id is not None else ''
    row = conn.execute(text('''SELECT j.id AS job_id,j.version_id,v.storage_key,v.content_hash,v.page_count
        FROM ingestion_jobs j JOIN document_versions v ON v.id=j.version_id
        WHERE j.status='queued' AND j.attempt_count < :max_attempts
          AND v.status='pending' AND NOT v.is_current''' + target + '''
        ORDER BY j.created_at,j.id LIMIT 1 FOR UPDATE OF j SKIP LOCKED'''),
        {'max_attempts':max_attempts, 'job_id':job_id}).mappings().first()
    if row is None:
        return None
    _version_transition(conn,row['version_id'],'pending','processing')
    token=uuid4()
    updated=conn.execute(text('''UPDATE ingestion_jobs SET status='running',attempt_count=attempt_count+1,
        lease_token=:token,lease_expires_at=clock_timestamp()+make_interval(secs=>:seconds),
        started_at=clock_timestamp(),finished_at=NULL,error_code=NULL,updated_at=clock_timestamp()
        WHERE id=:id AND status='queued' RETURNING attempt_count,lease_expires_at'''),
        {'id':row['job_id'],'token':token,'seconds':lease_seconds}).mappings().one()
    return JobLease(row['job_id'],row['version_id'],token,updated['attempt_count'],updated['lease_expires_at'],
                    row['storage_key'],row['content_hash'],row['page_count'])


def require_live_lease(conn, lease: JobLease):
    """Lock owned job before any final indexing or terminal version update."""
    found=conn.execute(text('''SELECT id FROM ingestion_jobs WHERE id=:id AND version_id=:version
        AND status='running' AND lease_token=:token AND lease_expires_at>clock_timestamp()
        FOR UPDATE'''), {'id':lease.job_id,'version':lease.version_id,'token':lease.lease_token}).scalar_one_or_none()
    if found is None:
        raise LostLease('Ingestion lease expired or reassigned')


def heartbeat(conn,lease: JobLease, *, lease_seconds=DEFAULT_LEASE_SECONDS) -> datetime:
    _limits(lease_seconds)
    require_live_lease(conn,lease)
    expiry=conn.execute(text('''UPDATE ingestion_jobs SET lease_expires_at=clock_timestamp()+make_interval(secs=>:seconds),
        updated_at=clock_timestamp() WHERE id=:id AND lease_token=:token AND lease_expires_at>clock_timestamp()
        RETURNING lease_expires_at'''),{'id':lease.job_id,'token':lease.lease_token,'seconds':lease_seconds}).scalar_one_or_none()
    if expiry is None:
        raise LostLease('Ingestion lease expired')
    return expiry


def fail_job(conn,lease: JobLease, *, error_code: str):
    # Only internal machine-readable codes, not exception text or PDF content.
    import re
    if not re.fullmatch(r'[a-z][a-z0-9_]{0,99}',error_code):
        raise ValueError('Invalid error code')
    require_live_lease(conn,lease)
    _version_transition(conn,lease.version_id,'processing','failed')
    conn.execute(text('''UPDATE ingestion_jobs SET status='failed',error_code=:code,lease_token=NULL,
        lease_expires_at=NULL,finished_at=clock_timestamp(),updated_at=clock_timestamp() WHERE id=:id'''),
        {'id':lease.job_id,'code':error_code})


def recover_expired(conn, *, max_attempts=MAX_ATTEMPTS, batch_size=20,
                    job_id: UUID | None = None) -> dict[str,int]:
    _limits(max_attempts=max_attempts)
    if type(batch_size) is not int or not 1 <= batch_size <= 100:
        raise ValueError('Batch size must be 1–100')
    target=' AND id=:job_id' if job_id is not None else ''
    rows=conn.execute(text('''SELECT id,version_id,attempt_count FROM ingestion_jobs
        WHERE status='running' AND lease_expires_at<=clock_timestamp()''' + target + '''
        ORDER BY lease_expires_at,id LIMIT :batch_size FOR UPDATE SKIP LOCKED'''),
        {'batch_size':batch_size,'job_id':job_id}).mappings().all()
    counts={'requeued':0,'failed':0}
    for row in rows:
        terminal=row['attempt_count']>=max_attempts
        _version_transition(conn,row['version_id'],'processing','failed' if terminal else 'pending')
        conn.execute(text('''UPDATE ingestion_jobs SET status=:status,lease_token=NULL,lease_expires_at=NULL,
            error_code=:code,finished_at=CASE WHEN :terminal THEN clock_timestamp() ELSE NULL END,
            updated_at=clock_timestamp() WHERE id=:id'''),
            {'status':'failed' if terminal else 'queued','terminal':terminal,
             'code':'lease_attempts_exhausted' if terminal else 'lease_expired','id':row['id']})
        counts['failed' if terminal else 'requeued']+=1
    return counts
