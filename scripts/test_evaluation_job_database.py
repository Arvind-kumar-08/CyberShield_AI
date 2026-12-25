"""Integration tests in a random isolated PostgreSQL schema; no real corpus writes or provider calls."""
import importlib.util
from pathlib import Path
from uuid import uuid4
from dataclasses import replace
from dotenv import load_dotenv
from sqlalchemy import text
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.services.evaluation.job_repository import (
    enqueue,claim_next,heartbeat,pin_inputs,finish,retry_or_fail,recover_expired,cancel,
    LostEvaluationLease,EvaluationJobConflict,
)

def check(value,message):
    if not value: raise AssertionError(message)
    print("[PASS]",message)

def raises(cls,fn,message):
    try: fn()
    except cls: print("[PASS]",message)
    else: raise AssertionError(message)

def main():
    load_dotenv(override=False)
    from app.db.database import engine
    from app.models.evaluation_job import EvaluationJob
    assert EvaluationJob.__tablename__=="evaluation_jobs"
    schema="eval_test_"+uuid4().hex
    quoted='"'+schema+'"'
    created=False
    v,pending,doc,source,ing= [uuid4() for _ in range(5)]
    def scope(conn): conn.execute(text("SET LOCAL search_path TO "+quoted+", pg_catalog"))
    def row(conn,j):
        return conn.execute(text("SELECT * FROM evaluation_jobs WHERE id=:id"),{"id":j}).mappings().one()
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE SCHEMA "+quoted))
            scope(conn)
            for sql in (
                "CREATE TABLE knowledge_sources(id uuid PRIMARY KEY,is_active boolean NOT NULL)",
                "CREATE TABLE documents(id uuid PRIMARY KEY,source_id uuid NOT NULL REFERENCES knowledge_sources(id),is_active boolean NOT NULL)",
                "CREATE TABLE document_versions(id uuid PRIMARY KEY,document_id uuid NOT NULL REFERENCES documents(id),status text NOT NULL)",
                "CREATE TABLE ingestion_jobs(id uuid PRIMARY KEY,version_id uuid UNIQUE NOT NULL REFERENCES document_versions(id),status text NOT NULL)",
            ): conn.execute(text(sql))
            path=Path(__file__).resolve().parents[1]/"alembic/versions/b41a0201c001_evaluation_jobs.py"
            spec=importlib.util.spec_from_file_location("evaluation_test_migration",path)
            migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
            with Operations.context(MigrationContext.configure(conn)): migration.upgrade()
            conn.execute(text("INSERT INTO knowledge_sources VALUES (:id,true)"),{"id":source})
            conn.execute(text("INSERT INTO documents VALUES (:id,:source,true)"),{"id":doc,"source":source})
            conn.execute(text("INSERT INTO document_versions VALUES (:v,:doc,'ready'),(:pending,:doc,'pending')"),{"v":v,"pending":pending,"doc":doc})
            conn.execute(text("INSERT INTO ingestion_jobs VALUES (:id,:version,'succeeded')"),{"id":ing,"version":v})
        created=True
        with engine.begin() as conn:
            scope(conn)
            raises(EvaluationJobConflict,lambda:enqueue(conn,pending),"Pending version cannot enqueue")
            j,new=enqueue(conn,v,max_attempts=2)
            check(new and enqueue(conn,v,max_attempts=2)==(j,False),"Idempotent enqueue")
            raises(EvaluationJobConflict,lambda:enqueue(conn,v,max_attempts=3),"Conflicting attempt budget refused")
            check(row(conn,j)["ingestion_job_id"]==ing,"Ingestion provenance")
        with engine.begin() as conn:
            scope(conn); lease=claim_next(conn,job_id=j)
            check(lease is not None and lease.attempt_count==1,"Claim increments attempt count")
            with engine.begin() as second:
                scope(second); check(claim_next(second,job_id=j) is None,"Concurrent claimant skips locked job")
            raises(LostEvaluationLease,lambda:heartbeat(conn,replace(lease,token=uuid4())),"Foreign token rejected")
            check(heartbeat(conn,lease,lease_seconds=180)>lease.expires_at,"Heartbeat extends lease")
            pin_inputs(conn,lease,scope_sha256="a"*64,dataset_sha256="b"*64)
            pin_inputs(conn,lease,scope_sha256="a"*64,dataset_sha256="b"*64)
            raises(EvaluationJobConflict,lambda:pin_inputs(conn,lease,scope_sha256="c"*64,dataset_sha256="b"*64),"Pinned inputs immutable")
            check(retry_or_fail(conn,lease,code="provider_unavailable",delay_seconds=0)=="queued","Retry returns job to queue")
        with engine.begin() as conn:
            scope(conn); lease2=claim_next(conn,job_id=j)
            check(lease2.attempt_count==2 and lease2.token!=lease.token,"Retry rotates lease")
            raises(LostEvaluationLease,lambda:finish(conn,lease,report_sha256="c"*64,summary={}),"Old worker cannot finish")
            check(retry_or_fail(conn,lease2,code="provider_unavailable",delay_seconds=0)=="failed","Attempt budget exhausted")
            check(row(conn,j)["finished_at"] is not None,"Terminal timestamp")
            c,_=enqueue(conn,v,run_key="review-test")
            lc=claim_next(conn,job_id=c)
            raises(EvaluationJobConflict,lambda:finish(conn,lc,report_sha256="d"*64,summary={}),"Cannot finish without pinned inputs")
            pin_inputs(conn,lc,scope_sha256="a"*64,dataset_sha256="b"*64)
            finish(conn,lc,report_sha256="d"*64,summary={"faithfulness":.9,"evaluated":3},needs_review=True)
            check(row(conn,c)["status"]=="needs_review" and row(conn,c)["summary"]["evaluated"]==3,"Review result persisted")
            done,_=enqueue(conn,v,run_key="complete-test")
            ld=claim_next(conn,job_id=done)
            pin_inputs(conn,ld,scope_sha256="a"*64,dataset_sha256="b"*64)
            finish(conn,ld,report_sha256="d"*64,summary={"evaluated":3})
            check(row(conn,done)["status"]=="completed","Complete result persisted")
            expired,_=enqueue(conn,v,run_key="expiry-test",max_attempts=1)
            le=claim_next(conn,job_id=expired)
            conn.execute(text("UPDATE evaluation_jobs SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE id=:id"),{"id":expired})
            raises(LostEvaluationLease,lambda:heartbeat(conn,le),"Expired lease blocked")
            check(recover_expired(conn,delay_seconds=0)=={"requeued":0,"failed":1},"Expired exhausted job fails")
            z,_=enqueue(conn,v,run_key="cancel-test")
            lz=claim_next(conn,job_id=z)
            check(cancel(conn,z) and not cancel(conn,z),"Cancellation idempotent")
            raises(LostEvaluationLease,lambda:heartbeat(conn,lz),"Canceled worker fenced")
            check(conn.execute(text("SELECT status FROM document_versions WHERE id=:id"),{"id":v}).scalar_one()=="ready","Evaluation never changes document readiness")
            conn.execute(text("DELETE FROM ingestion_jobs WHERE id=:id"),{"id":ing})
            check(row(conn,j)["ingestion_job_id"] is None,"Ingestion delete clears nullable provenance")
            conn.execute(text("DELETE FROM document_versions WHERE id=:id"),{"id":v})
            check(conn.execute(text("SELECT count(*) FROM evaluation_jobs")).scalar_one()==0,"Document deletion cascades evaluation jobs")
        print("EVALUATION JOB DATABASE TEST PASSED")
    finally:
        if created:
            with engine.begin() as conn: conn.execute(text("DROP SCHEMA "+quoted+" CASCADE"))
        engine.dispose()

if __name__=="__main__": main()
