"""Rollback-only state transition test using a fresh queued upload. No Gemini/OCR."""
import argparse
from pathlib import Path
from uuid import UUID,uuid4

from app.services.ingestion.worker_repository import (
    read_job,claimed_item,PreviewRef,record_preview,approve_review,retry_or_fail,
)
from app.services.ingestion.job_repository import claim_next,require_live_lease,LostLease

def check(ok,message):
    if not ok: raise RuntimeError(message)
    print('[PASS]',message,flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--job-id',required=True,type=UUID)
    args=p.parse_args()
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[1]/'.env',override=False)
    from app.db.database import engine
    try:
        with engine.connect() as conn:
            tx=conn.begin()
            try:
                before=dict(read_job(conn,args.job_id) or {})
                if (before.get('job_status')!='queued' or before.get('version_status')!='pending'
                    or before['attempt_count'] or before['preview_run_id'] is not None or before['chunk_count']
                    or not before['active'] or before['is_current']):
                    raise RuntimeError('Use a fresh queued upload; stop background worker before this test')
                lease=claim_next(conn,job_id=args.job_id)
                check(lease is not None,'Claim fresh job')
                item,ref=claimed_item(conn,lease)
                check(ref is None,'No prior preview')
                ref=PreviewRef(uuid4().hex,'a'*64,(1,),True)
                check(record_preview(conn,lease,ref)=='awaiting_review','Pause on omitted pages')
                check(claim_next(conn,job_id=args.job_id) is None,'Awaiting review cannot be claimed')
                try: require_live_lease(conn,lease)
                except LostLease: print('[PASS] Paused lease is fenced')
                else: raise RuntimeError('Paused lease unexpectedly live')
                approve_review(conn,args.job_id,item,ref)
                second=claim_next(conn,job_id=args.job_id)
                check(second is not None and second.lease_token!=lease.lease_token,'Approval requeues with new lease')
                _,approved=claimed_item(conn,second)
                check(approved.approved and approved.can_embed and approved.digest==ref.digest,'Exact preview approval survives claim')
                check(second.attempt_count==1,'Embedding attempt budget starts at one')
                check(retry_or_fail(conn,second,'embedding_failed')=='queued','Retry preserves approved preview')
                third=claim_next(conn,job_id=args.job_id)
                _,approved=claimed_item(conn,third)
                check(approved.can_embed and approved.digest==ref.digest,'Retry reuses approved preview')
                check(retry_or_fail(conn,third,'validation_failed',permanent=True)=='failed','Permanent failure is terminal')
            finally:
                tx.rollback()
        with engine.connect() as conn:
            check(dict(read_job(conn,args.job_id))==before,'Rollback restored original job and document')
        print('WORKER DB CHECK PASSED — no commits, no provider calls.')
        return 0
    finally: engine.dispose()

if __name__=='__main__': raise SystemExit(main())
