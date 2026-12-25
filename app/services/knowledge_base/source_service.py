"""Transaction boundaries and safe SQL error mapping for source management."""
import logging
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError,IntegrityError
from app.services.knowledge_base import source_repository as repo

logger=logging.getLogger(__name__)

class SourceService:
    def __init__(self,engine): self.engine=engine

    def _call(self,fn,*args,write=False,**kwargs):
        try:
            with self.engine.begin() as conn:
                if not write:
                    conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
                    conn.execute(text("SET LOCAL statement_timeout = '5000ms'"))
                result=fn(conn,*args,**kwargs)
            return result
        except IntegrityError as exc:
            state=getattr(exc.orig,'sqlstate',None) or getattr(exc.orig,'pgcode',None)
            if state=='23505': raise repo.SourceFailure('source_name_conflict') from None
            logger.warning('source_integrity_error error_type=%s',type(exc).__name__)
            raise repo.SourceFailure('source_management_unavailable') from None
        except SQLAlchemyError as exc:
            logger.warning('source_database_error error_type=%s',type(exc).__name__)
            raise repo.SourceFailure('source_management_unavailable') from None

    def list(self,**filters): return self._call(repo.list_sources,**filters)
    def get(self,source_id): return self._call(repo.get_source,source_id)
    def create(self,payload): return self._call(repo.create_source,payload,write=True)
    def patch(self,source_id,payload): return self._call(repo.patch_source,source_id,payload,write=True)
