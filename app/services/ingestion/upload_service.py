"""Queue a staged document version and durable job in one transaction."""
import logging
from uuid import uuid4, UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from app.db.database import engine
from app.schemas.document_upload import UploadAccepted, UploadMetadata
from app.services.ingestion.upload_config import UploadConfig
from app.services.ingestion.upload_errors import UploadFailure
from app.services.ingestion.upload_storage import store_pdf

logger = logging.getLogger(__name__)
# Shared with the original staged importer. Do not run other writers that ignore this lock.
INGESTION_LOCK = 72415876319001


def queue_upload(meta: UploadMetadata, file, filename: str, content_type: str,
                 admin_id: UUID, cfg: UploadConfig) -> UploadAccepted:
    stored = store_pdf(file, filename, content_type, cfg)
    commit_started = False
    try:
        with engine.connect() as conn:
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                conn.execute(text("SET LOCAL statement_timeout = '10s'"))
                conn.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': INGESTION_LOCK})
                params = meta.model_dump()
                src = conn.execute(text('SELECT id FROM knowledge_sources WHERE id=:source_id AND is_active FOR UPDATE'), params).scalar_one_or_none()
                if src is None:
                    raise UploadFailure('knowledge_source_not_found')
                duplicate = conn.execute(text('SELECT id FROM document_versions WHERE content_hash=:sha LIMIT 1'), {'sha': stored.content_hash}).first()
                if duplicate is not None:
                    raise UploadFailure('duplicate_document_content')
                docs = conn.execute(text('''SELECT id,title,source_url,document_type,language,jurisdiction,is_active FROM documents
                    WHERE source_id=:source_id AND (title=:title OR source_url=:source_url) FOR UPDATE'''), params).mappings().all()
                if len(docs) > 1:
                    raise UploadFailure('document_metadata_conflict')
                if docs:
                    row = docs[0]
                    if not row['is_active'] or row['document_type'] != 'pdf' or any(row[k] != params[k] for k in ('title','source_url','language','jurisdiction')):
                        raise UploadFailure('document_metadata_conflict')
                    doc_id = row['id']
                else:
                    doc_id = uuid4()
                    conn.execute(text('''INSERT INTO documents(id,source_id,title,source_url,document_type,language,jurisdiction,is_active)
                        VALUES (:id,:source_id,:title,:source_url,'pdf',:language,:jurisdiction,true)'''), {**params,'id':doc_id})
                version = conn.execute(text('SELECT coalesce(max(version_number),0)+1 FROM document_versions WHERE document_id=:id'), {'id':doc_id}).scalar_one()
                version_id, job_id = uuid4(), uuid4()
                conn.execute(text('''INSERT INTO document_versions(id,document_id,version_number,content_hash,storage_key,source_url,file_size_bytes,publication_date,fetched_at,page_count,status,is_current)
                    VALUES (:id,:doc,:version,:sha,:storage_key,:source_url,:size,:publication_date,now(),:pages,'pending',false)'''),
                    {**params,'id':version_id,'doc':doc_id,'version':version,'sha':stored.content_hash,'storage_key':stored.storage_key,'size':stored.file_size_bytes,'pages':stored.page_count})
                conn.execute(text('''INSERT INTO ingestion_jobs(id,version_id,requested_by,status,attempt_count) VALUES (:id,:version,:admin,'queued',0)'''), {'id':job_id,'version':version_id,'admin':admin_id})
                response = UploadAccepted(document_id=doc_id, version_id=version_id, job_id=job_id,
                    version_number=version, content_hash=stored.content_hash, file_size_bytes=stored.file_size_bytes, page_count=stored.page_count)
                # Leaving transaction context attempts commit. A lost commit acknowledgement
                # is ambiguous; do not delete a file that could be referenced by committed rows.
                commit_started = True
        logger.info('ingestion_upload_queued job_id=%s version_id=%s bytes=%d pages=%d', job_id, version_id, stored.file_size_bytes, stored.page_count)
        return response
    except SQLAlchemyError:
        logger.warning('ingestion_upload_database_failed commit_may_have_started=%s', commit_started)
        raise UploadFailure('ingestion_upload_unavailable') from None
    finally:
        if not commit_started:
            try:
                stored.path.unlink(missing_ok=True)
            except OSError:
                logger.warning('ingestion_upload_cleanup_failed')
