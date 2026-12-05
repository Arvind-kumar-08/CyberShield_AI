from app.db.redis import redis_client, close_redis
from app.core.config import settings


def test_redis():
    # Check server connectivity
    assert redis_client.ping() is True

    print("Redis connection successful!")

    # Temporary test key
    key = f"{settings.REDIS_KEY_PREFIX}test:connection"

    try:
        redis_client.set(
            key,
            "CyberShield AI",
            ex=60,
        )

        value = redis_client.get(key)
        ttl = redis_client.ttl(key)

        assert value == "CyberShield AI"
        assert 0 <= ttl <= 60

        print("Stored value:", value)
        print("TTL:", ttl, "seconds")

    finally:
        redis_client.delete(key)

    print("Test key deleted successfully")


if __name__ == "__main__":
    try:
        test_redis()
    finally:
        close_redis()