import hashlib
import json

from dataclasses import dataclass

from redis import Redis
from redis.exceptions import RedisError

from app.services.embeddings.gemini_embedder import (
    GeminiEmbedder,
    MODEL,
    DIMENSION,
    FORMAT_VERSION,
    query_input,
    validate_vector,
)


CACHE_VERSION = "v1"


@dataclass
class EmbeddingCacheStats:

    hits: int = 0

    misses: int = 0

    read_errors: int = 0

    write_errors: int = 0

    invalid_entries: int = 0


class CachedQueryEmbedder:

    def __init__(
        self,
        embedder: GeminiEmbedder,
        cache: Redis,
        key_prefix: str,
        ttl_seconds: int = 3600,
    ):

        if ttl_seconds <= 0:

            raise ValueError(
                "Cache TTL must be positive"
            )

        self.embedder = embedder

        self.cache = cache

        self.key_prefix = (
            key_prefix.rstrip(":")
        )

        self.ttl_seconds = ttl_seconds

        self.stats = EmbeddingCacheStats()

    # ---------------------------------------------------
    # Stage 1: Generate deterministic cache key
    # ---------------------------------------------------

    def key_for(self, query: str) -> str:

        payload = {

            "model": MODEL,

            "dimension": DIMENSION,

            "input_format": FORMAT_VERSION,

            "input": query_input(query),
        }

        serialized = json.dumps(
            payload,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )

        digest = hashlib.sha256(
            serialized.encode("utf-8")
        ).hexdigest()

        return (
            f"{self.key_prefix}:cache:"
            f"embedding:{CACHE_VERSION}:{digest}"
        )

    # ---------------------------------------------------
    # Stage 2: Read cached embedding
    # ---------------------------------------------------

    def _read(
        self,
        key: str,
    ) -> list[float] | None:

        try:

            raw_value = self.cache.get(
                key
            )

        except (RedisError, UnicodeError):

            self.stats.read_errors += 1

            return None

        if raw_value is None:

            return None

        try:

            values = json.loads(
                raw_value
            )

            if not isinstance(values, list):

                raise ValueError(
                    "Invalid cached embedding format"
                )

            return validate_vector(
                values
            )

        except (
            ValueError,
            TypeError,
            OverflowError,
        ):

            self.stats.invalid_entries += 1

            return None

    # ---------------------------------------------------
    # Stage 3: Write embedding with expiry
    # ---------------------------------------------------

    def _write(
        self,
        key: str,
        embedding: list[float],
    ) -> None:

        try:

            payload = json.dumps(
                embedding,
                allow_nan=False,
                separators=(",", ":"),
            )

            self.cache.set(
                key,
                payload,
                ex=self.ttl_seconds,
            )

        except RedisError:

            self.stats.write_errors += 1

    # ---------------------------------------------------
    # Stage 4: Cache-aware query embedding
    # ---------------------------------------------------

    def embed_query(
        self,
        query: str,
    ) -> list[float]:

        key = self.key_for(
            query
        )

        cached_embedding = self._read(
            key
        )

        if cached_embedding is not None:

            self.stats.hits += 1

            return cached_embedding

        self.stats.misses += 1

        embedding = self.embedder.embed_query(
            query
        )

        embedding = validate_vector(
            embedding
        )

        self._write(
            key,
            embedding,
        )

        return embedding