import logging

from fastapi import FastAPI

from app.core.config import settings
from app.core.lifespan import lifespan
from app.api.router import api_router
from app.api.http_middleware import configure_http
from app.services.observability.http_instrumentation import RAGObservationMiddleware, observed_lifespan


# --------------------------------------------------
# Logging configuration
# --------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format=(
        "%(asctime)s | %(levelname)s | "
        "%(name)s | %(message)s"
    ),
)


# --------------------------------------------------
# Application initialization
# --------------------------------------------------

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    lifespan=observed_lifespan(lifespan, app_env=settings.APP_ENV),
)


# --------------------------------------------------
# API router registration
# --------------------------------------------------
configure_http(app)
app.add_middleware(RAGObservationMiddleware)
app.include_router(api_router)


# --------------------------------------------------
# Root endpoint
# --------------------------------------------------

@app.get("/", tags=["Application"])
def root():

    return {
        "application": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "status": "running",
    }