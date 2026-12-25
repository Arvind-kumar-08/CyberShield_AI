from fastapi import APIRouter

from app.api.routes.health import router as health_router
from app.api.routes.rag_routes import router as rag_router
from app.api.routes.auth import router as auth_router
from app.api.routes.admin_monitoring import router as monitoring_router
from app.api.routes.admin_documents import router as documents_router
from app.api.routes.admin_sources import router as sources_router
from app.api.routes.admin_document_catalog import router as document_catalog_router
from app.api.routes.admin_ingestion_jobs import router as ingestion_jobs_router
from app.api.routes.admin_ingestion_actions import router as ingestion_actions_router
from app.api.routes.admin_deletion import router as deletion_router
from app.api.routes.admin_evaluation import router as evaluation_router


api_router = APIRouter()

# Preserve existing operational health paths.
api_router.include_router(health_router)

# All public RAG endpoints are versioned.
api_router.include_router(rag_router, prefix="/api/v1")

# Local authentication endpoints share the existing API version.
api_router.include_router(auth_router, prefix="/api/v1")

api_router.include_router(monitoring_router, prefix="/api/v1")

api_router.include_router(documents_router, prefix="/api/v1")

api_router.include_router(sources_router, prefix="/api/v1")

api_router.include_router(document_catalog_router, prefix="/api/v1")

api_router.include_router(ingestion_jobs_router, prefix="/api/v1")

api_router.include_router(ingestion_actions_router, prefix="/api/v1")

api_router.include_router(deletion_router, prefix="/api/v1")

api_router.include_router(evaluation_router, prefix="/api/v1")
