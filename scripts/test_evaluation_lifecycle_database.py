"""Local disposable PostgreSQL + ASGI integration. No model calls or live DB writes."""
from pathlib import Path
from threading import Event
from uuid import uuid4
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from scripts.test_evaluation_enqueue_database import admin, check, exercise as exercise_enqueue
from scripts.test_evaluation_worker_database import migrate
from scripts.evaluation_integration_fixture import SyntheticEvaluation

ROOT=Path(__file__).resolve().parents[1]
BASE="/api/v1/admin/evaluation/jobs"

def exercise(engine):
    from app.services.evaluation.worker_queue import run_one
    from app.services.evaluation.worker_contract import WorkerOptions
    from app.services.evaluation.admin_service import EvaluationAdminService
    from app.api.routes.admin_evaluation_factory import evaluation_router
    # The prior real finalizer test builds a minimal ingestion schema and leaves
    # one committed, queued evaluation. Extend only that disposable schema.
    exercise_enqueue(engine)
    with engine.begin() as conn:
        migrate(conn,"b41a0701c001_evaluation_report.py")
        conn.execute(text("ALTER TABLE documents ADD COLUMN title text NOT NULL DEFAULT 'Synthetic lifecycle document'"))
        conn.execute(text("ALTER TABLE knowledge_sources ADD COLUMN name text NOT NULL DEFAULT 'Synthetic test source'"))
        conn.execute(text("ALTER TABLE document_versions ADD COLUMN version_number integer NOT NULL DEFAULT 1"))
        job=conn.execute(text("SELECT id,version_id FROM evaluation_jobs")).mappings().one()

    # Simulated authentication to isolate the HTTP routing and authorization
    # boundary from the production user database. Real JWT checked via Swagger.
    def auth(authorization: str|None=Header(None)):
        if authorization is None: raise HTTPException(401)
        if authorization!="Bearer integration-admin": raise HTTPException(403)
        return True
    service=EvaluationAdminService(engine)
    app=FastAPI()
    app.include_router(evaluation_router(auth,service),prefix="/api/v1")
    headers={"Authorization":"Bearer integration-admin"}
    detail=BASE+"/"+str(job["id"])
    def get(client,path,status=200,auth_headers=headers):
        res=client.get(path,headers=auth_headers)
        check(res.status_code==status,f"{path} returned {status}")
        return res.json()

    with TestClient(app) as client:
        for path in (BASE,BASE+"/summary",detail,detail+"/report"):
            get(client,path,401,{})
            get(client,path,403,{"Authorization":"Bearer integration-user"})
        queued=get(client,detail)
        check(queued["status"]=="queued" and not queued["has_report"],"Queued job is visible without report")
        check(get(client,detail+"/report",409)["error_code"]=="evaluation_report_not_ready","Queued report is unavailable")
        check(get(client,BASE+"/summary")["counts"]["queued"]==1,"Queued status count reconciles")

        live=SyntheticEvaluation(job["version_id"],uuid4())
        options=WorkerOptions(target_count=3,regression_count=3,delay=0)
        check(run_one(engine,options,live,Event(),job_id=job["id"])=="needs_review",
              "Real worker claims, heartbeats, pins and persists synthetic report")
        finished=get(client,detail)
        check(finished["status"]=="needs_review" and finished["attempt_count"]==1 and finished["has_report"],
              "Terminal job metadata visible")
        report=get(client,detail+"/report")
        check(report["integrity_verified"] and report["stored_report_sha256"]==finished["report_sha256"],
              "Canonical JSONB round-trip and stored digest reconcile")
        check(report["target"]["summary"]["semantically_evaluated"]==3 and len(report["regression"]["pairs"])==3,
              "Three target questions and three paired regressions")
        check(report["evaluation_model_usage"]["known"]["input_tokens"]==finished["summary"]["known_input_tokens"],
              "Token summary matches report")
        check("inputs" not in report and "lease_token" not in finished,"Internal fields omitted")
        page=get(client,BASE+"?status=needs_review&limit=1")
        counts=get(client,BASE+"/summary")
        check(page["total"]==counts["counts"]["needs_review"]==counts["reports_available"]==1,
              "List, counts and detail reconcile")
        check(run_one(engine,options,live,Event(),job_id=job["id"])=="idle","Terminal job not executed twice")
        with engine.begin() as conn:
            check(conn.execute(text("SELECT is_current FROM document_versions WHERE id=:v"),
                               {"v":job["version_id"]}).scalar_one() is False,"Evaluation does not publish document")
            conn.execute(text("UPDATE evaluation_jobs SET report=jsonb_set(report,'{elapsed_ms}','123456789'::jsonb) WHERE id=:id"),
                         {"id":job["id"]})
        check(get(client,detail+"/report",503)["error_code"]=="evaluation_report_integrity_error",
              "Corrupted report fails closed")
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM document_chunks WHERE version_id=:v"),{"v":job["version_id"]})
            conn.execute(text("DELETE FROM ingestion_jobs WHERE version_id=:v"),{"v":job["version_id"]})
            conn.execute(text("DELETE FROM document_versions WHERE id=:v"),{"v":job["version_id"]})
        get(client,detail,404)
        check(get(client,BASE+"/summary")["total"]==0,"Version deletion cascades evaluation job")

def main():
    load_dotenv(dotenv_path=ROOT/".env",override=False)
    from app.db.database import engine as application_engine
    url=application_engine.url
    # Only the local compose mapping used by this project is supported.
    if url.host not in {"localhost","127.0.0.1","::1"} or url.port!=55433 or not url.username:
        raise RuntimeError("Refusing non-local database configuration; expected local Docker PostgreSQL port 55433")
    name="cybershield_evale2e_"+uuid4().hex
    if url.database==name: raise RuntimeError("Unsafe test database name")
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
        print("CONTINUOUS EVALUATION LIFECYCLE VERIFIED")
    finally:
        if test_engine is not None: test_engine.dispose()
        if created:
            admin("postgres",f'DROP DATABASE "{name}" WITH (FORCE)')
            print("Temporary database removed.")
        application_engine.dispose()

if __name__=="__main__":
    main()
