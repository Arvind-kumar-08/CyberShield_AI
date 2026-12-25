"""Index an explicitly approved preparation preview without publishing it."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from threading import Event, Thread
from uuid import uuid4

from app.services.embeddings.gemini_embedder import (
    DIMENSION, FORMAT_VERSION, MODEL, document_input, validate_vector,
)
from app.services.ingestion.document_preparation import (
    PreparationError, source_path, validate_artifacts,
)

class IndexingError(RuntimeError):
    pass

@dataclass(frozen=True)
class ApprovedPreview:
    run_id: str
    chunks_sha256: str
    omitted_pages: tuple[int, ...]
    rows: list[dict]


def load_preview(project, item, run_id, expected_sha256, reviewed_pages):
    if not re.fullmatch(r'[0-9a-f]{32}', run_id):
        raise IndexingError('invalid_run_id')
    if not re.fullmatch(r'[0-9a-f]{64}', expected_sha256):
        raise IndexingError('invalid_expected_hash')
    project = project.resolve()
    source_path(project, item)
    run = project / 'data' / 'knowledge_base' / 'processing' / str(item.version_id) / run_id
    try:
        summary_path = run / 'preparation_summary.json'
        if run.resolve() != run or summary_path.resolve() != summary_path:
            raise IndexingError('invalid_preview_path')
        summary = json.loads(summary_path.read_text(encoding='utf-8'))
        mode = summary.get('mode')
        if mode not in ('mixed', 'scanned'):
            raise IndexingError('invalid_preview_mode')
        for path in (
            run/'extraction'/item.content_hash/mode/'full'/'manifest.json',
            run/'extraction'/item.content_hash/mode/'full'/'document.json',
            run/'chunking'/'chunking_report.json',
            run/'chunking'/'chunks.jsonl', run/'chunking'/'rejected.jsonl',
        ):
            if path.resolve() != path:
                raise IndexingError('invalid_preview_path')
        if summary.get('version_id') != str(item.version_id) or summary.get('run_id') != run_id:
            raise IndexingError('preview_identity_mismatch')
        checked = validate_artifacts(run, item, mode)
        if any(summary.get(k) != v for k, v in checked.items()):
            raise IndexingError('preview_summary_mismatch')
        if not checked['quality_gate_passed']:
            raise IndexingError('structural_gate_failed')
        if checked['chunks_sha256'] != expected_sha256:
            raise IndexingError('preview_hash_mismatch')
        if sorted(set(reviewed_pages)) != checked['pages_without_chunks']:
            raise IndexingError('omitted_page_review_mismatch')
        # Embed the exact approved bytes, rather than opening the file again later.
        data = (run/'chunking'/'chunks.jsonl').read_bytes()
        if hashlib.sha256(data).hexdigest() != expected_sha256:
            raise IndexingError('preview_hash_mismatch')
        rows = [json.loads(line) for line in data.decode('utf-8').splitlines() if line.strip()]
        if len(rows) != checked['accepted_chunks']:
            raise IndexingError('chunk_count_mismatch')
        for row in rows:
            if (row.get('section_title') is not None and not isinstance(row['section_title'], str)
                or 'embedding' in row or 'embedding_model' in row or 'embedding' in row['metadata']):
                raise IndexingError('invalid_embedding_candidate')
        return ApprovedPreview(run_id, expected_sha256, tuple(checked['pages_without_chunks']), rows)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, PreparationError) as exc:
        raise IndexingError('invalid_preview_artifacts') from None


def embed_preview(preview, embedder, *, batch_size=8, check=lambda: None, progress=lambda n,total: None):
    if type(batch_size) is not int or not 1 <= batch_size <= 32:
        raise IndexingError('invalid_batch_size')
    output = []
    for offset in range(0, len(preview.rows), batch_size):
        check()
        batch = preview.rows[offset:offset+batch_size]
        vectors = embedder.embed_documents(batch)
        check()
        if len(vectors) != len(batch):
            raise IndexingError('embedding_count_mismatch')
        for row, vector in zip(batch, vectors):
            output.append({
                **row, 'embedding': validate_vector(vector), 'embedding_model': MODEL,
                'metadata': {
                    **row['metadata'],
                    'embedding': {
                        'dimension': DIMENSION, 'input_format': FORMAT_VERSION,
                        'input_sha256': hashlib.sha256(document_input(
                            row['content'], row.get('section_title')).encode('utf-8')).hexdigest(),
                    },
                    'ingestion_preview': {
                        'run_id': preview.run_id, 'chunks_sha256': preview.chunks_sha256,
                        'omitted_pages_reviewed': list(preview.omitted_pages),
                        'review_scope': 'omitted_pages_only',
                    },
                },
            })
        progress(len(output), len(preview.rows))
    return output


class LeaseHeartbeat:
    """Keep lease live while sync provider runs, using separate short transactions."""
    def __init__(self, engine, lease, interval=30):
        self.engine, self.lease, self.interval = engine, lease, interval
        self.stop = Event()
        self.failed = Event()
        self.thread = Thread(target=self._run, name='ingestion-heartbeat', daemon=True)

    def _run(self):
        from sqlalchemy import text
        from app.services.ingestion.job_repository import heartbeat
        while not self.stop.wait(self.interval):
            try:
                with self.engine.begin() as conn:
                    conn.execute(text("SET LOCAL statement_timeout = '5000ms'"))
                    heartbeat(conn, self.lease)
            except Exception:
                self.failed.set()
                return

    def check(self):
        if self.failed.is_set():
            raise IndexingError('heartbeat_failed')

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join()


def finalize(conn, lease, item, preview, rows):
    """Caller must commit the whole transaction or roll it entirely back."""
    from sqlalchemy import text
    from app.services.ingestion.job_repository import require_live_lease
    require_live_lease(conn, lease)
    if lease.version_id != item.version_id or len(rows) != len(preview.rows) or not rows:
        raise IndexingError('finalization_identity_mismatch')
    params = {'version': item.version_id, 'job': lease.job_id, 'token': lease.lease_token}
    version = conn.execute(text("""
        SELECT v.storage_key,v.content_hash,v.file_size_bytes,v.page_count
        FROM document_versions v JOIN documents d ON d.id=v.document_id
        JOIN knowledge_sources ks ON ks.id=d.source_id
        WHERE v.id=:version AND v.status='processing' AND NOT v.is_current
          AND d.is_active AND ks.is_active
        FOR UPDATE OF v,d,ks
    """), params).mappings().one_or_none()
    if version is None or any(version[k] != getattr(item,k) for k in (
            'storage_key','content_hash','file_size_bytes','page_count')):
        raise IndexingError('document_state_changed')
    actual_type = conn.execute(text("""SELECT format_type(atttypid,atttypmod)
        FROM pg_attribute WHERE attrelid=to_regclass('document_chunks')
        AND attname='embedding' AND NOT attisdropped""")).scalar_one_or_none()
    if actual_type != f'vector({DIMENSION})':
        raise IndexingError('embedding_schema_mismatch')
    if conn.execute(text('SELECT count(*) FROM document_chunks WHERE version_id=:version'),params).scalar_one():
        raise IndexingError('version_already_has_chunks')
    values = []
    for original, row in zip(preview.rows, rows):
        if any(row[k] != original[k] for k in (
                'chunk_index','content','page_start','page_end','token_count','pipeline_version')):
            raise IndexingError('embedded_chunk_mismatch')
        if row.get('section_title') != original.get('section_title') or row['embedding_model'] != MODEL:
            raise IndexingError('embedded_chunk_mismatch')
        values.append({
            'id': uuid4(), 'version':item.version_id, 'idx':row['chunk_index'],
            'content':row['content'], 'section':row.get('section_title'),
            'start':row['page_start'], 'end':row['page_end'], 'tokens':row['token_count'],
            'model':MODEL, 'pipeline':row['pipeline_version'],
            'embedding':json.dumps(validate_vector(row['embedding']),allow_nan=False),
            'metadata':json.dumps(row['metadata'],ensure_ascii=False,allow_nan=False),
        })
    conn.execute(text(f"""INSERT INTO document_chunks
        (id,version_id,chunk_index,content,section_title,page_start,page_end,token_count,
         embedding,embedding_model,pipeline_version,metadata)
        VALUES (:id,:version,:idx,:content,:section,:start,:end,:tokens,
         CAST(:embedding AS vector({DIMENSION})),:model,:pipeline,CAST(:metadata AS jsonb))"""),values)
    verified = conn.execute(text("""SELECT count(*) FROM document_chunks
        WHERE version_id=:version AND embedding_model=:model
        AND vector_dims(embedding)=:dimension AND search_vector IS NOT NULL
        AND metadata #>> '{embedding,input_format}'=:format
        AND metadata #>> '{ingestion_preview,chunks_sha256}'=:digest"""),
        {**params,'model':MODEL,'dimension':DIMENSION,'format':FORMAT_VERSION,
         'digest':preview.chunks_sha256}).scalar_one()
    if verified != len(rows):
        raise IndexingError('stored_chunk_count_mismatch')
    if conn.execute(text("""UPDATE document_versions SET status='ready'
        WHERE id=:version AND status='processing' AND NOT is_current"""),params).rowcount != 1:
        raise IndexingError('version_transition_failed')
    # Check expiry again before committing the terminal update.
    if conn.execute(text("""UPDATE ingestion_jobs SET status='succeeded',error_code=NULL,
        lease_token=NULL,lease_expires_at=NULL,finished_at=clock_timestamp(),updated_at=clock_timestamp()
        WHERE id=:job AND status='running' AND lease_token=:token
        AND lease_expires_at>clock_timestamp()"""),params).rowcount != 1:
        raise IndexingError('job_transition_failed')
    # Phase 41.6: enqueue in the same transaction as chunk and status writes.
    from app.services.evaluation.job_repository import enqueue
    enqueue(conn, item.version_id)
    return verified
