"""Loopback HTTP smoke test of installed middleware; no token/provider calls."""
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app.core.request_limit_config import get_request_limit_settings

BASE = "http://127.0.0.1:8000"


def main():
    limit = get_request_limit_settings().max_body_bytes
    # Valid JSON but larger than configured wire-body threshold.
    body = json.dumps({"query": "x" * (limit + 1)}).encode("utf-8")
    request = Request(BASE + "/api/v1/rag/ask", data=body, method="POST",
                      headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=15) as response:
            raise AssertionError(f"Expected 413, got {response.status}")
    except HTTPError as exc:
        with exc:
            payload = json.load(exc)
            assert exc.code == 413, (exc.code, payload)
            assert payload["error_code"] == "payload_too_large", payload
            assert exc.headers["X-Request-ID"] == payload["request_id"]
            assert exc.headers["Cache-Control"] == "no-store"
            assert exc.headers["X-Process-Time-Ms"] is not None
            print("Oversized unauthenticated RAG request: HTTP 413")
            print("API error contract and request correlation: PASS")
    with urlopen(BASE + "/health/live", timeout=10) as response:
        assert response.status == 200
    print("Health endpoint: HTTP 200")
    print("REQUEST LIMITS VERIFIED")


if __name__ == "__main__":
    main()
