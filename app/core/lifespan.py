import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text
from redis.exceptions import RedisError
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.db.database import engine
from app.db.redis import redis_client, close_redis

from app.services.rag.rag_resources import (
    build_retrieval_config,
    open_rag_resources,
)
from app.services.rag.rag_service import RAGServiceOptions
from app.services.retrieval.snapshot_corpus import load_scope, verify_snapshot


logger = logging.getLogger(__name__)


def verify_database() -> None:
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
        vector_exists = connection.execute(text("""
            SELECT EXISTS (
                SELECT 1 FROM pg_extension WHERE extname = 'vector'
            )
        """)).scalar_one()
        if not vector_exists:
            raise RuntimeError("pgvector extension is not enabled")


def verify_redis() -> None:
    if not redis_client.ping():
        raise RedisError("Redis ping failed")


@asynccontextmanager
async def open_application_rag(app: FastAPI):
    # The snapshot is intentionally NOT a production knowledge base.
    if str(settings.APP_ENV).lower() in ("production", "prod"):
        raise RuntimeError("Evaluation snapshot is for local use only")

    options = RAGServiceOptions(retrieval_timeout=20.0)
    scope = await run_in_threadpool(load_scope)
    await run_in_threadpool(verify_snapshot, engine, scope)
    config = build_retrieval_config(options)

    async with open_rag_resources(config) as owner:
        app.state.rag_options = options
        app.state.rag_scope = dict(scope)
        app.state.rag_resources = owner
        logger.info("RAG resources initialized; snapshot chunks=%d",
                    sum(count for _, count in scope.values()))
        try:
            yield
        finally:
            # Stop new dependency acquisitions before closing clients.
            app.state.rag_resources = None
            app.state.rag_scope = None
            app.state.rag_options = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting CyberShield AI")
    try:
        await run_in_threadpool(verify_database)
        logger.info("PostgreSQL and pgvector verified")
        try:
            await run_in_threadpool(verify_redis)
            logger.info("Redis connection verified")
        except RedisError:
            logger.warning("Redis unavailable. Starting in degraded mode.")

        async with open_application_rag(app):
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
