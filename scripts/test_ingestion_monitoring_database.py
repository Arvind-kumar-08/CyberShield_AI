"""Read-only verification against the project's existing PostgreSQL data."""
from pathlib import Path
from uuid import uuid4

from app.schemas.admin_ingestion_jobs import JobPage, JobSummary, JobView
from app.services.ingestion import job_monitoring_repository as repo


def check(ok, label):
    if not ok:
        raise RuntimeError(label)
    print("[PASS]", label)


def main():
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[1]/".env", override=False)
    from app.db.database import engine
    from sqlalchemy import text

    try:
        with engine.begin() as conn:
            conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '10000ms'"))
            expected = {r["status"]: r["n"] for r in conn.execute(text(
                "SELECT status,count(*) AS n FROM ingestion_jobs GROUP BY status")).mappings()}
            summary = JobSummary.model_validate(repo.summarize_jobs(conn))
            check(summary.total == sum(expected.values()), "Total ingestion jobs")
            check(summary.counts.model_dump() == {s:expected.get(s,0) for s in repo.STATUSES}, "All status totals")
            expired = conn.execute(text("SELECT count(*) FROM ingestion_jobs WHERE status='running' AND lease_expires_at<=transaction_timestamp()")).scalar_one()
            check(summary.expired_running == expired, "Expired running leases")
            page=JobPage.model_validate(repo.list_jobs(conn,limit=10))
            check(page.total==summary.total and len(page.items)==min(summary.total,10),"Page size and total")
            check(page.observed_at==summary.observed_at,"Shared observation time")
            for status in repo.STATUSES:
                p=JobPage.model_validate(repo.list_jobs(conn,status=status,limit=1))
                check(p.total==expected.get(status,0) and all(j.status==status for j in p.items),f"Filter {status}")
            p=JobPage.model_validate(repo.list_jobs(conn,lease_expired=True,limit=10))
            check(p.total==expired and all(j.lease_expired for j in p.items),"Expired lease filter")
            p=JobPage.model_validate(repo.list_jobs(conn,lease_expired=False,limit=10))
            check(p.total==summary.total-expired and all(not j.lease_expired for j in p.items),"Nonexpired filter")
            if page.total>1:
                second=JobPage.model_validate(repo.list_jobs(conn,limit=1,offset=1))
                check(second.items[0].id==page.items[1].id,"Stable pagination")
            for item in page.items:
                detail=JobView.model_validate(repo.get_job(conn,item.id))
                check(detail==item,"Detail matches list")
                stored=conn.execute(text("""SELECT j.status,j.version_id,j.attempt_count,j.preview_run_id,
                          j.preview_chunks_sha256,j.preview_omitted_pages,j.preview_gate_passed,j.preview_approved_at,
                          v.document_id,v.status AS version_status,d.source_id
                    FROM ingestion_jobs j JOIN document_versions v ON v.id=j.version_id
                    JOIN documents d ON d.id=v.document_id WHERE j.id=:id"""),{"id":item.id}).mappings().one()
                check((item.status,item.version_id,item.attempt_count,item.document_id,item.version_status,item.source_id)
                      ==tuple(stored[k] for k in ("status","version_id","attempt_count","document_id","version_status","source_id")),
                      "Job/document/version linkage")
                if stored["preview_run_id"] is None:
                    check(item.preview is None,"No preview")
                else:
                    check(item.preview.model_dump()=={k:stored["preview_"+k] for k in ("run_id","chunks_sha256","omitted_pages","gate_passed","approved_at")},
                          "Stored review reference")
                scoped=JobPage.model_validate(repo.list_jobs(conn,version_id=item.version_id,document_id=item.document_id,
                                                              source_id=item.source_id))
                check(scoped.total==1 and scoped.items[0].id==item.id,"Combined filters")
                scoped_summary=JobSummary.model_validate(repo.summarize_jobs(conn,source_id=item.source_id,document_id=item.document_id))
                n=conn.execute(text("""SELECT count(*) FROM ingestion_jobs j JOIN document_versions v ON v.id=j.version_id
                                      WHERE v.document_id=:doc"""),{"doc":item.document_id}).scalar_one()
                check(scoped_summary.total==n,"Scoped summary")
            if not page.items:
                print("[SKIP] No ingestion jobs. Upload a document to exercise job-specific checks.")
            try:
                repo.get_job(conn,uuid4())
            except repo.MonitoringFailure as exc:
                check(exc.code=="ingestion_job_not_found","Missing job handling")
            else:
                raise RuntimeError("Unknown job returned")
        print("INGESTION MONITORING DB CHECK PASSED — no writes.")
    finally:
        engine.dispose()


if __name__=="__main__":
    main()
