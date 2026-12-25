"""Browser-boundary tests using the real installed middleware stack."""
import os
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.http_middleware import configure_http
from app.core.web_security_config import WebSecuritySettings, DEV_ORIGINS
from app.core.request_limit_config import RequestLimitSettings

ORIGIN = "http://localhost:5173"


class ConfigTests(unittest.TestCase):
    def test_development_and_production_defaults(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(WebSecuritySettings(_env_file=None, APP_ENV="development").origins, DEV_ORIGINS)
            self.assertEqual(WebSecuritySettings(_env_file=None, APP_ENV="production").origins, ())
            self.assertEqual(WebSecuritySettings(_env_file=None, APP_ENV="staging").origins, ())

    def test_explicit_empty(self):
        self.assertEqual(WebSecuritySettings(_env_file=None, APP_ENV="local", allowed_origins=()).origins, ())

    def test_valid_https(self):
        self.assertEqual(WebSecuritySettings(_env_file=None, APP_ENV="production",
                                              allowed_origins=("https://admin.example.com",)).origins,
                         ("https://admin.example.com",))

    def test_invalid_origins(self):
        for origin in ("*", "null", "https://*.example.com", "https://a.test/",
                       "https://a.test:443", "https://a.test/path",
                       "https://a.test?x=1", "https://user@a.test", "HTTP://a.test",
                       "http://a.test", "http://localhost:0", "https://a.test#x"):
            with self.subTest(origin=origin), self.assertRaises(ValidationError):
                WebSecuritySettings(_env_file=None, APP_ENV="local", allowed_origins=(origin,))

    def test_no_production_loopback_http(self):
        with self.assertRaises(ValidationError):
            WebSecuritySettings(_env_file=None, APP_ENV="production", allowed_origins=(ORIGIN,))

    def test_duplicate_origins(self):
        with self.assertRaises(ValidationError):
            WebSecuritySettings(_env_file=None, APP_ENV="local", allowed_origins=(ORIGIN, ORIGIN))

    def test_env_json(self):
        with patch.dict(os.environ, {"APP_ENV":"development",
                        "WEB_SECURITY_ALLOWED_ORIGINS": '["http://127.0.0.1:3000"]'}, clear=True):
            self.assertEqual(WebSecuritySettings(_env_file=None).origins, ("http://127.0.0.1:3000",))


class BrowserTests(unittest.TestCase):
    def setUp(self):
        self.work = Mock()
        self.config = WebSecuritySettings(_env_file=None, APP_ENV="local",
                                         allowed_origins=DEV_ORIGINS, hsts_enabled=True,
                                         preflight_max_age=600)
        self.app = FastAPI()
        with patch("app.api.web_security.WebSecuritySettings", return_value=self.config):
            configure_http(self.app)

        @self.app.post("/ask")
        async def ask(request: Request):
            self.work()
            return {"bytes":len(await request.body())}

        @self.app.get("/health")
        async def health():
            return {"ok":True}

        @self.app.get("/denied")
        async def denied():
            raise HTTPException(401)

        @self.app.get("/error")
        async def error():
            raise RuntimeError("private")

        @self.app.get("/busy")
        async def busy():
            raise HTTPException(429, headers={"Retry-After":"20"})

        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.body = patch("app.api.request_limits.get_request_limit_settings",
                          return_value=RequestLimitSettings(_env_file=None, max_body_bytes=1024))
        self.body.start()
        self.addCleanup(self.body.stop)

    def assert_security(self, r):
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")
        self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")
        self.assertIn("camera=()", r.headers["Permissions-Policy"])
        self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])
        self.assertIn("origin", r.headers["Vary"].lower())
        self.assertIn("X-Request-ID", r.headers)
        self.assertIn("X-Process-Time-Ms", r.headers)

    def preflight(self, origin=ORIGIN, method="POST", headers="authorization,content-type"):
        return self.client.options("/ask", headers={"Origin":origin,
            "Access-Control-Request-Method":method,"Access-Control-Request-Headers":headers})

    def test_preflight(self):
        r = self.preflight()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers["Access-Control-Allow-Origin"], ORIGIN)
        self.assertIn("Authorization", r.headers["Access-Control-Allow-Headers"])
        self.assertEqual(r.headers["Access-Control-Max-Age"], "600")
        self.assertNotIn("Access-Control-Allow-Credentials", r.headers)
        self.assert_security(r)
        self.work.assert_not_called()

    def test_denied_origin(self):
        for origin in ("https://evil.test", "http://localhost:5174", "null"):
            r = self.preflight(origin=origin)
            self.assertEqual(r.status_code, 400)
            self.assertNotIn("Access-Control-Allow-Origin", r.headers)
            self.assert_security(r)
        self.work.assert_not_called()

    def test_denied_method_and_header(self):
        for r in (self.preflight(method="TRACE"), self.preflight(headers="x-not-allowed")):
            self.assertEqual(r.status_code, 400)
            self.assert_security(r)
        self.work.assert_not_called()

    def test_allowed_actual_request(self):
        r = self.client.post("/ask", content=b"hello", headers={"Origin":ORIGIN})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"bytes":5})
        self.assertEqual(r.headers["Access-Control-Allow-Origin"], ORIGIN)
        self.assertIn("Retry-After", r.headers["Access-Control-Expose-Headers"])
        self.assert_security(r)

    def test_disallowed_actual_request_cors_not_auth(self):
        r = self.client.post("/ask", content=b"hello", headers={"Origin":"https://evil.test"})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("Access-Control-Allow-Origin", r.headers)
        self.work.assert_called_once()

    def test_nonbrowser_requests(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("Access-Control-Allow-Origin", r.headers)
        self.assert_security(r)

    def test_errors_have_cors_and_correlation(self):
        for path, code in (("/denied",401), ("/missing",404), ("/busy",429), ("/error",500)):
            r = self.client.get(path, headers={"Origin":ORIGIN})
            self.assertEqual(r.status_code, code)
            self.assertEqual(r.headers["Access-Control-Allow-Origin"], ORIGIN)
            self.assertEqual(r.json()["request_id"], r.headers["X-Request-ID"])
            self.assert_security(r)
        r = self.client.get("/busy", headers={"Origin":ORIGIN})
        self.assertEqual(r.headers["Retry-After"], "20")

    def test_413_has_cors_and_correlation(self):
        r = self.client.post("/ask", content=b"x"*1025, headers={"Origin":ORIGIN})
        self.assertEqual(r.status_code, 413)
        self.assertEqual(r.headers["Access-Control-Allow-Origin"], ORIGIN)
        self.assertEqual(r.json()["request_id"], r.headers["X-Request-ID"])
        self.assert_security(r)
        self.work.assert_not_called()

    def test_docs_compatible(self):
        for path in ("/docs", "/redoc", "/docs/oauth2-redirect"):
            r = self.client.get(path)
            self.assertEqual(r.status_code,200)
            self.assert_security(r)
            self.assertNotIn("default-src 'none'", r.headers["Content-Security-Policy"])
        r = self.client.get("/openapi.json")
        self.assertEqual(r.status_code, 200)
        self.assertIn("default-src 'none'", r.headers["Content-Security-Policy"])

    def test_hsts_only_https(self):
        r = self.client.get("/health", headers={"X-Forwarded-Proto":"https"})
        self.assertNotIn("Strict-Transport-Security", r.headers)
        with TestClient(self.app, base_url="https://testserver") as client:
            self.assertEqual(client.get("/health").headers["Strict-Transport-Security"], "max-age=31536000")

    def test_hsts_default_off_even_https(self):
        app = FastAPI()
        with patch("app.api.web_security.WebSecuritySettings",
                   return_value=WebSecuritySettings(_env_file=None, APP_ENV="local", hsts_enabled=False)):
            configure_http(app)
        with TestClient(app, base_url="https://testserver") as client:
            self.assertNotIn("Strict-Transport-Security", client.get("/missing").headers)


if __name__ == "__main__":
    unittest.main()
