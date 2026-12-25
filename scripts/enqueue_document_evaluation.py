"""Explicit single-version backfill; dry-run by default, no model calls."""
import argparse
import json
from pathlib import Path
from uuid import UUID
from sqlalchemy import text
from dotenv import load_dotenv
from app.services.evaluation.job_contract import DEFAULT_PROFILE, EvaluationJobConflict
from app.services.evaluation.job_repository import enqueue

def preview(conn, version_id):
    row = conn.execute(text("""SELECT v.id AS version_id,v.status AS version_status,
        v.is_current,d.is_active AS document_active,s.is_active AS source_active,
        j.id AS ingestion_job_id,j.status AS ingestion_status,
        e.id AS evaluation_job_id,e.status AS evaluation_status
        FROM document_versions v JOIN documents d ON d.id=v.document_id
        JOIN knowledge_sources s ON s.id=d.source_id
        LEFT JOIN ingestion_jobs j ON j.version_id=v.id
        LEFT JOIN evaluation_jobs e ON e.version_id=v.id AND e.profile=:profile AND e.run_key='initial'
        WHERE v.id=:version"""), {"version":version_id,"profile":DEFAULT_PROFILE}).mappings().one_or_none()
    if row is None:
        raise EvaluationJobConflict("Version not found")
    result=dict(row)
    if (row["version_status"] not in ("ready","published") or not row["document_active"]
        or not row["source_active"] or (row["ingestion_job_id"] is not None and row["ingestion_status"]!="succeeded")):
        raise EvaluationJobConflict("Version is not successfully indexed and active")
    result["profile"]=DEFAULT_PROFILE
    result["run_key"]="initial"
    result["action"]="already_exists" if row["evaluation_job_id"] else "would_enqueue"
    return result

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version-id",required=True,type=UUID)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    load_dotenv(dotenv_path=Path(__file__).resolve().parents[1]/".env", override=False)
    from app.db.database import engine
    try:
        try:
            with engine.begin() as conn:
                result=preview(conn,args.version_id)
                if args.apply:
                    job_id,created=enqueue(conn,args.version_id)
                    result=preview(conn,args.version_id)
                    result.update(action="enqueued" if created else "already_exists",
                                  evaluation_job_id=job_id)
                result["dry_run"]=not args.apply
            print(json.dumps(result,default=str,indent=2))
        except EvaluationJobConflict as exc:
            parser.exit(1,"Enqueue refused: "+str(exc)+"\n")
    finally:
        engine.dispose()

if __name__=="__main__": main()
