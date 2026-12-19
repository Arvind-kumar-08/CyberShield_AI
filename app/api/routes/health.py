"""Operational health checks; no inference or pipeline lease acquisition."""
import logging

from fastapi import APIRouter, Request, Response, status
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.core.lifespan import verify_database, verify_redis
from app.db.database import engine
from app.schemas.health import (
    DependencyHealth,
    LivenessResponse,
    ReadinessResponse,
)
from app.services.rag.rag_resources import RAGResources
from app.services.retrieval.snapshot_corpus import verify_snapshot


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/health", tags=["Health"])


def dependency_health(healthy: bool) -> DependencyHealth:
    return DependencyHealth(
        status="healthy" if healthy else "unhealthy",
    )


@router.get("/live", response_model=LivenessResponse)
async def liveness():
    # Liveness does not depend on any external service.
    return LivenessResponse(status="alive")


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={
        503: {
            "model": ReadinessResponse,
            "description": "Application not ready",
        },
    },
)
async def readiness(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"

    database_healthy = True
    redis_healthy = True
    corpus_healthy = False

    # Synchronous database and Redis I/O must not block the event loop.
    try:
        await run_in_threadpool(verify_database)
    except (SQLAlchemyError, RuntimeError):
        database_healthy = False
        logger.warning("Database health check failed")

    try:
        await run_in_threadpool(verify_redis)
    except RedisError:
        redis_healthy = False
        logger.warning("Redis health check failed")

    # Verify the exact in-memory scope that the running API uses.
    # Do not reload the ingestion report or activate document versions.
    state = request.app.state
    scope = getattr(state, "rag_scope", None)

    if database_healthy and scope:
        try:
            await run_in_threadpool(verify_snapshot, engine, dict(scope))
            corpus_healthy = True
        except (SQLAlchemyError, RuntimeError):
            logger.warning("Knowledge corpus health check failed")

    # Read lifecycle state after the awaited dependency checks.
    # A busy but initialized pipeline is not an unhealthy pipeline.
    owner = getattr(state, "rag_resources", None)
    options = getattr(state, "rag_options", None)
    rag_healthy = (
        isinstance(owner, RAGResources)
        and owner.is_accepting
        and options is not None
    )

    if not (database_healthy and corpus_healthy and rag_healthy):
        overall_status = "not_ready"
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    elif not redis_healthy:
        overall_status = "degraded"
    else:
        overall_status = "ready"

    return ReadinessResponse(
        status=overall_status,
        checks={
            "database": dependency_health(database_healthy),
            "redis": dependency_health(redis_healthy),
            "rag_resources": dependency_health(rag_healthy),
            "knowledge_corpus": dependency_health(corpus_healthy),
        },
    )
