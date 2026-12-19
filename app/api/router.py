from fastapi import APIRouter
from app.api.routes.rag_routes import router as rag_router

from app.api.routes.health import (
    router as health_router,
)


api_router = APIRouter()

# Infrastructure endpoints
api_router.include_router(health_router)

# public RAG endpoints 
api_router.include_router(rag_router,prefix="/api/v1")