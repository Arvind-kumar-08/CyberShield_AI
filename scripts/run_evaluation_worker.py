"""Sequential continuous evaluation worker. Explicit authorization required for LLM calls."""
import argparse
import logging
from pathlib import Path
from threading import Event
from uuid import UUID
import signal
from dotenv import load_dotenv

ROOT=Path(__file__).resolve().parents[1]

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--once",action="store_true")
    p.add_argument("--job-id",type=UUID)
    p.add_argument("--allow-model-calls",action="store_true")
    p.add_argument("--target-count",type=int,choices=range(1,6),default=3)
    p.add_argument("--regression-count",type=int,choices=range(3,7),default=3)
    p.add_argument("--delay",type=int,choices=range(0,301),default=30)
    p.add_argument("--poll-seconds",type=int,choices=range(1,301),default=5)
    p.add_argument("--lease-seconds",type=int,choices=range(30,3601),default=120)
    a=p.parse_args()
    if not a.allow_model_calls: p.error("Explicit --allow-model-calls required")
    if a.job_id and not a.once: p.error("--job-id requires --once")
    if Path.cwd().resolve()!=ROOT: p.error("Run from CyberShield_AI project root")
    load_dotenv(dotenv_path=ROOT/".env",override=False)
    logging.disable(logging.CRITICAL)
    from sqlalchemy import text
    from app.db.database import engine
    from app.services.evaluation.worker_contract import WorkerOptions
    from app.services.evaluation.worker_runtime import LiveEvaluation
    from app.services.evaluation.worker_queue import run_loop,emit,transaction
    stop=Event()
    def request_stop(*_): stop.set()
    signal.signal(signal.SIGINT,request_stop)
    if hasattr(signal,"SIGTERM"): signal.signal(signal.SIGTERM,request_stop)
    options=WorkerOptions(target_count=a.target_count,regression_count=a.regression_count,
                          delay=a.delay,poll_seconds=a.poll_seconds,lease_seconds=a.lease_seconds)
    try:
        with transaction(engine) as conn:
            conn.execute(text("SELECT report FROM evaluation_jobs LIMIT 0"))
        emit("evaluation_worker_started",once=a.once,job_id=a.job_id,settings=options.evaluation_config())
        return run_loop(engine,options,LiveEvaluation(engine,ROOT),stop,once=a.once,job_id=a.job_id)
    except Exception as exc:
        emit("evaluation_worker_stopped",error_type=type(exc).__name__)
        return 1
    finally:
        engine.dispose()

if __name__=="__main__": raise SystemExit(main())
