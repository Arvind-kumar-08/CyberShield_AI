import logging

from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text
from redis.exceptions import RedisError
from starlette.concurrency import run_in_threadpool

from app.db.database import engine
from app.db.redis import redis_client, close_redis


logger = logging.getLogger(__name__)


def verify_database() -> None:
    with engine.connect() as connection:

        connection.execute(text("SELECT 1"))

        vector_exists = connection.execute(
            text("""
                SELECT EXISTS (
                    SELECT 1
                    FROM pg_extension
                    WHERE extname = 'vector'
                )
            """)
        ).scalar_one()

        if not vector_exists:
            raise RuntimeError(
                "pgvector extension is not enabled"
            )


def verify_redis() -> None:
    if not redis_client.ping():
        raise RedisError("Redis ping failed")


@asynccontextmanager
async def lifespan(app: FastAPI):

    logger.info("Starting CyberShield AI")

    try:
        # Verify PostgreSQL and pgvector
        await run_in_threadpool(verify_database)

        logger.info(
            "PostgreSQL and pgvector verified"
        )

        # Verify Redis
        try:
            await run_in_threadpool(verify_redis)

            logger.info("Redis connection verified")

        except RedisError:
            logger.warning(
                "Redis unavailable. "
                "Starting in degraded mode."
            )

        logger.info("Application startup completed")

        yield

    finally:
        logger.info("Application shutting down")

        try:
            await run_in_threadpool(close_redis)

            logger.info("Redis connections closed")

        finally:
            await run_in_threadpool(engine.dispose)

            logger.info("Database pool disposed")

        logger.info("Application shutdown completed")