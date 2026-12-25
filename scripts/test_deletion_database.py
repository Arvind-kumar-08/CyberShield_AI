"""Verify deletion policy and actual PostgreSQL DDL in a rollback-only transaction."""
from pathlib import Path
from uuid import uuid4
from hashlib import sha256

def check(ok,message):
    if not ok: raise RuntimeError(message)
    print("[PASS]",message)

def main():
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[1]/".env",override=False)
    from sqlalchemy import text
    from app.db.database import engine
    from app.services.knowledge_base import deletion_repository as repo
    from app.services.knowledge_base.source_repository import create_source
    from app.schemas.knowledge_sources import SourceCreate
    from app.services.retrieval.snapshot_corpus import load_scope
    from app.services.ingestion.job_repository import claim_next,fail_job

    scope=repo.snapshot_ids(load_scope())
    source=None
    doc_ids=[]
    job_ids=[]
    def conflict(fn,code):
        try: fn()
        except repo.DeleteFailure as exc: check(exc.code==code,code)
        else: raise RuntimeError("Expected "+code)
    try:
        with engine.connect() as conn:
            tx=conn.begin()
            try:
                conn.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
                repo.begin_delete(conn)
                protected_id=next(iter(scope))
                protected_doc=conn.execute(text("SELECT document_id FROM document_versions WHERE id=:id"),{"id":protected_id}).scalar_one()
                conflict(lambda:repo.delete(conn,"document",protected_doc,scope),"delete_snapshot_protected")
                admin=conn.execute(text("SELECT id FROM users WHERE role='admin' AND is_active LIMIT 1")).scalar_one_or_none()
                if admin is None: raise RuntimeError("An active admin is required")
                source=create_source(conn,SourceCreate(name="Delete rollback "+uuid4().hex,website_url="https://example.invalid"))["id"]
                for i in range(2):
                    doc,ver,job=uuid4(),uuid4(),uuid4()
                    doc_ids.append(doc);job_ids.append(job)
                    p=dict(doc=doc,ver=ver,job=job,source=source,admin=admin,title="Rollback "+doc.hex,
                           url="https://example.invalid/"+doc.hex,sha=sha256(ver.bytes).hexdigest(),
                           key="data/knowledge_base/uploads/"+ver.hex+".pdf")
                    conn.execute(text("""INSERT INTO documents(id,source_id,title,source_url,document_type,language,jurisdiction,is_active)
                        VALUES (:doc,:source,:title,:url,'pdf','en','IN',true)"""),p)
                    conn.execute(text("""INSERT INTO document_versions(id,document_id,version_number,content_hash,storage_key,
                        source_url,file_size_bytes,fetched_at,page_count,status,is_current)
                        VALUES (:ver,:doc,1,:sha,:key,:url,100,now(),2,'pending',false)"""),p)
                    conn.execute(text("""INSERT INTO ingestion_jobs(id,version_id,requested_by,status,attempt_count)
                        VALUES (:job,:ver,:admin,'queued',0)"""),p)
                conflict(lambda:repo.delete(conn,"document",doc_ids[0],scope),"delete_ingestion_in_progress")
                for job in job_ids:
                    lease=claim_next(conn,job_id=job)
                    fail_job(conn,lease,error_code="prepare_failed")
                conflict(lambda:repo.delete(conn,"source",source,scope),"source_has_documents")
                # Clone an existing valid chunk into a synthetic version to verify
                # that the delete removes real chunk rows, without an embedding call.
                ver=conn.execute(text("SELECT version_id FROM ingestion_jobs WHERE id=:id"),{"id":job_ids[0]}).scalar_one()
                chunk=uuid4()
                conn.execute(text("""INSERT INTO document_chunks
                    (id,version_id,chunk_index,content,section_title,page_start,page_end,token_count,
                     embedding,embedding_model,pipeline_version,metadata)
                    SELECT :chunk,:ver,0,content,section_title,1,1,token_count,
                           embedding,embedding_model,pipeline_version,metadata
                    FROM document_chunks WHERE version_id=:protected LIMIT 1"""),
                    {"chunk":chunk,"ver":ver,"protected":protected_id})
                check(conn.execute(text("SELECT count(*) FROM document_chunks WHERE id=:id"),{"id":chunk}).scalar_one()==1,
                      "Synthetic chunk inserted")
                # Simulate a completed ingestion for this synthetic version.
                conn.execute(text("UPDATE document_versions SET status='ready' WHERE id=:id"),{"id":ver})
                conn.execute(text("UPDATE ingestion_jobs SET status='succeeded',error_code=NULL WHERE id=:id"),{"id":job_ids[0]})
                repo.delete(conn,"document",doc_ids[0],scope)
                check(conn.execute(text("SELECT count(*) FROM document_chunks WHERE id=:id"),{"id":chunk}).scalar_one()==0,"Chunk removed")
                for table,key in (("documents",doc_ids[0]),("document_versions",ver),("ingestion_jobs",job_ids[0])):
                    check(conn.execute(text(f"SELECT count(*) FROM {table} WHERE id=:id"),{"id":key}).scalar_one()==0,table+" removed")
                conflict(lambda:repo.delete(conn,"document",doc_ids[0],scope),"document_not_found")
                conflict(lambda:repo.delete(conn,"source",source,scope),"source_has_documents")
                repo.delete(conn,"document",doc_ids[1],scope)
                repo.delete(conn,"source",source,scope)
                check(conn.execute(text("SELECT count(*) FROM knowledge_sources WHERE id=:id"),{"id":source}).scalar_one()==0,
                      "Empty source removed")
                conflict(lambda:repo.delete(conn,"source",source,scope),"source_not_found")
            finally: tx.rollback()
        with engine.connect() as conn:
            check(conn.execute(text("SELECT count(*) FROM knowledge_sources WHERE id=:id"),{"id":source}).scalar_one()==0,
                  "Rollback removed synthetic source")
        print("DELETION DB CHECK PASSED — no committed changes or provider calls.")
    finally: engine.dispose()

if __name__=="__main__": main()
