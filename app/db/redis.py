from redis import Redis, BlockingConnectionPool

from app.core.config import settings


redis_pool = BlockingConnectionPool.from_url(
    settings.REDIS_URL,
    max_connections=settings.REDIS_MAX_CONNECTIONS,
    timeout=settings.REDIS_POOL_TIMEOUT,
    socket_timeout=settings.REDIS_SOCKET_TIMEOUT,
    socket_connect_timeout=settings.REDIS_CONNECT_TIMEOUT,
    health_check_interval=settings.REDIS_HEALTH_CHECK_INTERVAL,
    decode_responses=True,
)


redis_client = Redis(
    connection_pool=redis_pool
)


def get_redis() -> Redis:
    return redis_client


def close_redis() -> None:
    try:
        redis_client.close()
    finally:
        redis_pool.disconnect()