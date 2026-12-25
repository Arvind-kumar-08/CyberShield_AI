"""Explicit live Redis smoke test with isolated keys; no DB or provider calls."""
from concurrent.futures import ThreadPoolExecutor
import time
from uuid import uuid4

from app.db.redis import redis_client, close_redis
from app.services.security.rate_limiter import consume, rate_key


def main():
    identity = f"smoke-{uuid4()}"
    identity2 = f"smoke-{uuid4()}"
    keys = [rate_key("rag", identity), rate_key("rag", identity2), rate_key("login", identity)]

    def check():
        return consume(redis_client, "rag", identity, limit=5, window_seconds=10)

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: check(), range(20)))
        accepted = sum(r.allowed for r in results)
        assert accepted == 5, f"Expected 5 accepted; got {accepted}"
        assert sorted(r.remaining for r in results if r.allowed) == [0, 1, 2, 3, 4]
        before = redis_client.pttl(keys[0])
        assert 0 < before <= 10000
        assert not check().allowed
        after = redis_client.pttl(keys[0])
        assert 0 <= after <= before
        assert consume(redis_client, "rag", identity2, limit=5, window_seconds=10).allowed
        assert consume(redis_client, "login", identity, limit=5, window_seconds=10).allowed
        print(f"Concurrent calls: 20 | accepted: {accepted} | blocked: {20-accepted}")
        print("Independent identities and policies: PASS")
        print("Rejected attempts do not extend TTL: PASS")
        print("Waiting for expiration...")
        deadline = time.monotonic() + 15

        while True:
            ttl = redis_client.pttl(keys[0])

            if ttl == -2:
                break

            if ttl == -1:
                raise AssertionError(
                    "Rate limit key has no expiration"
                )

            if time.monotonic() >= deadline:
                raise AssertionError(
                    f"Redis key did not expire. Remaining TTL: {ttl} ms"
                )

            time.sleep(0.1)

        decision = check()

        assert decision.allowed, "Quota did not reset"
        assert decision.remaining == 4
        assert redis_client.pttl(keys[0]) > 0
        print("Quota resets after TTL: PASS")
        print("REDIS RATE LIMITER VERIFIED")
    finally:
        try:
            redis_client.delete(*keys)
        finally:
            close_redis()


if __name__ == "__main__":
    main()
