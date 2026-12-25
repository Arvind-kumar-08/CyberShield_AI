"""Read one queued job, prepare artifacts only. Does not claim jobs or index chunks."""
import argparse
import json
from pathlib import Path
from uuid import UUID
from dotenv import load_dotenv
from sqlalchemy import text
from app.services.ingestion.document_preparation import PreparationInput,PreparationError,prepare_document


def main():
    parser=argparse.ArgumentParser(description='Preview extraction/chunking of one queued PDF')
    parser.add_argument('--job-id',type=UUID,required=True)
    parser.add_argument('--timeout',type=int,default=1800)
    parser.add_argument('--threads',type=int,default=4)
    parser.add_argument('--mode',choices=['mixed','scanned'],default='mixed')
    args=parser.parse_args(); load_dotenv(override=False)
    from app.db.database import engine
    project=Path(__file__).resolve().parents[1]
    try:
        with engine.connect() as conn:
            # No DB transaction held while running OCR.
            conn.execute(text('SET TRANSACTION READ ONLY'))
            row=conn.execute(text('''SELECT v.id AS version_id,v.storage_key,v.content_hash,v.file_size_bytes,v.page_count
                FROM ingestion_jobs j JOIN document_versions v ON j.version_id=v.id
                WHERE j.id=:id AND j.status='queued' AND v.status='pending' AND NOT v.is_current'''),{'id':args.job_id}).mappings().one_or_none()
            if row is None: raise PreparationError('Expected queued job with pending document version')
            item=PreparationInput(**dict(row))
        print(f'Preparing queued document {item.version_id} ({item.page_count} pages)',flush=True)
        print('This may take several minutes. No embeddings or DB writes.',flush=True)
        run,summary=prepare_document(project,item,timeout_seconds=args.timeout,threads=args.threads,mode=args.mode)
        print(json.dumps(summary,indent=2)); print('Artifacts:',run)
        if not summary['quality_gate_passed']:
            print('REVIEW REQUIRED — inspect rejected.jsonl and report; no indexing permitted by preview')
            return 2
        print('PREPARATION PASSED — structural checks only; source review pending')
        return 0
    except PreparationError as exc:
        print('PREPARATION FAILED:',exc); return 1
    finally: engine.dispose()

if __name__=='__main__': raise SystemExit(main())
