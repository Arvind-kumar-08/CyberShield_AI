"""HTTP boundary for rate limiting; reuse existing Redis and error contracts."""
import logging
from uuid import UUID

from fastapi import HTTPException, Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.core.rate_limit_config import get_rate_limit_settings
from app.services.security.rate_limiter import Policy, consume, peer_identity

logger = logging.getLogger(__name__)


def _redis_decision(policy, identity, *, limit, window_seconds):
    # Lazy import allows unit tests to substitute the Redis boundary.
    from redis.exceptions import RedisError
    from app.db.redis import redis_client

    try:
        return consume(redis_client, policy, identity, limit=limit,
                       window_seconds=window_seconds)
    except (RedisError, ValueError) as exc:
        raise LimiterUnavailable from exc


class LimiterUnavailable(RuntimeError):
    pass


def enforce(request: Request, policy: Policy, identity: str) -> None:
    try:
        config = get_rate_limit_settings()
        if not config.enabled:
            return
        decision = _redis_decision(
            policy, identity, limit=getattr(config, f"{policy}_requests"),
            window_seconds=getattr(config, f"{policy}_window_seconds"),
        )
    except (ValidationError, LimiterUnavailable):
        logger.warning("rate_limit_unavailable policy=%s http_request_id=%s",
                       policy, getattr(request.state, "http_request_id", "unknown"))
        raise HTTPException(503, detail="Request rate control is temporarily unavailable.",
                            headers={"Retry-After": "5"}) from None
    if not decision.allowed:
        logger.info("rate_limit_rejected policy=%s http_request_id=%s retry_after=%d",
                    policy, getattr(request.state, "http_request_id", "unknown"),
                    decision.retry_after_seconds)
        raise HTTPException(429, detail="Too many requests.",
                            headers={"Retry-After": str(decision.retry_after_seconds)})


def enforce_auth_limit(request: Request, policy: Policy) -> None:
    """Called by sync auth handlers, before password/session work."""
    if policy not in ("login", "register", "refresh"):
        raise ValueError("Invalid auth rate limit policy")
    enforce(request, policy, peer_identity(request.client.host if request.client else None))


async def enforce_rag_limit(request: Request, user_id: UUID) -> None:
    """Called after authentication and body validation but before the lease."""
    # PublicUser uses a UUID; do not derive identity from a client query/header.
    if not isinstance(user_id, UUID):
        raise ValueError("Expected authenticated user UUID")
    await run_in_threadpool(enforce, request, "rag", str(user_id))
