"""Sequential background worker. PostgreSQL leases coordinate independent processes."""
import json
import time

from app.services.ingestion.document_preparation import prepare_document,source_path,PreparationError
from app.services.ingestion.preview_indexing import LeaseHeartbeat,load_preview,embed_preview,finalize,IndexingError
from app.services.ingestion.worker_repository import (
    claimed_item,record_preview,ref_from_summary,retry_or_fail,WorkerStateError,
)


def emit(event,**fields):
    print(json.dumps({'event':event,**fields},default=str,ensure_ascii=True),flush=True)


def process_claim(engine,lease,project,embedder,*,threads=4,timeout=1800,mode='mixed',batch_size=8):
    """No external calls inside transactions. All writes fenced by lease token."""
    from app.services.ingestion.job_repository import heartbeat
    ids={'job_id':str(lease.job_id),'version_id':str(lease.version_id)}
    stage='prepare'
    finalizing=False
    started=time.monotonic()
    emit('ingestion_claimed',**ids,attempt=lease.attempt_count)
    try:
        with engine.begin() as conn:
            item,ref=claimed_item(conn,lease)
        if ref is None:
            with LeaseHeartbeat(engine,lease) as keeper:
                run,summary=prepare_document(project,item,threads=threads,timeout_seconds=timeout,mode=mode)
                keeper.check()
                ref=ref_from_summary(item,run,summary)
            keeper.check()
            emit('preparation_completed',**ids,run_id=ref.run_id,chunks_sha256=ref.digest,
                 omitted_pages=ref.omitted_pages,gate_passed=ref.gate_passed,
                 accepted_chunks=summary['accepted_chunks'])
            with engine.begin() as conn:
                heartbeat(conn,lease)
                transition=record_preview(conn,lease,ref)
            if transition!='running':
                emit('ingestion_'+transition,**ids,run_id=ref.run_id,
                     chunks_sha256=ref.digest,omitted_pages=ref.omitted_pages)
                return transition
        stage='validate_preview'
        if not ref.can_embed:
            raise WorkerStateError('preview_not_approved')
        with LeaseHeartbeat(engine,lease) as keeper:
            preview=load_preview(project,item,ref.run_id,ref.digest,ref.omitted_pages)
            keeper.check()
            stage='embedding'
            rows=embed_preview(preview,embedder,batch_size=batch_size,check=keeper.check,
                progress=lambda n,total:emit('embedding_progress',**ids,embedded=n,total=total))
            source_path(project,item)
            keeper.check()
        keeper.check()
        stage='finalize'
        finalizing=True
        with engine.begin() as conn:
            heartbeat(conn,lease)
            count=finalize(conn,lease,item,preview,rows)
        emit('ingestion_succeeded',**ids,inserted_chunks=count,publication_status='not_published',
             elapsed_seconds=round(time.monotonic()-started,2))
        return 'succeeded'
    except Exception as exc:
        # No error bodies, document text, credentials or absolute paths in logs.
        emit('ingestion_error',**ids,stage=stage,error_type=type(exc).__name__)
        if finalizing:
            # Commit outcome may be ambiguous. Leave expiry recovery to next claim.
            emit('ingestion_finalization_uncertain',**ids)
            return 'uncertain'
        try:
            with engine.begin() as conn:
                result=retry_or_fail(conn,lease,stage+'_failed',
                    permanent=stage=='validate_preview' or isinstance(exc,WorkerStateError))
            emit('ingestion_'+result,**ids)
            return result
        except Exception:
            emit('ingestion_lease_recovery_required',**ids)
            return 'uncertain'


def run_one(engine,project,embedder,*,job_id=None,**options):
    """Recover expired jobs, then claim at most one. Never claim awaiting_review."""
    from app.services.ingestion.job_repository import recover_expired,claim_next
    with engine.begin() as conn:
        recovered=recover_expired(conn,job_id=job_id)
    if any(recovered.values()):
        emit('ingestion_recovered',**recovered)
    with engine.begin() as conn:
        lease=claim_next(conn,job_id=job_id)
    if lease is None:
        return 'idle'
    return process_claim(engine,lease,project,embedder,**options)


def run_loop(engine,project,embedder,stop,*,poll_seconds=5,once=False,job_id=None,**options):
    while not stop.is_set():
        try:
            result=run_one(engine,project,embedder,job_id=job_id,**options)
        except Exception as exc:
            emit('ingestion_poll_error',error_type=type(exc).__name__)
            result='uncertain'
        if once:
            emit('ingestion_once_finished',result=result)
            return 1 if result in ('failed','queued','uncertain') else 0
        # Bounded polling/retry delay, including when a provider fails repeatedly.
        if result in ('idle','failed','queued','uncertain'):
            stop.wait(poll_seconds)
    emit('ingestion_worker_stopped')
    return 0
