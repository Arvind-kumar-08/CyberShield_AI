"""Short transactional operations for worker review and retry transitions."""
from dataclasses import dataclass
import json
import re

from app.services.ingestion.document_preparation import PreparationInput


class WorkerStateError(RuntimeError):
    pass


@dataclass(frozen=True)
class PreviewRef:
    run_id: str
    digest: str
    omitted_pages: tuple[int, ...]
    gate_passed: bool
    approved: bool = False

    def __post_init__(self):
        if (not isinstance(self.run_id,str) or not re.fullmatch(r'[0-9a-f]{32}',self.run_id)
            or not isinstance(self.digest,str) or not re.fullmatch(r'[0-9a-f]{64}',self.digest)
            or type(self.gate_passed) is not bool or type(self.approved) is not bool
            or any(type(n) is not int or n<1 for n in self.omitted_pages)
            or tuple(sorted(set(self.omitted_pages)))!=self.omitted_pages
            or (self.approved and not self.gate_passed)):
            raise WorkerStateError('invalid_preview_reference')

    @property
    def can_embed(self):
        return self.gate_passed and (not self.omitted_pages or self.approved)


def ref_from_summary(item,run,summary):
    if summary.get('version_id')!=str(item.version_id) or summary.get('run_id')!=run.name:
        raise WorkerStateError('preview_identity_mismatch')
    if summary.get('source_sha256')!=item.content_hash:
        raise WorkerStateError('preview_source_mismatch')
    ref=PreviewRef(run.name,summary['chunks_sha256'],tuple(summary['pages_without_chunks']),summary['quality_gate_passed'])
    if any(n>item.page_count for n in ref.omitted_pages):
        raise WorkerStateError('preview_page_out_of_range')
    return ref


def ref_from_row(row):
    if row['preview_run_id'] is None:
        return None
    return PreviewRef(row['preview_run_id'],row['preview_chunks_sha256'],
        tuple(row['preview_omitted_pages']),row['preview_gate_passed'],row['preview_approved_at'] is not None)


def read_job(conn,job_id,*,lock=False):
    from sqlalchemy import text
    sql="""SELECT j.id AS job_id,j.status AS job_status,j.attempt_count,j.error_code,
        j.preview_run_id,j.preview_chunks_sha256,j.preview_omitted_pages,j.preview_gate_passed,j.preview_approved_at,
        j.lease_expires_at, v.id AS version_id,v.status AS version_status,v.is_current,
        v.storage_key,v.content_hash,v.file_size_bytes,v.page_count,
        d.is_active AND ks.is_active AS active,
        (SELECT count(*) FROM document_chunks c WHERE c.version_id=v.id) AS chunk_count
        FROM ingestion_jobs j JOIN document_versions v ON v.id=j.version_id
        JOIN documents d ON d.id=v.document_id JOIN knowledge_sources ks ON ks.id=d.source_id
        WHERE j.id=:id"""
    return conn.execute(text(sql+(' FOR UPDATE OF j' if lock else '')),{'id':job_id}).mappings().one_or_none()


def item_from_row(row):
    return PreparationInput(**{k:row[k] for k in PreparationInput.__dataclass_fields__})


def claimed_item(conn,lease):
    from app.services.ingestion.job_repository import require_live_lease
    require_live_lease(conn,lease)
    row=read_job(conn,lease.job_id)
    if (row is None or not row['active'] or row['is_current'] or row['chunk_count']
        or row['version_status']!='processing' or row['version_id']!=lease.version_id
        or row['storage_key']!=lease.storage_key or row['content_hash']!=lease.content_hash
        or row['page_count']!=lease.page_count):
        raise WorkerStateError('claimed_document_changed')
    return item_from_row(row),ref_from_row(row)


def record_preview(conn,lease,ref):
    """Persist identity and pause if needed; must be called in a transaction."""
    from sqlalchemy import text
    from app.services.ingestion.job_repository import require_live_lease,fail_job,_version_transition
    require_live_lease(conn,lease)
    params={'id':lease.job_id,'token':lease.lease_token,'run':ref.run_id,'digest':ref.digest,
            'pages':json.dumps(ref.omitted_pages),'gate':ref.gate_passed}
    n=conn.execute(text("""UPDATE ingestion_jobs SET preview_run_id=:run,preview_chunks_sha256=:digest,
        preview_omitted_pages=CAST(:pages AS jsonb),preview_gate_passed=:gate,updated_at=clock_timestamp()
        WHERE id=:id AND lease_token=:token AND status='running' AND preview_run_id IS NULL
          AND lease_expires_at>clock_timestamp()"""),params).rowcount
    if n!=1: raise WorkerStateError('preview_record_conflict')
    if not ref.gate_passed:
        fail_job(conn,lease,error_code='structural_gate_failed')
        return 'failed'
    if ref.omitted_pages:
        _version_transition(conn,lease.version_id,'processing','pending')
        n=conn.execute(text("""UPDATE ingestion_jobs SET status='awaiting_review',error_code=NULL,
            lease_token=NULL,lease_expires_at=NULL,updated_at=clock_timestamp()
            WHERE id=:id AND lease_token=:token AND status='running' AND lease_expires_at>clock_timestamp()"""),params).rowcount
        if n!=1: raise WorkerStateError('review_transition_failed')
        return 'awaiting_review'
    return 'running'


def approve_review(conn,job_id,item,ref):
    """Recheck locked identity after the CLI validated the exact artifact."""
    from sqlalchemy import text
    row=read_job(conn,job_id,lock=True)
    if (row is None or row['job_status']!='awaiting_review' or row['version_status']!='pending'
        or row['is_current'] or not row['active'] or row['chunk_count'] or item_from_row(row)!=item
        or ref_from_row(row)!=ref or not ref.gate_passed or not ref.omitted_pages or ref.approved):
        raise WorkerStateError('review_state_changed')
    n=conn.execute(text("""UPDATE ingestion_jobs SET status='queued',attempt_count=0,error_code=NULL,
        started_at=NULL,finished_at=NULL,preview_approved_at=clock_timestamp(),updated_at=clock_timestamp()
        WHERE id=:id AND status='awaiting_review'"""),{'id':job_id}).rowcount
    if n!=1: raise WorkerStateError('review_approval_failed')


def retry_or_fail(conn,lease,code,*,permanent=False):
    from sqlalchemy import text
    from app.services.ingestion.job_repository import require_live_lease,fail_job,MAX_ATTEMPTS,_version_transition
    require_live_lease(conn,lease)
    if permanent or lease.attempt_count>=MAX_ATTEMPTS:
        fail_job(conn,lease,error_code=code)
        return 'failed'
    _version_transition(conn,lease.version_id,'processing','pending')
    n=conn.execute(text("""UPDATE ingestion_jobs SET status='queued',error_code=:code,
        lease_token=NULL,lease_expires_at=NULL,finished_at=NULL,updated_at=clock_timestamp()
        WHERE id=:id AND lease_token=:token AND status='running' AND lease_expires_at>clock_timestamp()"""),
        {'id':lease.job_id,'token':lease.lease_token,'code':code}).rowcount
    if n!=1: raise WorkerStateError('retry_transition_failed')
    return 'queued'
