"""Read-only smoke verification against an existing completed worker job."""
import argparse
import json
from pathlib import Path
from uuid import UUID
from dotenv import load_dotenv

ROOT=Path(__file__).resolve().parents[1]
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--job-id",type=UUID,required=True)
    a=p.parse_args()
    load_dotenv(dotenv_path=ROOT/".env",override=False)
    from app.db.database import engine
    from app.services.evaluation.admin_service import EvaluationAdminService
    from app.services.evaluation.admin_repository import EvaluationReadError
    from app.schemas.admin_evaluation import JobView,JobPage,JobSummary
    svc=EvaluationAdminService(engine)
    try:
        job=JobView.model_validate(svc.get(a.job_id))
        page=JobPage.model_validate(svc.list(version_id=job.version_id,limit=100))
        counts=JobSummary.model_validate(svc.summary(version_id=job.version_id))
        report=svc.report(a.job_id)
        assert job.has_report and report.job_id==str(job.id)
        assert counts.total==sum(counts.counts.model_dump().values()) and counts.reports_available>=1
        # Calls are separate snapshots; do not assert global count equality under concurrent updates.
        assert page.total>=1 and any(x.id==job.id for x in page.items), "Existing job not found in first 100 version jobs"
        print(json.dumps({"job_id":str(job.id),"status":job.status,"attempt_count":job.attempt_count,
                          "integrity_verified":report.integrity_verified,
                          "target_questions":len(report.target.results),
                          "regression_pairs":len(report.regression.pairs),
                          "summary":job.summary,"regression":report.regression.summary.model_dump(mode="json")},indent=2))
        print("EVALUATION ADMIN DATABASE READS VERIFIED")
    except EvaluationReadError as exc:
        p.exit(1,"Verification stopped: "+exc.code+"\n")
    finally:engine.dispose()
if __name__=="__main__":main()
