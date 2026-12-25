"""Short caller-owned transactions; never call a model while holding a lease transaction."""
from uuid import UUID, uuid4
import json
from sqlalchemy import text
from app.services.evaluation.job_contract import (
    DEFAULT_PROFILE, DEFAULT_LEASE_SECONDS, DEFAULT_MAX_ATTEMPTS, EvaluationLease,
    EvaluationJobConflict, LostEvaluationLease, key, digest, integer, error_code, summary_metrics,
)

def enqueue(conn, version_id: UUID, *, profile=DEFAULT_PROFILE, run_key="initial", max_attempts=DEFAULT_MAX_ATTEMPTS):
    key(profile); key(run_key); integer(max_attempts,1,10)
    # Serialize enqueue against version deletion and competing initial enqueues.
    target = conn.execute(text("""SELECT v.id, v.status, j.id AS ingestion_id, j.status AS ingestion_status
        FROM document_versions v JOIN documents d ON d.id=v.document_id
        JOIN knowledge_sources s ON s.id=d.source_id
        LEFT JOIN ingestion_jobs j ON j.version_id=v.id
        WHERE v.id=:version AND d.is_active AND s.is_active
        FOR UPDATE OF v"""), {"version":version_id}).mappings().one_or_none()
    if target is None or target["status"] not in ("ready","published") or (
        target["ingestion_id"] is not None and target["ingestion_status"] != "succeeded"):
        raise EvaluationJobConflict("Document version must be successfully indexed and active")
    params={"id":uuid4(),"version":version_id,"ingestion":target["ingestion_id"],
            "profile":profile,"run_key":run_key,"max_attempts":max_attempts}
    inserted=conn.execute(text("""INSERT INTO evaluation_jobs
        (id,version_id,ingestion_job_id,profile,run_key,max_attempts)
        VALUES (:id,:version,:ingestion,:profile,:run_key,:max_attempts)
        ON CONFLICT (version_id,profile,run_key) DO NOTHING RETURNING id"""),params).scalar_one_or_none()
    if inserted is not None:
        return inserted, True
    row=conn.execute(text("""SELECT id,max_attempts FROM evaluation_jobs
        WHERE version_id=:version AND profile=:profile AND run_key=:run_key"""),params).mappings().one()
    if row["max_attempts"] != max_attempts:
        raise EvaluationJobConflict("Idempotency key reused with different attempt budget")
    return row["id"], False

def claim_next(conn, *, lease_seconds=DEFAULT_LEASE_SECONDS, job_id=None, profile=None):
    integer(lease_seconds,15,3600)
    token=uuid4()
    target=" AND id=:job_id" if job_id is not None else ""
    if profile is not None:
        key(profile)
        target+=" AND profile=:profile"
    row=conn.execute(text("""WITH next_job AS (
        SELECT id FROM evaluation_jobs WHERE status='queued' AND available_at<=clock_timestamp()
        AND attempt_count<max_attempts""" + target + """
        ORDER BY available_at,created_at,id LIMIT 1 FOR UPDATE SKIP LOCKED
    ) UPDATE evaluation_jobs j SET status='running',attempt_count=j.attempt_count+1,
        lease_token=:token,lease_expires_at=clock_timestamp()+make_interval(secs=>:seconds),
        started_at=clock_timestamp(),updated_at=clock_timestamp(),error_code=NULL
        FROM next_job n WHERE j.id=n.id
        RETURNING j.id,j.version_id,j.attempt_count,j.max_attempts,j.lease_expires_at"""),
        {"token":token,"seconds":lease_seconds,"job_id":job_id,"profile":profile}).mappings().one_or_none()
    return None if row is None else EvaluationLease(row["id"],row["version_id"],token,
        row["attempt_count"],row["max_attempts"],row["lease_expires_at"])

_FENCE="id=:id AND version_id=:version AND status='running' AND lease_token=:token AND lease_expires_at>clock_timestamp()"

def _params(lease, **kwargs):
    return {"id":lease.job_id,"version":lease.version_id,"token":lease.token,**kwargs}

def _owned(conn, lease, assignment, **kwargs):
    row=conn.execute(text("UPDATE evaluation_jobs SET "+assignment+" WHERE "+_FENCE+" RETURNING id"),
                     _params(lease,**kwargs)).scalar_one_or_none()
    if row is None:
        raise LostEvaluationLease("Evaluation lease expired, canceled or reassigned")
    return row

def heartbeat(conn, lease, *, lease_seconds=DEFAULT_LEASE_SECONDS):
    integer(lease_seconds,15,3600)
    value=conn.execute(text("UPDATE evaluation_jobs SET lease_expires_at=clock_timestamp()+make_interval(secs=>:seconds),updated_at=clock_timestamp() WHERE "+_FENCE+" RETURNING lease_expires_at"),
                       _params(lease,seconds=lease_seconds)).scalar_one_or_none()
    if value is None: raise LostEvaluationLease("Evaluation lease expired, canceled or reassigned")
    return value

