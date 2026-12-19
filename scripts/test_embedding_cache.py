import time

from uuid import uuid4
from dataclasses import asdict

from dotenv import load_dotenv


def main():

    load_dotenv(override=False)

    from app.core.config import settings

    from app.db.redis import (
        get_redis,
        close_redis,
    )

    from app.services.embeddings.gemini_embedder import (
        GeminiEmbedder,
        DIMENSION,
    )

    from app.services.cache.embedding_cache import (
        CachedQueryEmbedder,
    )

    query = (
        "What is phishing and how can "
        "users identify phishing emails?"
    )

    redis_client = get_redis()

    embedder = None

    cache = None

    key = None

    try:

        if not redis_client.ping():

            raise RuntimeError(
                "Redis connection failed"
            )

        print("=" * 65)

        print("EMBEDDING CACHE TEST")

        print("=" * 65)

        # A separate test namespace ensures that
        # the first lookup starts with a cache miss.

        test_prefix = (
            f"{settings.REDIS_KEY_PREFIX.rstrip(':')}:"
            f"test:{uuid4().hex}"
        )

        embedder = GeminiEmbedder()

        cache = CachedQueryEmbedder(
            embedder=embedder,
            cache=redis_client,
            key_prefix=test_prefix,
            ttl_seconds=120,
        )

        key = cache.key_for(query)

        # ------------------------------------------------
        # First Request: Cache Miss
        # ------------------------------------------------

        started = time.perf_counter()

        first_vector = cache.embed_query(
            query
        )

        first_latency = (
            time.perf_counter() - started
        ) * 1000

        print("\nFIRST REQUEST")

        print("Expected: Cache miss")

        print(
            f"Latency: {first_latency:.3f} ms"
        )

        # ------------------------------------------------
        # Second Request: Cache Hit
        # ------------------------------------------------

        started = time.perf_counter()

        second_vector = cache.embed_query(
            query
        )

        second_latency = (
            time.perf_counter() - started
        ) * 1000

        print("\nSECOND REQUEST")

        print("Expected: Cache hit")

        print(
            f"Latency: {second_latency:.3f} ms"
        )

        # ------------------------------------------------
        # Verification
        # ------------------------------------------------

        assert len(first_vector) == DIMENSION

        assert first_vector == second_vector

        assert cache.stats.hits == 1

        assert cache.stats.misses == 1

        assert cache.stats.read_errors == 0

        assert cache.stats.write_errors == 0

        assert cache.stats.invalid_entries == 0

        ttl = redis_client.ttl(key)

        assert 0 <= ttl <= 120

        # ------------------------------------------------
        # Metrics
        # ------------------------------------------------

        print("\nCACHE STATISTICS")

        for name, value in asdict(
            cache.stats
        ).items():

            print(f"{name}: {value}")

        print(
            f"Embedding dimension: {DIMENSION}"
        )

        print(
            f"Remaining TTL: {ttl} seconds"
        )

        print(
            "Vectors identical:",
            first_vector == second_vector,
        )

        if second_latency > 0:

            speedup = (
                first_latency / second_latency
            )

            print(
                f"Speedup: {speedup:.2f}x"
            )

        if first_latency > 0:

            reduction = (
                1 - second_latency / first_latency
            ) * 100

            print(
                f"Latency reduction: "
                f"{reduction:.2f}%"
            )

        print("\nTEST PASSED")

    finally:

        try:

            if key is not None:

                try:

                    redis_client.delete(key)

                except Exception:

                    # The short TTL handles cleanup
                    # if Redis is unavailable.

                    print(
                        "Test key cleanup deferred "
                        "to TTL expiry."
                    )

        finally:

            try:

                if embedder is not None:

                    embedder.close()

            finally:

                close_redis()


if __name__ == "__main__":

    main()