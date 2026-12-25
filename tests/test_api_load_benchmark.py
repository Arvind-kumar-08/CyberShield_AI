import asyncio
import unittest
import httpx
from scripts.benchmark_api_load import (
    distribution, parse_args, sample, stage, summarize, Sample, validate,
)


class LoadBenchmarkTests(unittest.TestCase):
    def test_defaults(self):
        a = parse_args([])
        self.assertEqual(a.mode, "live")
        self.assertEqual(a.concurrency, [1, 5, 10, 20])

    def test_budget(self):
        for args in (["--concurrency", "21"], ["--requests", "101"],
                     ["--concurrency", "5", "1"], ["--timeout", "nan"]):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                parse_args(args)

    def test_percentiles(self):
        result = distribution(list(range(1, 101)))
        self.assertEqual((result["p50"], result["p95"], result["p99"]), (50, 95, 99))
        self.assertIsNone(distribution([]))

    def test_expected_413(self):
        r = httpx.Response(413, json={"error_code":"payload_too_large","request_id":"x"},
                           headers={"X-Request-ID":"x","Cache-Control":"no-store"})
        self.assertIsNone(validate("oversized", r))
        self.assertIsNotNone(validate("live", r))

    def test_degraded_readiness(self):
        self.assertIsNotNone(validate("ready", httpx.Response(200, json={"status":"degraded"})))

    def test_bad_json(self):
        self.assertEqual(validate("live", httpx.Response(200, text="error")), "invalid_json")

    def test_transport_error(self):
        async def run():
            def handler(request):
                raise httpx.ReadTimeout("do not log")
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                         base_url="http://127.0.0.1") as client:
                s = await sample(client, "live")
                self.assertEqual(s.error, "ReadTimeout")
                self.assertIsNone(s.http_status)
        asyncio.run(run())

    def test_concurrency_and_counts(self):
        async def run():
            active = peak = calls = 0
            async def handler(request):
                nonlocal active, peak, calls
                self.assertEqual(request.url.path, "/health/live")
                self.assertNotIn("authorization", request.headers)
                calls += 1
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0.002)
                active -= 1
                return httpx.Response(200, json={"status":"alive"})
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                         base_url="http://127.0.0.1") as client:
                result = await stage(client, "live", 11, 3)
            self.assertEqual((calls, peak), (11, 3))
            self.assertEqual(result["summary"]["valid"], 11)
        asyncio.run(run())

    def test_summary_separates_failures(self):
        s = summarize([Sample(12,200,True), Sample(30,503,False,"unexpected_http_status"),
                       Sample(40,None,False,"ReadTimeout")], 1)
        self.assertEqual(s["valid"], 1)
        self.assertEqual(s["failed"], 2)
        self.assertEqual(s["latency_ms_valid"]["count"], 1)
        self.assertEqual(s["latency_ms_all"]["count"], 3)
        self.assertEqual(s["http_status_counts"], {"200":1,"503":1})


if __name__ == "__main__":
    unittest.main()
