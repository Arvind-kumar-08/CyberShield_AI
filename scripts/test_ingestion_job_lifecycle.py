"""Rollback-only integration check against a single, explicitly selected queued job.

No providers, file reads or chunk writes. Run with no worker running.
"""
import argparse
from dataclasses import replace
from uuid import UUID,uuid4
from dotenv import load_dotenv
from sqlalchemy import text
from app.services.ingestion.job_repository import (claim_next,heartbeat,require_live_lease,
    recover_expired,fail_job,LostLease)


def check(condition,message):
    if not condition: raise RuntimeError(message)
    print('[PASS]',message)


def row(conn,job_id):
    return dict(conn.execute(text('''SELECT j.status,j.attempt_count,j.lease_token,j.lease_expires_at,
        j.started_at,j.finished_at,j.error_code,j.updated_at,v.status AS version_status,v.is_current
        FROM ingestion_jobs j JOIN document_versions v ON v.id=j.version_id WHERE j.id=:id'''),{'id':job_id}).mappings().one())


def main():
    parser=argparse.ArgumentParser(); parser.add_argument('--job-id',required=True,type=UUID); args=parser.parse_args()
    load_dotenv(override=False)
    from app.db.database import engine
    try:
        with engine.connect() as conn:
            tx=conn.begin()
            try:
                before=row(conn,args.job_id)
                if before['status']!='queued' or before['version_status']!='pending' or before['is_current'] or before['attempt_count']!=0:
                    raise RuntimeError('Select an unused queued/pending job with zero attempts')
                lease=claim_next(conn,job_id=args.job_id)
                check(lease is not None and lease.attempt_count==1,'Claim queued job')
                current=row(conn,args.job_id)
                check(current['status']=='running' and current['version_status']=='processing','Job and version transition together')
                # Independent connection sees the committed queued row, but must skip the locked job.
                with engine.begin() as second:
                    check(claim_next(second,job_id=args.job_id) is None,'Second connection cannot claim the locked job')
                try:
                    require_live_lease(conn,replace(lease,lease_token=uuid4()))
                except LostLease: print('[PASS] Stale token denied')
                else: raise RuntimeError('Stale token accepted')
                check(heartbeat(conn,lease,lease_seconds=180)>lease.lease_expires_at,'Heartbeat extends live lease')
                conn.execute(text("UPDATE ingestion_jobs SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE id=:id"),{'id':args.job_id})
                try: heartbeat(conn,lease)
                except LostLease: print('[PASS] Expired lease cannot renew')
                else: raise RuntimeError('Expired lease accepted')
                check(recover_expired(conn,job_id=args.job_id)=={'requeued':1,'failed':0},'Expired job requeued')
                second_lease=claim_next(conn,job_id=args.job_id)
                check(second_lease.attempt_count==2 and second_lease.lease_token!=lease.lease_token,'Reclaim increments attempts and rotates token')
                conn.execute(text("UPDATE ingestion_jobs SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE id=:id"),{'id':args.job_id})
                check(recover_expired(conn,job_id=args.job_id)=={'requeued':1,'failed':0},'Second recovery requeues job')
                third=claim_next(conn,job_id=args.job_id)
                check(third.attempt_count==3,'Third attempt claimed')
                # Exercise the failure transition and separately expiry exhaustion with savepoint rollback.
                nested=conn.begin_nested()
                try:
                    fail_job(conn,third,error_code='test_failure')
                    check(row(conn,args.job_id)['version_status']=='failed','Explicit failure marks version failed')
                finally: nested.rollback()
                conn.execute(text("UPDATE ingestion_jobs SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE id=:id"),{'id':args.job_id})
                check(recover_expired(conn,job_id=args.job_id)=={'requeued':0,'failed':1},'Expired final attempt fails permanently')
                check(row(conn,args.job_id)['status']=='failed' and row(conn,args.job_id)['version_status']=='failed','Terminal states match')
            finally:
                tx.rollback()
        with engine.connect() as conn:
            check(row(conn,args.job_id)==before,'Rollback restored original queued job exactly')
        print('LIFECYCLE TEST PASSED — no job or document changes committed')
    finally: engine.dispose()

if __name__=='__main__': main()
