import logging

from fastapi import APIRouter, Response, status
from sqlalchemy.exc import SQLAlchemyError
from redis.exceptions import RedisError

from app.core.lifespan import (
    verify_database,
    verify_redis,
)

from app.schemas.health import (
    LivenessResponse,
    ReadinessResponse,
    DependencyHealth,
)


logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/health",
    tags=["Health"],
)


@router.get(
    "/live",
    response_model=LivenessResponse,
)
async def liveness():
    return LivenessResponse(
        status="alive",
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={
        503: {
            "model": ReadinessResponse,
            "description": "Application not ready",
        }
    },
)
def readiness(response: Response):

    database_healthy = True
    redis_healthy = True

    # PostgreSQL and pgvector check
    try:
        verify_database()

    except (SQLAlchemyError, RuntimeError):
        database_healthy = False
        logger.warning("Database health check failed")

    # Redis check
    try:
        verify_redis()

    except RedisError:
        redis_healthy = False
        logger.warning("Redis health check failed")

    # Determine overall readiness
    if not database_healthy:

        overall_status = "not_ready"

        response.status_code = (
            status.HTTP_503_SERVICE_UNAVAILABLE
        )

    elif not redis_healthy:

        overall_status = "degraded"

    else:

        overall_status = "ready"

    return ReadinessResponse(
        status=overall_status,
        checks={
            "database": DependencyHealth(
                status=(
                    "healthy"
                    if database_healthy
                    else "unhealthy"
                )
            ),
            "redis": DependencyHealth(
                status=(
                    "healthy"
                    if redis_healthy
                    else "unhealthy"
                )
            ),
        },
    )