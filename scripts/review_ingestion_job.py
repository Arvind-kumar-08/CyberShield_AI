"""Inspect one worker job, or explicitly approve omitted pages from trusted local CLI."""
import argparse
import json
from pathlib import Path
from uuid import UUID

from app.services.ingestion.preview_indexing import load_preview
from app.services.ingestion.worker_repository import read_job,item_from_row,ref_from_row,approve_review,WorkerStateError


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--job-id',type=UUID,required=True)
    p.add_argument('--approve',action='store_true')
    p.add_argument('--run-id')
    p.add_argument('--chunks-sha256')
    p.add_argument('--reviewed-pages',type=int,nargs='+')
    args=p.parse_args()
    if args.approve:
        if not (args.run_id and args.chunks_sha256 and args.reviewed_pages): p.error('Approval requires exact run ID, chunk SHA-256 and reviewed pages')
    elif args.run_id or args.chunks_sha256 or args.reviewed_pages:
        p.error('Review arguments require --approve')
    from dotenv import load_dotenv
    from sqlalchemy import text
    project=Path(__file__).resolve().parents[1]
    load_dotenv(project/'.env',override=False)
    from app.db.database import engine
    try:
        with engine.connect() as conn:
            conn.execute(text('SET TRANSACTION READ ONLY'))
            row=read_job(conn,args.job_id)
        if row is None: raise WorkerStateError('job_not_found')
        item=item_from_row(row)
        ref=ref_from_row(row)
        output={k:row[k] for k in ('job_id','version_id','job_status','version_status','is_current',
            'attempt_count','error_code','chunk_count','preview_approved_at','lease_expires_at')}
        if ref:
            output.update(run_id=ref.run_id,chunks_sha256=ref.digest,omitted_pages=ref.omitted_pages,
                quality_gate_passed=ref.gate_passed,
                artifacts=str(project/'data'/'knowledge_base'/'processing'/str(item.version_id)/ref.run_id))
        print(json.dumps(output,default=str,indent=2))
        if not args.approve: return 0
        if (row['job_status']!='awaiting_review' or not ref or not ref.gate_passed or ref.approved
            or args.run_id!=ref.run_id or args.chunks_sha256!=ref.digest
            or tuple(sorted(set(args.reviewed_pages)))!=ref.omitted_pages):
            raise WorkerStateError('review_identity_mismatch')
        load_preview(project,item,ref.run_id,ref.digest,ref.omitted_pages)
        with engine.begin() as conn:
            approve_review(conn,args.job_id,item,ref)
        print('APPROVED — job queued; the worker will reuse this preview.')
        return 0
    except Exception as exc:
        print('REVIEW STOPPED:',str(exc) if isinstance(exc,WorkerStateError) else type(exc).__name__)
        return 1
    finally: engine.dispose()

if __name__=='__main__': raise SystemExit(main())
