"""HTTP contract and raw ASGI tests without a DB, Redis or model providers."""
import asyncio
import json
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI, Request, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.http_middleware import configure_http
from app.api.request_limits import RequestBodyLimitMiddleware, UPLOAD_PATH
from app.core.request_limit_config import RequestLimitSettings


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        configure_http(self.app)
        self.work = Mock()
        self.upload_work = Mock()

        @self.app.post("/echo")
        async def echo(request: Request):
            self.work()
            return {"bytes": len(await request.body())}

        @self.app.get("/health")
        async def health():
            return {"ok": True}

        @self.app.post(UPLOAD_PATH)
        async def upload(request: Request):
            if request.headers.get("authorization") != "Bearer synthetic":
                raise HTTPException(401)
            self.upload_work()
            return {"bytes": len(await request.body())}

        @self.app.post(UPLOAD_PATH + "/different")
        async def other(request: Request):
            self.work()
            return {"bytes": len(await request.body())}

        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.settings = patch("app.api.request_limits.get_request_limit_settings",
                              return_value=RequestLimitSettings(_env_file=None, max_body_bytes=1024,
                                                                body_timeout_seconds=1))
        self.settings.start()
        self.addCleanup(self.settings.stop)

    def assert_contract(self, response, status):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.json()["request_id"], response.headers["X-Request-ID"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("X-Process-Time-Ms", response.headers)
        self.assertEqual(set(response.json()), {"error_code", "detail", "request_id"})

    def test_normal_and_exact_limit(self):
        for body in (b"", b"hello", b"x"*1024):
            response = self.client.post("/echo", content=body)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["bytes"], len(body))

    def test_oversize_declared(self):
        response = self.client.post("/echo", content=b"x"*1025)
        self.assert_contract(response, 413)
        self.assertEqual(response.json()["error_code"], "payload_too_large")
        self.work.assert_not_called()

    def test_chunked_oversize(self):
        response = self.client.post("/echo", content=iter([b"a"*600, b"b"*600]))
        self.assert_contract(response, 413)
        self.work.assert_not_called()

    def test_chunked_valid(self):
        response = self.client.post("/echo", content=iter([b"a"*400, b"b"*600]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["bytes"], 1000)

    def test_health_unchanged(self):
        self.assertEqual(self.client.get("/health").json(), {"ok": True})

    def test_compressed_body_unsupported(self):
        response = self.client.post("/echo", content=b"compressed", headers={"Content-Encoding": "gzip"})
        self.assert_contract(response, 415)
        self.work.assert_not_called()

    def test_upload_keeps_route_specific_limit(self):
        response = self.client.post(UPLOAD_PATH, content=b"x"*2048,
                                    headers={"Authorization": "Bearer synthetic"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["bytes"], 2048)
        self.upload_work.assert_called_once()

    def test_upload_unauthenticated_not_processed(self):
        response = self.client.post(UPLOAD_PATH, content=b"x"*2048)
        self.assert_contract(response, 401)
        self.upload_work.assert_not_called()

    def test_no_prefix_bypass(self):
        self.assert_contract(self.client.post(UPLOAD_PATH+"/different", content=b"x"*2048), 413)
        self.work.assert_not_called()

    def test_no_content_type_bypass(self):
        response = self.client.post("/echo", content=b"x"*2048,
                                    headers={"Content-Type": "multipart/form-data; boundary=test"})
        self.assert_contract(response, 413)
        self.work.assert_not_called()

    def test_invalid_config(self):
        with patch("app.api.request_limits.get_request_limit_settings",
                   side_effect=ValidationError.from_exception_data("invalid", [])):
            self.assert_contract(self.client.post("/echo", content=b"x"), 503)
        self.work.assert_not_called()

    def test_config_bounds(self):
        with self.assertRaises(ValidationError):
            RequestLimitSettings(_env_file=None, max_body_bytes=0)


class RawASGITests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.called = False
        self.reads = 0
        self.sent = []
        self.received = None

        async def downstream(scope, receive, send):
            self.called = True
            self.received = await receive()
            await send({"type":"http.response.start", "status":200, "headers":[]})
            await send({"type":"http.response.body", "body":b"ok"})

        self.guard = RequestBodyLimitMiddleware(downstream)
        self.config = patch("app.api.request_limits.get_request_limit_settings",
                            return_value=RequestLimitSettings(_env_file=None, max_body_bytes=1024,
                                                              body_timeout_seconds=0.1))
        self.config.start()
        self.addCleanup(self.config.stop)

    async def run_guard(self, events, headers=(), path="/echo", method="POST"):
        items = iter(events)

        async def receive():
            self.reads += 1
            item = next(items)
            if item == "slow":
                await asyncio.sleep(1)
            return item

        async def send(event):
            self.sent.append(event)

        scope = {"type":"http","method":method,"path":path,"headers":list(headers),
                 "state":{"http_request_id":"raw-test"}, "query_string": b""}
        await self.guard(scope, receive, send)

    def status(self):
        return self.sent[0]["status"]

    async def test_declared_large_never_reads(self):
        await self.run_guard([], [(b"content-length", b"1025")])
        self.assertEqual(self.status(), 413)
        self.assertEqual(self.reads, 0)
        self.assertFalse(self.called)

    async def test_duplicate_length(self):
        await self.run_guard([], [(b"content-length", b"1"), (b"content-length", b"1")])
        self.assertEqual(self.status(), 400)
        self.assertEqual(self.reads, 0)

    async def test_conflicting_length_and_transfer(self):
        await self.run_guard([], [(b"content-length", b"1"), (b"transfer-encoding", b"chunked")])
        self.assertEqual(self.status(), 400)

    async def test_malformed_length(self):
        await self.run_guard([], [(b"content-length", b"-1")])
        self.assertEqual(self.status(), 400)

    async def test_length_mismatch(self):
        await self.run_guard([{"type":"http.request","body":b"x"}], [(b"content-length", b"2")])
        self.assertEqual(self.status(), 400)

    async def test_underreported_length_cannot_bypass(self):
        await self.run_guard([{"type":"http.request","body":b"x"*1025}], [(b"content-length", b"1")])
        self.assertEqual(self.status(), 413)
        self.assertFalse(self.called)

    async def test_no_length_multichunk(self):
        await self.run_guard([{"type":"http.request","body":b"a"*600,"more_body":True},
                              {"type":"http.request","body":b"b"*600}])
        self.assertEqual(self.status(), 413)
        self.assertFalse(self.called)

    async def test_replay_combines_chunks(self):
        await self.run_guard([{"type":"http.request","body":b"abc","more_body":True},
                              {"type":"http.request","body":b"def"}])
        self.assertTrue(self.called)
        self.assertEqual(self.received, {"type":"http.request","body":b"abcdef","more_body":False})

    async def test_timeout(self):
        await self.run_guard(["slow"])
        self.assertEqual(self.status(), 408)
        self.assertFalse(self.called)

    async def test_disconnect(self):
        await self.run_guard([{"type":"http.disconnect"}])
        self.assertFalse(self.called)
        self.assertEqual(self.sent, [])

    async def test_upload_auth_can_reject_without_any_read(self):
        async def auth_first(scope, receive, send):
            self.called = True
            await send({"type":"http.response.start","status":401,"headers":[]})
        self.guard = RequestBodyLimitMiddleware(auth_first)
        await self.run_guard([], [(b"content-length", b"100000")], path=UPLOAD_PATH)
        self.assertTrue(self.called)
        self.assertEqual(self.reads, 0)

    async def test_upload_wrong_method_not_exempt(self):
        await self.run_guard([], [(b"content-length", b"1025")], path=UPLOAD_PATH, method="PUT")
        self.assertEqual(self.status(), 413)
        self.assertFalse(self.called)


if __name__ == "__main__":
    unittest.main()