def pin_inputs(conn, lease, *, scope_sha256, dataset_sha256):
    digest(scope_sha256); digest(dataset_sha256)
    row=conn.execute(text("SELECT scope_sha256,dataset_sha256 FROM evaluation_jobs WHERE "+_FENCE+" FOR UPDATE"),_params(lease)).mappings().one_or_none()
    if row is None: raise LostEvaluationLease("Evaluation lease expired, canceled or reassigned")
    old=(row["scope_sha256"],row["dataset_sha256"])
    if old not in ((None,None),(scope_sha256,dataset_sha256)):
        raise EvaluationJobConflict("Pinned evaluation inputs changed")
    _owned(conn,lease,"scope_sha256=:scope,dataset_sha256=:dataset,updated_at=clock_timestamp()",scope=scope_sha256,dataset=dataset_sha256)

def finish(conn, lease, *, report_sha256, summary, needs_review=False):
    digest(report_sha256)
    if type(needs_review) is not bool: raise ValueError("Invalid review flag")
    data=json.dumps(summary_metrics(summary),allow_nan=False)
    row=conn.execute(text("SELECT scope_sha256,dataset_sha256 FROM evaluation_jobs WHERE "+_FENCE+" FOR UPDATE"),_params(lease)).mappings().one_or_none()
    if row is None: raise LostEvaluationLease("Evaluation lease expired, canceled or reassigned")
    if row["scope_sha256"] is None or row["dataset_sha256"] is None:
        raise EvaluationJobConflict("Pin evaluation inputs before finishing")
    _owned(conn,lease,"status=:status,report_sha256=:report,summary=CAST(:summary AS jsonb),lease_token=NULL,lease_expires_at=NULL,finished_at=clock_timestamp(),updated_at=clock_timestamp(),error_code=NULL",
           status="needs_review" if needs_review else "completed",report=report_sha256,summary=data)

def retry_or_fail(conn, lease, *, code, retryable=True, delay_seconds=60):
    error_code(code); integer(delay_seconds,0,86400)
    if type(retryable) is not bool: raise ValueError("Invalid retry flag")
    # Derive exhaustion from persisted counters, never from caller-supplied lease metadata.
    row=conn.execute(text("SELECT attempt_count,max_attempts FROM evaluation_jobs WHERE "+_FENCE+" FOR UPDATE"),_params(lease)).mappings().one_or_none()
    if row is None: raise LostEvaluationLease("Evaluation lease expired, canceled or reassigned")
    terminal=not retryable or row["attempt_count"]>=row["max_attempts"]
    status="failed" if terminal else "queued"
    _owned(conn,lease,"status=:status,error_code=:code,lease_token=NULL,lease_expires_at=NULL,finished_at=CASE WHEN :terminal THEN clock_timestamp() ELSE NULL END,available_at=clock_timestamp()+make_interval(secs=>:delay),updated_at=clock_timestamp()",
           status=status,code=code,terminal=terminal,delay=delay_seconds)
    return status

def recover_expired(conn, *, batch_size=20, delay_seconds=60, job_id=None, profile=None):
    integer(batch_size,1,100); integer(delay_seconds,0,86400)
    target=" AND id=:job_id" if job_id is not None else ""
    if profile is not None:
        key(profile)
        target+=" AND profile=:profile"
    rows=conn.execute(text("""WITH expired AS (
        SELECT id FROM evaluation_jobs WHERE status='running' AND lease_expires_at<=clock_timestamp()""" + target + """
        ORDER BY lease_expires_at,id LIMIT :batch FOR UPDATE SKIP LOCKED
    ) UPDATE evaluation_jobs j SET status=CASE WHEN j.attempt_count>=j.max_attempts THEN 'failed' ELSE 'queued' END,
        error_code=CASE WHEN j.attempt_count>=j.max_attempts THEN 'lease_attempts_exhausted' ELSE 'lease_expired' END,
        lease_token=NULL,lease_expires_at=NULL,
        finished_at=CASE WHEN j.attempt_count>=j.max_attempts THEN clock_timestamp() ELSE NULL END,
        available_at=clock_timestamp()+make_interval(secs=>:delay),updated_at=clock_timestamp()
        FROM expired e WHERE j.id=e.id RETURNING j.status"""),{"batch":batch_size,"delay":delay_seconds,"job_id":job_id,"profile":profile}).scalars().all()
    return {"requeued":rows.count("queued"),"failed":rows.count("failed")}

def cancel(conn, job_id):
    return conn.execute(text("""UPDATE evaluation_jobs SET status='canceled',lease_token=NULL,
        lease_expires_at=NULL,finished_at=clock_timestamp(),updated_at=clock_timestamp(),error_code='canceled'
        WHERE id=:id AND status IN ('queued','running') RETURNING id"""),{"id":job_id}).scalar_one_or_none() is not None
