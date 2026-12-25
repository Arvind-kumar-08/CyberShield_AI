"""Lease-owned sequential worker. No transaction spans provider calls."""
import json
from threading import Event, Thread
from contextlib import contextmanager
from app.services.evaluation import job_repository as repo
from app.services.evaluation.job_contract import LostEvaluationLease, EvaluationJobConflict, DEFAULT_PROFILE
from app.services.evaluation.dataset_candidates import CandidateError, sha256, canonical_bytes
from app.services.evaluation.target_evaluation import ScopeIntegrityError
from app.services.evaluation.worker_contract import execute_evaluation, EvaluationIncomplete, WorkerStopped, backoff

@contextmanager
def transaction(engine):
    from sqlalchemy import text
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL statement_timeout='10s'"))
        conn.execute(text("SET LOCAL lock_timeout='5s'"))
        yield conn

def emit(event,**fields):
    print(json.dumps({"event":event,**fields},default=str,ensure_ascii=True),flush=True)

class LeaseKeeper:
    def __init__(self,engine,lease,options,stop):
        self.engine=engine; self.lease=lease; self.options=options; self.stop=stop
        self.done=Event(); self.lost=Event()
        self.thread=Thread(target=self._run,daemon=True)
    def pulse(self):
        with transaction(self.engine) as conn:
            repo.heartbeat(conn,self.lease,lease_seconds=self.options.lease_seconds)
    def _run(self):
        while not self.done.wait(self.options.lease_seconds/3):
            try: self.pulse()
            except Exception:
                self.lost.set(); return
    def check(self):
        if self.lost.is_set(): raise LostEvaluationLease("Heartbeat failed")
        if self.stop.is_set(): raise WorkerStopped("Stop requested")
        try: self.pulse()
        except Exception:
            self.lost.set()
            raise LostEvaluationLease("Lease unavailable") from None
    def __enter__(self):
        self.thread.start(); return self
    def __exit__(self,*exc):
        self.done.set(); self.thread.join()

def save_result(conn,lease,report,summary):
    from sqlalchemy import text
    # Fenced finish acquires the job row lock. New report and terminal state
    # commit together; deletion cannot interleave between the two updates.
    repo.finish(conn,lease,report_sha256=sha256(report),summary=summary,needs_review=True)
    changed=conn.execute(text("""UPDATE evaluation_jobs SET report=CAST(:report AS jsonb)
        WHERE id=:id AND version_id=:version AND status='needs_review' AND report_sha256=:digest"""),
        {"report":canonical_bytes(report).decode("utf-8"),"id":lease.job_id,
         "version":lease.version_id,"digest":sha256(report)}).rowcount
    if changed!=1: raise LostEvaluationLease("Report write not owned")

def retry_policy(exc):
    if isinstance(exc,WorkerStopped): return "worker_stopped",True
    if isinstance(exc,(ScopeIntegrityError,EvaluationJobConflict)): return "evaluation_integrity_error",False
    if isinstance(exc,EvaluationIncomplete): return "evaluation_incomplete",True
    if isinstance(exc,CandidateError):
        code=str(exc)
        permanent=code in {"missing_gemini_api_key","staged_version_unavailable","incompatible_or_empty_index",
                           "no_sampleable_passages","invalid_model","invalid_timeout",
                           "candidate_provider_http_400","candidate_provider_http_401","candidate_provider_http_403",
                           "candidate_provider_http_404"}
        return "candidate_evaluation_error",not permanent
    return "evaluation_execution_error",True

def process(engine,lease,options,live,stop):
    ids={"job_id":lease.job_id,"version_id":lease.version_id,"attempt":lease.attempt_count}
    emit("evaluation_claimed",**ids)
    try:
        with LeaseKeeper(engine,lease,options,stop) as keeper:
            def pin_inputs(pin):
                with transaction(engine) as conn:
                    repo.pin_inputs(conn,lease,scope_sha256=sha256(pin),
                                    dataset_sha256=pin["frozen_dataset_sha256"])
                emit("evaluation_inputs_pinned",**ids)
            def target(*args):
                emit("evaluation_target_started",**ids)
                return live.target(*args)
            def regression(*args):
                emit("evaluation_regression_started",**ids)
                return live.regression(*args)
            report,summary=execute_evaluation(lease,options,prepare=live.prepare,pin_inputs=pin_inputs,
                generate=live.generate,run_target=target,run_regression=regression,check=keeper.check)
            # Revalidate source, frozen baseline and policy immediately before completion.
            _,current=live.prepare(lease,options)
            if sha256(current)!=report["scope_sha256"]:
                raise ScopeIntegrityError("evaluation_inputs_changed")
            keeper.check()
        with transaction(engine) as conn:
            save_result(conn,lease,report,summary)
        emit("evaluation_needs_review",**ids,report_sha256=sha256(report),summary=summary)
        return "needs_review"
    except LostEvaluationLease:
        emit("evaluation_lease_lost",**ids)
        return "lost"
    except Exception as exc:
        code,retryable=retry_policy(exc)
        # If commit outcome is ambiguous, the repository fence prevents rewriting
        # a terminal job; a subsequent recovery handles any outstanding lease.
        try:
            with transaction(engine) as conn:
                state=repo.retry_or_fail(conn,lease,code=code,retryable=retryable,
                                        delay_seconds=backoff(lease.attempt_count))
            emit("evaluation_"+state,**ids,error_code=code)
            return state
        except LostEvaluationLease:
            emit("evaluation_lease_lost",**ids); return "lost"
        except Exception:
            emit("evaluation_recovery_required",**ids); return "uncertain"

def run_one(engine,options,live,stop,job_id=None):
    if stop.is_set(): return "stopped"
    with transaction(engine) as conn:
        recovered=repo.recover_expired(conn,delay_seconds=60,job_id=job_id,profile=DEFAULT_PROFILE)
    if any(recovered.values()): emit("evaluation_leases_recovered",**recovered)
    with transaction(engine) as conn:
        lease=repo.claim_next(conn,lease_seconds=options.lease_seconds,job_id=job_id,profile=DEFAULT_PROFILE)
    return "idle" if lease is None else process(engine,lease,options,live,stop)

def run_loop(engine,options,live,stop,*,once=False,job_id=None):
    while not stop.is_set():
        try: result=run_one(engine,options,live,stop,job_id)
        except Exception:
            emit("evaluation_poll_error"); result="uncertain"
        if once:
            emit("evaluation_once_finished",result=result)
            return 0 if result in ("needs_review","idle","stopped") else 1
        stop.wait(options.poll_seconds)
    return 0
