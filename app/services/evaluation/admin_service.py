"""Short repeatable-read, read-only database operations."""
import logging
from app.services.evaluation import admin_repository as repo
logger=logging.getLogger(__name__)

class EvaluationAdminService:
    def __init__(self,engine): self.engine=engine
    def _call(self,fn,*args,**kwargs):
        from sqlalchemy import text
        from sqlalchemy.exc import SQLAlchemyError
        try:
            with self.engine.begin() as conn:
                conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                conn.execute(text("SET LOCAL statement_timeout = '5000ms'"))
                conn.execute(text("SET LOCAL lock_timeout = '2000ms'"))
                return fn(conn,*args,**kwargs)
        except SQLAlchemyError as exc:
            logger.warning("evaluation_monitoring_database_error error_type=%s",type(exc).__name__)
            raise repo.EvaluationReadError("evaluation_monitoring_unavailable") from None
    def list(self,**filters): return self._call(repo.list_jobs,**filters)
    def summary(self,**filters): return self._call(repo.summarize_jobs,**filters)
    def get(self,job_id): return self._call(repo.get_job,job_id)
    def report(self,job_id): return self._call(repo.get_report,job_id)
