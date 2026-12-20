from fastapi import APIRouter

from app.api.routes.health import router as health_router
from app.api.routes.rag_routes import router as rag_router
from app.api.routes.auth import router as auth_router
from app.api.routes.admin_monitoring import router as monitoring_router


api_router = APIRouter()

# Preserve existing operational health paths.
api_router.include_router(health_router)

# All public RAG endpoints are versioned.
api_router.include_router(rag_router, prefix="/api/v1")

# Local authentication endpoints share the existing API version.
api_router.include_router(auth_router, prefix="/api/v1")

api_router.include_router(monitoring_router, prefix="/api/v1")
