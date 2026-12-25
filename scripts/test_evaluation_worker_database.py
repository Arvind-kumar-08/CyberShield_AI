"""Real Postgres report/fencing test against a unique disposable test database."""
from pathlib import Path
from uuid import uuid4
import importlib.util
from dataclasses import replace
from dotenv import load_dotenv
from sqlalchemy import create_engine,text
from alembic.migration import MigrationContext
from alembic.operations import Operations
from scripts.test_evaluation_enqueue_database import admin,check

ROOT=Path(__file__).resolve().parents[1]

def migrate(conn,name):
    path=ROOT/"alembic"/"versions"/name
    spec=importlib.util.spec_from_file_location("worker_test_migration",path)
    mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    with Operations.context(MigrationContext.configure(conn)): mod.upgrade()

def exercise(engine):
    from app.services.evaluation import job_repository as repo
    from app.services.evaluation.worker_queue import save_result
    from app.services.evaluation.dataset_candidates import sha256
    from app.services.evaluation.job_contract import LostEvaluationLease
    s,d,v,j=[uuid4() for _ in range(4)]
    with engine.begin() as c:
        for ddl in ("CREATE TABLE knowledge_sources(id uuid PRIMARY KEY,is_active boolean NOT NULL)",
            "CREATE TABLE documents(id uuid PRIMARY KEY,source_id uuid REFERENCES knowledge_sources(id),is_active boolean NOT NULL)",
            "CREATE TABLE document_versions(id uuid PRIMARY KEY,document_id uuid REFERENCES documents(id),status text NOT NULL)",
            "CREATE TABLE ingestion_jobs(id uuid PRIMARY KEY,version_id uuid UNIQUE REFERENCES document_versions(id),status text NOT NULL)"):
            c.execute(text(ddl))
        migrate(c,"b41a0201c001_evaluation_jobs.py")
        migrate(c,"b41a0701c001_evaluation_report.py")
        c.execute(text("INSERT INTO knowledge_sources VALUES (:s,true)"),{"s":s})
        c.execute(text("INSERT INTO documents VALUES (:d,:s,true)"),{"d":d,"s":s})
        c.execute(text("INSERT INTO document_versions VALUES (:v,:d,'ready')"),{"v":v,"d":d})
        c.execute(text("INSERT INTO ingestion_jobs VALUES (:j,:v,'succeeded')"),{"j":j,"v":v})
        other,_=repo.enqueue(c,v,profile="other")
        job,_=repo.enqueue(c,v)
        check(repo.claim_next(c,job_id=other,profile="continuous-v1") is None,"Profile-restricted claim")
        lease=repo.claim_next(c,job_id=job,profile="continuous-v1")
        check(lease is not None,"Claimed continuous job")
        repo.pin_inputs(c,lease,scope_sha256="a"*64,dataset_sha256="b"*64)
    report={"report_version":"synthetic-test-v1","status":"needs_review"}
    try:
        with engine.begin() as c:
            save_result(c,replace(lease,token=uuid4()),report,{"evaluated":1})
    except LostEvaluationLease: check(True,"Foreign lease cannot store report")
    else: raise AssertionError("Stale lease unexpectedly wrote report")
    class Rollback(Exception): pass
    try:
        with engine.begin() as c:
            save_result(c,lease,report,{"evaluated":1})
            with engine.connect() as reader:
                state=reader.execute(text("SELECT status,report FROM evaluation_jobs WHERE id=:id"),{"id":job}).one()
                check(tuple(state)==("running",None),"Report and terminal state hidden before commit")
            raise Rollback()
    except Rollback: pass
    with engine.begin() as c:
        state=c.execute(text("SELECT status,report FROM evaluation_jobs WHERE id=:id"),{"id":job}).one()
        check(tuple(state)==("running",None),"Rollback preserves running state and no report")
        save_result(c,lease,report,{"evaluated":1})
    with engine.begin() as c:
        state=c.execute(text("SELECT status,report,report_sha256 FROM evaluation_jobs WHERE id=:id"),{"id":job}).one()
        check(state.status=="needs_review" and state.report==report and state.report_sha256==sha256(report),
              "Report, digest and terminal state committed together")
        other_lease=repo.claim_next(c,job_id=other,profile="other")
        c.execute(text("UPDATE evaluation_jobs SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE id=:id"),{"id":other})
        check(repo.recover_expired(c,job_id=job,profile="continuous-v1",delay_seconds=0)=={"requeued":0,"failed":0},
              "Targeted recovery does not modify unrelated lease")
        check(repo.recover_expired(c,job_id=other,profile="other",delay_seconds=0)=={"requeued":1,"failed":0},
              "Expired lease recovered")
        c.execute(text("DELETE FROM ingestion_jobs WHERE id=:id"),{"id":j})
        c.execute(text("DELETE FROM document_versions WHERE id=:id"),{"id":v})
        check(c.execute(text("SELECT count(*) FROM evaluation_jobs")).scalar_one()==0,"Deletion cascades report and jobs")

def main():
    load_dotenv(dotenv_path=ROOT/".env",override=False)
    from app.db.database import engine as application
    url=application.url
    name="cybershield_evalworker_"+uuid4().hex
    if not url.username or name==url.database: raise RuntimeError("Unsafe test database")
    owner='"'+url.username.replace('"','""')+'"'
    created=False; engine=None
    try:
        admin("postgres",f'CREATE DATABASE "{name}" OWNER {owner}')
        created=True
        engine=create_engine(url.set(database=name),pool_pre_ping=True)
        with engine.connect() as c:
            if c.execute(text("SELECT current_database()")).scalar_one()!=name: raise RuntimeError("Unsafe test target")
        exercise(engine)
        print("EVALUATION WORKER DATABASE TEST PASSED")
    finally:
        if engine is not None: engine.dispose()
        if created:
            admin("postgres",f'DROP DATABASE "{name}" WITH (FORCE)')
            print("Temporary database removed.")
        application.dispose()
if __name__=="__main__": main()
