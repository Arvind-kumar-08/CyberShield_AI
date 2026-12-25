"""Explicit local operator command. No corpus publication or evaluation changes."""
import argparse
import json
from pathlib import Path
import time
from uuid import UUID

from app.services.ingestion.document_preparation import PreparationInput, source_path
from app.services.ingestion.preview_indexing import load_preview, embed_preview, finalize, LeaseHeartbeat, IndexingError
from app.services.embeddings.gemini_embedder import GeminiEmbedder, MODEL, DIMENSION


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--job-id',type=UUID,required=True)
    p.add_argument('--run-id',required=True)
    p.add_argument('--chunks-sha256',required=True)
    p.add_argument('--reviewed-pages',nargs='*',type=int,required=True)
    p.add_argument('--batch-size',type=int,default=8,choices=range(1,33))
    p.add_argument('--rpm',type=int,default=15,choices=range(1,16))
    mode=p.add_mutually_exclusive_group()
    mode.add_argument('--apply',action='store_true',help='Claim job, call Gemini and commit staged chunks')
    mode.add_argument('--check-db',action='store_true',help='Test finalization with synthetic vectors, then roll back')
    args=p.parse_args()
    from dotenv import load_dotenv
    from sqlalchemy import text
    from app.services.ingestion.job_repository import claim_next, heartbeat, recover_expired, require_live_lease, fail_job, MAX_ATTEMPTS
    project=Path(__file__).resolve().parents[1]
    load_dotenv(project/'.env',override=False)
    from app.db.database import engine

    lease=None
    finalizing=False
    started=time.monotonic()
    try:
        with engine.connect() as conn:
            conn.execute(text('SET TRANSACTION READ ONLY'))
            row=conn.execute(text("""SELECT v.id AS version_id,v.storage_key,v.content_hash,v.file_size_bytes,v.page_count,
                j.status AS job_status,v.status AS version_status,v.is_current,
                j.lease_expires_at<=clock_timestamp() AS expired,
                (SELECT count(*) FROM document_chunks c WHERE c.version_id=v.id) AS chunk_count
                FROM ingestion_jobs j JOIN document_versions v ON v.id=j.version_id
                JOIN documents d ON d.id=v.document_id JOIN knowledge_sources ks ON ks.id=d.source_id
                WHERE j.id=:id AND d.is_active AND ks.is_active"""),{'id':args.job_id}).mappings().one_or_none()
        if row is None:
            raise IndexingError('job_not_found_or_inactive')
        if row['job_status']=='succeeded' and row['version_status']=='ready' and not row['is_current']:
            print('Job already succeeded. No API calls or writes. Stored chunks:',row['chunk_count'])
            return 0
        if row['is_current'] or row['chunk_count'] or not (
                (row['job_status']=='queued' and row['version_status']=='pending') or
                (row['job_status']=='running' and row['version_status']=='processing' and row['expired'])):
            raise IndexingError('job_not_available')
        item=PreparationInput(**{k:row[k] for k in PreparationInput.__dataclass_fields__})
        preview=load_preview(project,item,args.run_id,args.chunks_sha256,args.reviewed_pages)
        print(json.dumps({'mode':'apply' if args.apply else 'rollback_check' if args.check_db else 'dry_run','job_id':str(args.job_id),
            'version_id':str(item.version_id),'chunks':len(preview.rows),'model':MODEL,'dimension':DIMENSION,
            'reviewed_omitted_pages':list(preview.omitted_pages),'publication_status':'not_published'},indent=2),flush=True)
        if args.check_db:
            if row['job_status']!='queued':
                raise IndexingError('rollback_check_requires_queued_job')
            class FakeEmbedder:
                def embed_documents(self,batch):
                    return [[1.0]+[0.0]*(DIMENSION-1) for _ in batch]
            vectors=embed_preview(preview,FakeEmbedder(),batch_size=args.batch_size)
            with engine.connect() as conn:
                tx=conn.begin()
                try:
                    local_lease=claim_next(conn,job_id=args.job_id)
                    if local_lease is None:
                        raise IndexingError('job_claim_unavailable')
                    count=finalize(conn,local_lease,item,preview,vectors)
                    print(f'Validated {count} synthetic inserts and terminal transitions; rolling back.')
                finally:
                    tx.rollback()
            with engine.connect() as conn:
                state=conn.execute(text("""SELECT j.status,v.status AS version_status,
                    (SELECT count(*) FROM document_chunks c WHERE c.version_id=v.id) AS chunks
                    FROM ingestion_jobs j JOIN document_versions v ON j.version_id=v.id
                    WHERE j.id=:id"""),{'id':args.job_id}).mappings().one()
                if state['status']!='queued' or state['version_status']!='pending' or state['chunks']!=0:
                    raise IndexingError('rollback_verification_failed')
            print('DB CHECK PASSED — no committed chunks, no Gemini calls.')
            return 0
        if not args.apply:
            print('PRECHECK PASSED — no API calls or DB writes.')
            return 0

        # Initialize provider before claiming so missing credentials consume no attempt.
        embedder=GeminiEmbedder(rpm=args.rpm)
        try:
            with engine.begin() as conn:
                recover_expired(conn,job_id=args.job_id)
                lease=claim_next(conn,job_id=args.job_id)
            if lease is None:
                raise IndexingError('job_claim_unavailable')
            with LeaseHeartbeat(engine,lease) as keeper:
                if lease.version_id!=item.version_id or lease.content_hash!=item.content_hash or lease.storage_key!=item.storage_key or lease.page_count!=item.page_count:
                    raise IndexingError('claimed_version_changed')
                rows=embed_preview(preview,embedder,batch_size=args.batch_size,check=keeper.check,
                    progress=lambda n,total:print(f'Embedded {n}/{total} chunks',flush=True))
                source_path(project,item)
                keeper.check()
            keeper.check()
        finally:
            embedder.close()
        finalizing=True
        with engine.begin() as conn:
            heartbeat(conn,lease)
            count=finalize(conn,lease,item,preview,rows)
        print(json.dumps({'status':'succeeded','document_status':'ready','is_current':False,
            'job_id':str(lease.job_id),'version_id':str(lease.version_id),'inserted_chunks':count,
            'embedding_model':MODEL,'embedding_dimension':DIMENSION,'elapsed_seconds':round(time.monotonic()-started,2),
            'publication_status':'not_published'},indent=2))
        return 0
    except Exception as exc:
        # If finalization commit outcome is uncertain, do not mutate state.
        # Inspect DB or recover the lease on a subsequent command.
        if lease is not None and not finalizing:
            try:
                with engine.begin() as conn:
                    require_live_lease(conn,lease)
                    if lease.attempt_count>=MAX_ATTEMPTS:
                        fail_job(conn,lease,error_code='embedding_stage_failed')
                    else:
                        n=conn.execute(text("""UPDATE document_versions SET status='pending'
                            WHERE id=:version AND status='processing' AND NOT is_current"""),{'version':lease.version_id}).rowcount
                        if n!=1: raise IndexingError('retry_version_mismatch')
                        n=conn.execute(text("""UPDATE ingestion_jobs SET status='queued',error_code='embedding_stage_failed',
                            lease_token=NULL,lease_expires_at=NULL,finished_at=NULL,updated_at=clock_timestamp()
                            WHERE id=:id AND lease_token=:token AND status='running' AND lease_expires_at>clock_timestamp()"""),
                            {'id':lease.job_id,'token':lease.lease_token}).rowcount
                        if n!=1: raise IndexingError('retry_job_mismatch')
            except Exception:
                print('Could not record failure under live lease; inspect job or wait for lease expiry.')
        print('INDEXING STOPPED:',str(exc) if isinstance(exc,IndexingError) else type(exc).__name__)
        if finalizing: print('Check job state before retrying; finalization may have committed or rolled back.')
        return 1
    finally:
        engine.dispose()

if __name__=='__main__': raise SystemExit(main())
