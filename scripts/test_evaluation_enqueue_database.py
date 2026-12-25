"""Exercise real finalizer and evaluation repository in a disposable Docker PostgreSQL DB."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import subprocess

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from alembic.migration import MigrationContext
from alembic.operations import Operations

ROOT=Path(__file__).resolve().parents[1]

def admin(database, statement):
    subprocess.run(["docker","compose","exec","-T","postgres","psql","-U","postgres",
                    "-d",database,"-v","ON_ERROR_STOP=1","-c",statement],
                   cwd=ROOT,check=True)

def check(condition,label):
    if not condition: raise AssertionError(label)
    print("[PASS]",label)

def exercise(engine):
    from app.services.ingestion.preview_indexing import finalize, ApprovedPreview
    from app.services.ingestion.job_repository import JobLease, LostLease
    from app.services.evaluation.job_repository import enqueue
    from app.services.embeddings.gemini_embedder import DIMENSION, MODEL, FORMAT_VERSION
    from dataclasses import replace
    source,doc,version,job,token=[uuid4() for _ in range(5)]
    p={"source":source,"doc":doc,"version":version,"job":job,"token":token}
    with engine.begin() as conn:
        for ddl in (
            "CREATE TABLE knowledge_sources(id uuid PRIMARY KEY,is_active boolean NOT NULL)",
            "CREATE TABLE documents(id uuid PRIMARY KEY,source_id uuid REFERENCES knowledge_sources(id),is_active boolean NOT NULL)",
            """CREATE TABLE document_versions(id uuid PRIMARY KEY,document_id uuid REFERENCES documents(id),
                status text NOT NULL,is_current boolean NOT NULL,storage_key text,content_hash char(64),file_size_bytes bigint,page_count integer)""",
            """CREATE TABLE ingestion_jobs(id uuid PRIMARY KEY,version_id uuid UNIQUE REFERENCES document_versions(id),
                status text NOT NULL,lease_token uuid,lease_expires_at timestamptz,error_code text,
                finished_at timestamptz,updated_at timestamptz)""",
            f"""CREATE TABLE document_chunks(id uuid PRIMARY KEY,version_id uuid REFERENCES document_versions(id),
                chunk_index integer,content text,section_title text,page_start integer,page_end integer,token_count integer,
                embedding vector({DIMENSION}),embedding_model text,pipeline_version text,metadata jsonb,
                search_vector tsvector GENERATED ALWAYS AS (to_tsvector('simple'::regconfig,content)) STORED)""",
        ): conn.execute(text(ddl))
        path=ROOT/"alembic/versions/b41a0201c001_evaluation_jobs.py"
        spec=importlib.util.spec_from_file_location("eval_enqueue_migration",path)
        migration=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        with Operations.context(MigrationContext.configure(conn)): migration.upgrade()
        conn.execute(text("INSERT INTO knowledge_sources VALUES (:source,true)"),p)
        conn.execute(text("INSERT INTO documents VALUES (:doc,:source,true)"),p)
        conn.execute(text("""INSERT INTO document_versions VALUES
            (:version,:doc,'processing',false,'synthetic.pdf',repeat('a',64),100,1)"""),p)
        expiry=conn.execute(text("""INSERT INTO ingestion_jobs
            (id,version_id,status,lease_token,lease_expires_at)
            VALUES (:job,:version,'running',:token,clock_timestamp()+interval '10 minutes')
            RETURNING lease_expires_at"""),p).scalar_one()
        # Deliberately reject queue inserts to prove chunks and status updates roll back.
        conn.execute(text("ALTER TABLE evaluation_jobs ADD CONSTRAINT test_reject_enqueue CHECK (false)"))
    lease=JobLease(job,version,token,1,expiry,"synthetic.pdf","a"*64,1)
    item=SimpleNamespace(version_id=version,storage_key="synthetic.pdf",content_hash="a"*64,file_size_bytes=100,page_count=1)
    original={"chunk_index":0,"content":"Synthetic defensive test content.", "page_start":1,
              "page_end":1,"token_count":5,"pipeline_version":"test", "section_title":None}
    preview=ApprovedPreview(uuid4().hex,"b"*64,(),[original])
    rows=[{**original,"embedding_model":MODEL,"embedding":[1.0]+[0.0]*(DIMENSION-1),
           "metadata":{"embedding":{"input_format":FORMAT_VERSION},
                       "ingestion_preview":{"chunks_sha256":preview.chunks_sha256}}}]
    def state(conn):
        return tuple(conn.execute(text("""SELECT v.status,v.is_current,j.status,
                 (SELECT count(*) FROM document_chunks WHERE version_id=v.id),
                 (SELECT count(*) FROM evaluation_jobs WHERE version_id=v.id)
                 FROM document_versions v JOIN ingestion_jobs j ON j.version_id=v.id
                 WHERE v.id=:version"""),p).one())
    try:
        with engine.begin() as conn:
            finalize(conn,lease,item,preview,rows)
    except IntegrityError:
        pass
    else:
        raise AssertionError("Injected enqueue failure did not fail transaction")
    with engine.begin() as conn:
        check(state(conn)==("processing",False,"running",0,0),"Enqueue failure rolls back chunks and both status transitions")
        conn.execute(text("ALTER TABLE evaluation_jobs DROP CONSTRAINT test_reject_enqueue"))
    try:
        with engine.begin() as conn:
            finalize(conn,replace(lease,lease_token=uuid4()),item,preview,rows)
    except LostLease:
        pass
    else:
        raise AssertionError("Stale lease unexpectedly finalized")
    with engine.begin() as conn:
        check(state(conn)==("processing",False,"running",0,0),"Stale lease cannot insert evaluation job")
        check(finalize(conn,lease,item,preview,rows)==1,"Real finalizer stored synthetic chunk")
        check(state(conn)==("ready",False,"succeeded",1,1),"Chunk, ready version, succeeded ingestion and queued evaluation in same transaction")
        with engine.connect() as reader:
            check(state(reader)==("processing",False,"running",0,0),"No partial state visible before commit")
    with engine.begin() as conn:
        check(state(conn)==("ready",False,"succeeded",1,1),"All state persisted together with no publication")
        e=conn.execute(text("SELECT id,ingestion_job_id,status,profile,run_key FROM evaluation_jobs")).mappings().one()
        check(e["ingestion_job_id"]==job and e["status"]=="queued" and
              e["profile"]=="continuous-v1" and e["run_key"]=="initial","Correct queue provenance and initial profile")
        check(enqueue(conn,version)==(e["id"],False),"Repeated enqueue returns same job without duplicate")

def main():
    load_dotenv(dotenv_path=ROOT/".env",override=False)
    from app.db.database import engine as application_engine
    url=application_engine.url
    # Always use a freshly generated test database, never the configured live one.
    name="cybershield_evaltest_"+uuid4().hex
    if not url.username or name==url.database:
        raise RuntimeError("Cannot determine safe test database owner")
    owner='"'+url.username.replace('"','""')+'"'
    created=False
    test_engine=None
    try:
        admin("postgres",f'CREATE DATABASE "{name}" OWNER {owner}')
        created=True
        admin(name,"CREATE EXTENSION IF NOT EXISTS vector")
        test_engine=create_engine(url.set(database=name),pool_pre_ping=True)
        with test_engine.connect() as conn:
            if conn.execute(text("SELECT current_database()")).scalar_one()!=name:
                raise RuntimeError("Unexpected database; refusing fixture writes")
        exercise(test_engine)
        print("AUTOMATIC EVALUATION ENQUEUE DATABASE TEST PASSED")
    finally:
        if test_engine is not None: test_engine.dispose()
        if created:
            admin("postgres",f'DROP DATABASE "{name}" WITH (FORCE)')
            print("Temporary database removed.")
        application_engine.dispose()

if __name__=="__main__": main()
