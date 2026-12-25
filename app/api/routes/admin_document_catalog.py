"""Register the catalog alongside the existing document upload router."""
from app.api.auth_dependencies import require_admin
from app.db.database import engine
from app.api.routes.admin_document_catalog_factory import catalog_router
from app.services.knowledge_base.document_catalog_service import DocumentCatalogService

router = catalog_router(require_admin, DocumentCatalogService(engine))
