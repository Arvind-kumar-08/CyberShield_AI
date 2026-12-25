"""Loopback smoke test of actual Uvicorn server. No login or provider requests."""
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

from app.core.web_security_config import WebSecuritySettings

BASE = "http://127.0.0.1:8000"
OPENER = build_opener(ProxyHandler({}))


def call(path, method="GET", headers=None):
    req = Request(BASE + path, method=method, headers=headers or {})
    try:
        with OPENER.open(req, timeout=10) as response:
            return response.status, response.headers
    except HTTPError as exc:
        with exc:
            return exc.code, exc.headers


def security(headers):
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert headers["X-Request-ID"] and headers["X-Process-Time-Ms"]


def preflight(origin):
    return call("/api/v1/rag/ask", "OPTIONS", {
        "Origin": origin, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type",
    })


def main():
    config = WebSecuritySettings()
    if config.origins:
        origin = config.origins[0]
        status, h = preflight(origin)
        assert status == 200, status
        assert h["Access-Control-Allow-Origin"] == origin
        assert "authorization" in h["Access-Control-Allow-Headers"].lower()
        assert h["Access-Control-Allow-Credentials"] is None
        security(h)
        print("Allowed origin preflight: HTTP 200")
        status, h = call("/health/live", headers={"Origin":origin})
        assert status == 200 and h["Access-Control-Allow-Origin"] == origin
        assert "retry-after" in h["Access-Control-Expose-Headers"].lower()
        security(h)
        print("Allowed origin actual response and exposed headers: PASS")
    else:
        print("No origins configured: allowed-origin test not applicable")

    denied = "https://not-allowed.invalid"
    while denied in config.origins:
        denied = denied.replace("not-allowed", "not-allowed-x", 1)
    status, h = preflight(denied)
    assert status == 400 and h["Access-Control-Allow-Origin"] is None
    security(h)
    print("Untrusted origin preflight: HTTP 400")

    status, h = call("/docs")
    assert status == 200
    security(h)
    assert "default-src 'none'" not in h["Content-Security-Policy"]
    print("Swagger HTML and security headers: PASS")

    status, h = call("/health/live")
    assert status == 200 and h["Strict-Transport-Security"] is None
    security(h)
    print("HTTP security headers and health endpoint: PASS")
    print("WEB SECURITY VERIFIED")


if __name__ == "__main__":
    main()
