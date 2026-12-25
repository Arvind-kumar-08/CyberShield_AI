"""Start a separate local worker process; stop with Ctrl+C (drain active job)."""
import argparse
import os
from pathlib import Path
import signal
from threading import Event
from uuid import UUID

from app.services.embeddings.gemini_embedder import GeminiEmbedder
from app.services.ingestion.background_worker import run_loop,emit


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--once',action='store_true')
    p.add_argument('--job-id',type=UUID,help='Only process this job; requires --once')
    p.add_argument('--poll-seconds',type=int,default=5,choices=range(1,61))
    p.add_argument('--threads',type=int,default=4,choices=range(1,17))
    p.add_argument('--timeout',type=int,default=1800)
    p.add_argument('--mode',choices=('mixed','scanned'),default='mixed')
    p.add_argument('--batch-size',type=int,default=8,choices=range(1,33))
    p.add_argument('--rpm',type=int,default=15,choices=range(1,16))
    args=p.parse_args()
    if args.job_id and not args.once: p.error('--job-id requires --once')
    if not 30<=args.timeout<=7200: p.error('--timeout must be 30–7200')
    from dotenv import load_dotenv
    project=Path(__file__).resolve().parents[1]
    load_dotenv(project/'.env',override=False)
    interpreter=project/'.venv-docling'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
    if not interpreter.is_file():
        emit('ingestion_startup_failed',error_code='docling_environment_missing')
        return 1
    from app.db.database import engine
    from sqlalchemy import text
    provider=None
    try:
        # Column check before any claim; safe failure if migration not applied.
        with engine.connect() as conn:
            conn.execute(text('SELECT preview_run_id,preview_approved_at FROM ingestion_jobs LIMIT 0'))
        provider=GeminiEmbedder(rpm=args.rpm)
        stop=Event()
        def drain(signum,frame):
            stop.set()
        signal.signal(signal.SIGINT,drain)
        signal.signal(signal.SIGTERM,drain)
        emit('ingestion_worker_started',once=args.once,job_id=str(args.job_id) if args.job_id else None,
             poll_seconds=args.poll_seconds,threads=args.threads)
        return run_loop(engine,project,provider,stop,once=args.once,job_id=args.job_id,
            poll_seconds=args.poll_seconds,threads=args.threads,timeout=args.timeout,
            mode=args.mode,batch_size=args.batch_size)
    except Exception as exc:
        emit('ingestion_startup_failed',error_type=type(exc).__name__)
        return 1
    finally:
        try:
            if provider is not None: provider.close()
        finally: engine.dispose()

if __name__=='__main__': raise SystemExit(main())
