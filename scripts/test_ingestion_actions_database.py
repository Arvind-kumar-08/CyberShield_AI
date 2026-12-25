"""Rollback-only queue transition verification; no PDF, OCR, or provider needed."""
from pathlib import Path
from uuid import uuid4
from hashlib import sha256

def check(ok, message):
    if not ok: raise RuntimeError(message)
    print("[PASS]",message)

def main():
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[1]/".env",override=False)
    from app.db.database import engine
    from sqlalchemy import text
    from app.services.ingestion.job_actions import read_state, retry_transition, review_state, retry_state, ActionFailure
    from app.services.ingestion.worker_repository import approve_review, item_from_row, PreviewRef, record_preview, retry_or_fail
    from app.services.ingestion.job_repository import claim_next, fail_job
    from app.services.ingestion.upload_service import INGESTION_LOCK
    doc,ver,job=uuid4(),uuid4(),uuid4()
    try:
        with engine.connect() as conn:
            tx=conn.begin()
            try:
                conn.execute(text("SET LOCAL lock_timeout='5s'"))
                conn.execute(text("SET LOCAL statement_timeout='10s'"))
                conn.execute(text("SELECT pg_advisory_xact_lock(:key)"),{"key":INGESTION_LOCK})
                source=conn.execute(text("SELECT id FROM knowledge_sources WHERE is_active LIMIT 1")).scalar_one_or_none()
                admin=conn.execute(text("SELECT id FROM users WHERE role='admin' AND is_active LIMIT 1")).scalar_one_or_none()
                if not source or not admin: raise RuntimeError("An active source and admin are required")
                p=dict(doc=doc,ver=ver,job=job,admin=admin,source=source,title="Rollback test "+doc.hex,
                       url="https://example.invalid/"+doc.hex,sha=sha256(ver.bytes).hexdigest(),
                       key="data/knowledge_base/uploads/"+ver.hex+".pdf")
                conn.execute(text("""INSERT INTO documents(id,source_id,title,source_url,document_type,language,jurisdiction,is_active)
                    VALUES (:doc,:source,:title,:url,'pdf','en','IN',true)"""),p)
                conn.execute(text("""INSERT INTO document_versions(id,document_id,version_number,content_hash,storage_key,
                    source_url,file_size_bytes,fetched_at,page_count,status,is_current)
                    VALUES (:ver,:doc,1,:sha,:key,:url,100,now(),2,'pending',false)"""),p)
                conn.execute(text("""INSERT INTO ingestion_jobs(id,version_id,requested_by,status,attempt_count)
                    VALUES (:job,:ver,:admin,'queued',0)"""),p)
                lease=claim_next(conn,job_id=job)
                ref=PreviewRef(uuid4().hex,"a"*64,(2,),True)
                check(record_preview(conn,lease,ref)=="awaiting_review","Review pause")
                state=read_state(conn,job,lock=True)
                check(review_state(state)==ref,"Exact review identity")
                approve_review(conn,job,item_from_row(state),ref)
                queued=read_state(conn,job)
                check(queued["job_status"]=="queued" and queued["preview_approved_at"] is not None,"Approval queues job")
                lease=claim_next(conn,job_id=job)
                fail_job(conn,lease,error_code="embedding_failed")
                failed=read_state(conn,job,lock=True)
                check(retry_state(failed).approved,"Eligible failure retains approval")
                retry_transition(conn,failed)
                after=read_state(conn,job)
                check(after["job_status"]=="queued" and after["version_status"]=="pending" and after["attempt_count"]==0,"Retry restores queue")
                check(after["preview_chunks_sha256"]==ref.digest and after["preview_approved_at"]==queued["preview_approved_at"],"Retry preserves exact approval")
                lease=claim_next(conn,job_id=job)
                fail_job(conn,lease,error_code="validate_preview_failed")
                try: retry_state(read_state(conn,job,lock=True))
                except ActionFailure: print("[PASS] Permanent failure not retryable")
                else: raise RuntimeError("Permanent failure retry accepted")
            finally:
                tx.rollback()
        with engine.connect() as conn:
            check(conn.execute(text("SELECT count(*) FROM ingestion_jobs WHERE id=:id"),{"id":job}).scalar_one()==0,"Rollback removed test job")
        print("INGESTION ACTIONS DB CHECK PASSED — no committed rows or provider calls.")
    finally:
        engine.dispose()

if __name__=="__main__":
    main()
