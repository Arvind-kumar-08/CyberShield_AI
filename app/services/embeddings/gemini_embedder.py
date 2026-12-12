"""Gemini Embedding 2 provider for document and query vectors."""

import math
import os
import random
import time
from collections.abc import Sequence

MODEL = "gemini-embedding-2"
DIMENSION = 768
FORMAT_VERSION = "qa-v1"


def document_input(content: str, title: str | None = None) -> str:
    if not content.strip():
        raise ValueError("Document content cannot be empty")
    return f"title: {(title or '').strip() or 'none'} | text: {content}"


def query_input(query: str) -> str:
    if not query.strip():
        raise ValueError("Query cannot be empty")
    return f"task: question answering | query: {query.strip()}"


def validate_vector(values: Sequence[float]) -> list[float]:
    if len(values) != DIMENSION:
        raise ValueError(f"Expected {DIMENSION} dimensions, got {len(values)}")
    if any(not isinstance(x, (int, float)) or isinstance(x, bool)
           or not math.isfinite(x) for x in values):
        raise ValueError("Vector contains invalid numbers")
    vector = [float(x) for x in values]
    norm = math.hypot(*vector)
    if abs(norm - 1.0) > 1e-3:
        raise ValueError(f"Expected a unit-normalized vector; norm={norm}")
    return vector


class GeminiEmbedder:
    """Sync provider for offline ingestion. Keep this model for query retrieval."""

    def __init__(self, api_key: str | None = None, rpm: int = 15):
        from google import genai
        from google.genai import types, errors
        import httpx

        if rpm < 1:
            raise ValueError("rpm must be positive")
        key = api_key or os.getenv("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("Set GEMINI_API_KEY before generating embeddings")

        self.types = types
        self.api_error = errors.APIError
        self.network_errors = (httpx.TimeoutException, httpx.NetworkError)
        self.client = genai.Client(
            api_key=key,
            vertexai=False,
            http_options=types.HttpOptions(
                timeout=60_000,  # milliseconds
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        self.minimum_interval = 60.0 / rpm
        self.next_request = 0.0

    def _embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        # Separate Content objects: a flat list of strings may be aggregated.
        contents = [
            self.types.Content(parts=[self.types.Part.from_text(text=t)])
            for t in texts
        ]
        for attempt in range(5):
            time.sleep(max(0.0, self.next_request - time.monotonic()))
            self.next_request = time.monotonic() + self.minimum_interval
            try:
                result = self.client.models.embed_content(
                    model=MODEL,
                    contents=contents,
                    config=self.types.EmbedContentConfig(
                        output_dimensionality=DIMENSION,
                    ),
                )
            except self.api_error as exc:
                if exc.code not in {429, 500, 502, 503, 504}:
                    raise RuntimeError(f"Gemini API rejected request (HTTP {exc.code})") from None
                failure = f"HTTP {exc.code}"
            except self.network_errors:
                failure = "network error or timeout"
            else:
                embeddings = result.embeddings or []
                if len(embeddings) != len(texts):
                    raise ValueError(
                        f"Expected {len(texts)} embeddings, got {len(embeddings)}"
                    )
                return [validate_vector(e.values or []) for e in embeddings]

            if attempt == 4:
                raise RuntimeError(f"Gemini request failed after retries: {failure}")
            delay = min(60.0, 2 ** (attempt + 1)) + random.uniform(0, 1)
            print(f"Transient Gemini failure ({failure}); retrying in {delay:.1f}s",
                  flush=True)
            time.sleep(delay)
        raise AssertionError("Unreachable")

    def embed_documents(self, rows: list[dict]) -> list[list[float]]:
        return self._embed([
            document_input(row["content"], row.get("section_title"))
            for row in rows
        ])

    def embed_query(self, query: str) -> list[float]:
        return self._embed([query_input(query)])[0]

    def close(self) -> None:
        self.client.close()
