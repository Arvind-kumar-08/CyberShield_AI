"""Consistent snapshots and bounded reads for catalog operations."""
import logging
from app.services.knowledge_base import document_catalog_repository as repo

logger = logging.getLogger(__name__)


class DocumentCatalogService:
    def __init__(self, engine):
        self.engine = engine

    def _call(self, fn, *args, **kwargs):
        from sqlalchemy import text
        from sqlalchemy.exc import SQLAlchemyError

        try:
            with self.engine.begin() as conn:
                conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                conn.execute(text("SET LOCAL statement_timeout = '5000ms'"))
                conn.execute(text("SET LOCAL lock_timeout = '2000ms'"))
                return fn(conn, *args, **kwargs)
        except SQLAlchemyError as exc:
            logger.warning("document_catalog_database_error error_type=%s", type(exc).__name__)
            raise repo.CatalogFailure("document_catalog_unavailable") from None

    def list(self, **filters):
        return self._call(repo.list_documents, **filters)

    def get(self, document_id):
        return self._call(repo.get_document, document_id)

    def versions(self, document_id, **paging):
        return self._call(repo.list_versions, document_id, **paging)

    def version(self, document_id, version_id):
        return self._call(repo.get_version, document_id, version_id)
