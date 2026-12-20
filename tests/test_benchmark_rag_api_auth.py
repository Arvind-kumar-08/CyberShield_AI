"""Offline HTTP benchmark contract checks."""
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

from scripts import benchmark_rag_api as bench

TOKEN = "synthetic.access.token"


def reply(code, data):
    request_id = str(uuid4())
    headers = {"X-Request-ID": request_id, "X-Process-Time-Ms": "1.2",
               "Cache-Control": "no-store", "WWW-Authenticate": "Bearer"}
    return httpx.Response(code, json={**data, **({"request_id": request_id} if code >= 400 else {})},
                          headers=headers)


def profile():
    return reply(200, {"id": str(uuid4()), "email": "private@example.com",
                       "full_name": "Private Name", "is_active": True, "role": "user"})


def ready():
    return reply(200, {"status": "ready", "checks": {
        name: {"status": "healthy"} for name in bench.CHECK_NAMES
    }})


class TestAuthenticatedBenchmark(unittest.IsolatedAsyncioTestCase):
    async def execute(self, mode, handler, *extra):
        args = bench.parse_args(["--mode", mode, "--requests", "1", "--warmup", "0", *extra])
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8000",
                                     transport=httpx.MockTransport(handler)) as client:
            return await bench.benchmark(args, client, access_token=TOKEN)

    async def test_unauthorized_never_sends_token(self):
        def handle(request):
            self.assertNotIn("Authorization", request.headers)
            return reply(401, {"error_code": "unauthorized"})
        result = await self.execute("unauthorized", handle)
        self.assertEqual(result["summary"]["valid"], 1)

    async def test_auth_does_not_persist_identity_or_token(self):
        def handle(request):
            self.assertEqual(request.headers["Authorization"], "Bearer " + TOKEN)
            return profile()
        result = await self.execute("auth", handle)
        self.assertEqual(result["summary"]["valid"], 1)
        serialized = json.dumps(result)
        for secret in (TOKEN, "private@example.com", "Private Name"):
            self.assertNotIn(secret, serialized)

    async def test_invalid_auth_preflight_then_validation(self):
        calls = []
        def handle(request):
            calls.append(request.url.path)
            self.assertEqual(request.headers["Authorization"], "Bearer " + TOKEN)
            if request.url.path.endswith("/me"):
                return profile()
            self.assertEqual(json.loads(request.content), {"query": ""})
            return reply(422, {"error_code": "validation_error"})
        result = await self.execute("invalid", handle)
        self.assertEqual(calls, [bench.PATHS["auth"], bench.PATHS["invalid"]])
        self.assertEqual(result["summary"]["valid"], 1)

    async def test_rag_aborts_on_auth_preflight_failure(self):
        calls = []
        def handle(request):
            calls.append(request.url.path)
            if request.url.path.endswith("/ready"):
                self.assertNotIn("Authorization", request.headers)
                return ready()
            return reply(401, {"error_code": "unauthorized"})
        result = await self.execute("rag", handle, "--allow-inference")
        self.assertEqual(calls, [bench.PATHS["ready"], bench.PATHS["auth"]])
        self.assertEqual(result["stop_reason"], "authentication_preflight_failed")
        self.assertEqual(result["summary"]["attempted"], 0)

    async def test_rag_success_after_preflights(self):
        calls = []
        def handle(request):
            calls.append(request.url.path)
            if request.url.path.endswith("/ready"):
                return ready()
            self.assertEqual(request.headers["Authorization"], "Bearer " + TOKEN)
            if request.url.path.endswith("/me"):
                return profile()
            return reply(200, {"status": "success", "request_id": "rag-id",
                               "answer": "Private answer [S1].", "sources": [{"citation_id": "S1"}]})
        result = await self.execute("rag", handle, "--allow-inference")
        self.assertEqual(calls, [bench.PATHS["ready"], bench.PATHS["auth"], bench.PATHS["rag"]])
        self.assertEqual(result["summary"]["valid"], 1)
        self.assertNotIn("Private answer", json.dumps(result))

    async def test_expired_token_stops_authenticated_waves(self):
        args = bench.parse_args(["--mode", "auth", "--requests", "3", "--concurrency", "1", "--warmup", "0"])
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8000",
              transport=httpx.MockTransport(lambda request: reply(401, {"error_code": "unauthorized"}))) as client:
            result = await bench.benchmark(args, client, access_token=TOKEN)
        self.assertEqual(result["summary"]["attempted"], 1)
        self.assertEqual(result["stop_reason"], "authentication_failed_no_further_requests")

    def test_public_modes_never_prompt(self):
        with patch.object(bench.getpass, "getpass", side_effect=AssertionError("unexpected prompt")):
            self.assertIsNone(bench.read_access_token("unauthorized"))
            self.assertIsNone(bench.read_access_token("ready"))

    def test_bad_token_format_rejected(self):
        with patch.dict(bench.os.environ, {"CYBERSHIELD_BENCHMARK_ACCESS_TOKEN": "Bearer bad token"}):
            with self.assertRaises(ValueError):
                bench.read_access_token("auth")


if __name__ == "__main__":
    unittest.main()
