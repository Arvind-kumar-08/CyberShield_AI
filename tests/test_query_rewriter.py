import asyncio
import json
import importlib.util
import unittest
from types import SimpleNamespace

from app.services.query_rewriting.query_rewriter import QueryRewriter, RewriteSettings


class FakeChain:
    def __init__(self, content=None, error=None, delay=0):
        self.content, self.error, self.delay = content, error, delay
        self.calls = []

    async def ainvoke(self, value):
        self.calls.append(value)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return SimpleNamespace(content=self.content, usage_metadata={
            "input_tokens": 10, "output_tokens": 5, "total_tokens": 15})


class RewriteTests(unittest.IsolatedAsyncioTestCase):
    async def check(self, q, content=None, mode="always", error=None, delay=0, timeout=1):
        c = FakeChain(content, error, delay)
        r = await QueryRewriter(RewriteSettings(mode=mode, timeout_seconds=timeout), c).rewrite(q)
        return r, c

    async def test_disabled(self):
        r, c = await self.check("fake mails", mode="off")
        self.assertEqual((r.status, r.retrieval_query, c.calls), ("disabled", "fake mails", []))

    async def test_skip(self):
        r, c = await self.check("What is phishing?", mode="conditional")
        self.assertEqual(r.status, "skipped")
        self.assertFalse(c.calls)

    async def test_rewrite(self):
        r, c = await self.check("fake mails", '{"action":"rewrite","query":"How can users identify phishing emails?"}', mode="conditional")
        self.assertEqual(r.status, "rewritten")
        self.assertEqual(r.original_query, "fake mails")
        self.assertEqual(r.usage.total_tokens, 15)
        self.assertEqual(len(c.calls), 1)
        self.assertEqual(json.loads(c.calls[0]["query_json"]), {"query":"fake mails"})

    async def test_keep(self):
        r, _ = await self.check("What is phishing?", '{"action":"keep","query":"What is phishing?"}')
        self.assertEqual(r.status, "kept")

    async def test_keep_mismatch(self):
        r, _ = await self.check("fake mails", '{"action":"keep","query":"other topic"}')
        self.assertEqual((r.reason, r.retrieval_query), ("keep_mismatch", "fake mails"))

    async def test_invalid_output(self):
        for bad in ("text", '{"action":"rewrite","query":""}', '{"action":"rewrite","query":"test","extra":1}',
                    '{"action":"rewrite","query":"a\\nb"}', '{"action":"rewrite","query":123}'):
            r, _ = await self.check("fake mails", bad)
            self.assertEqual((r.status, r.retrieval_query), ("fallback", "fake mails"))
            self.assertEqual(r.usage.total_tokens, 15)

    async def test_long_output(self):
        r, _ = await self.check("fake mails", json.dumps({"action":"rewrite","query":"x"*501}))
        self.assertEqual(r.status, "fallback")

    async def test_protected_terms(self):
        for q, changed in (("OTP safety", "account safety"), ("2024 attacks", "2025 attacks"),
                           ("access without password", "access with password"), ('"Bank ABC" security', "bank security")):
            r, _ = await self.check(q, json.dumps({"action":"rewrite","query":changed}))
            self.assertEqual((r.reason, r.retrieval_query), ("protected_term_changed", q))

    async def test_provider_error(self):
        r, c = await self.check("fake mails", error=RuntimeError("sensitive error"))
        self.assertEqual(r.reason, "provider_error")
        self.assertIsNone(r.usage.total_tokens)
        self.assertNotIn("sensitive error", r.model_dump_json())
        self.assertEqual(len(c.calls), 1)

    async def test_timeout(self):
        r, _ = await self.check("fake mails", delay=.05, timeout=.01)
        self.assertEqual((r.reason, r.retrieval_query), ("timeout", "fake mails"))

    async def test_missing_chain(self):
        r = await QueryRewriter(RewriteSettings(mode="always")).rewrite("fake mails")
        self.assertEqual(r.reason, "chain_unavailable")
        self.assertFalse(r.attempted)

    async def test_bad_input(self):
        for q in ("", " ", "x"*501):
            with self.assertRaises(ValueError):
                await QueryRewriter(RewriteSettings(mode="off")).rewrite(q)

    @unittest.skipUnless(importlib.util.find_spec("langchain_core"), "LangChain not installed")
    async def test_lcel_prompt_chain(self):
        from langchain_core.runnables import RunnableLambda
        from langchain_core.messages import AIMessage
        from app.services.query_rewriting.query_rewriter import build_prompt_chain
        def respond(prompt):
            messages = prompt.to_messages()
            self.assertEqual(messages[0].type, "system")
            self.assertEqual(json.loads(messages[1].content), {"query": "fake mails {test}"})
            return AIMessage(content='{"action":"rewrite","query":"How to identify fake emails?"}')
        chain = build_prompt_chain(RunnableLambda(respond))
        r = await QueryRewriter(RewriteSettings(mode="always"), chain).rewrite("fake mails {test}")
        self.assertEqual(r.status, "rewritten")

    async def test_cancellation_propagates(self):
        c = FakeChain(delay=1)
        task = asyncio.create_task(QueryRewriter(RewriteSettings(mode="always"), c).rewrite("fake mails"))
        await asyncio.sleep(.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task


if __name__ == "__main__":
    unittest.main()
