import asyncio
from dataclasses import asdict
from types import SimpleNamespace
import unittest

from app.services.guardrails.input_guard import InputGuard, strict_input_parser

class Fake:
    def __init__(self, verdict="no", status="passed", *, text=None, error=None, skip=False, delay=0):
        self.verdict, self.status, self.text, self.error, self.skip, self.delay = verdict,status,text,error,skip,delay
        self.calls = []
    async def check_async(self, messages, *, rail_types):
        self.calls.append((messages, rail_types))
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        if not self.skip:
            strict_input_parser(self.verdict)
        return SimpleNamespace(status=self.status,content=self.text if self.text is not None else messages[0]["content"])

class Tests(unittest.IsolatedAsyncioTestCase):
    async def check(self, engine, query="safe question", timeout=1):
        return await InputGuard(engine,"input",timeout=timeout).check(query)

    async def test_allowed(self):
        engine=Fake()
        d=await self.check(engine)
        self.assertTrue(d.allowed)
        self.assertEqual(engine.calls,[([{"role":"user","content":"safe question"}], ["input"])])

    async def test_blocked(self):
        d=await self.check(Fake("yes","blocked"))
        self.assertEqual(d.status,"blocked")
        self.assertIsNotNone(d.public_message)

    async def test_malformed(self):
        for v in ("", "no, yes", "no explanation", "safe", None):
            with self.subTest(v=v):
                self.assertEqual((await self.check(Fake(v))).status,"unavailable")

    async def test_missing_parser(self):
        self.assertEqual((await self.check(Fake(skip=True))).status,"unavailable")

    async def test_contradiction(self):
        self.assertEqual((await self.check(Fake("yes","passed"))).status,"unavailable")
        self.assertEqual((await self.check(Fake("no","blocked"))).status,"unavailable")

    async def test_modified(self):
        self.assertEqual((await self.check(Fake("no","modified",text="new"))).status,"unavailable")
        self.assertEqual((await self.check(Fake("no","passed",text="new"))).status,"unavailable")

    async def test_timeout(self):
        d=await self.check(Fake(delay=.1),timeout=.01)
        self.assertEqual((d.status,d.reason),("unavailable","rail_timeout"))

    async def test_error_no_leak(self):
        d=await self.check(Fake(error=RuntimeError("PRIVATE_TOKEN")))
        self.assertEqual(d.status,"unavailable")
        self.assertNotIn("PRIVATE_TOKEN",str(asdict(d)))

    async def test_invalid_not_called(self):
        for q in ("", " ", "x"*501, "a\x00b", None):
            engine=Fake()
            d=await self.check(engine,q)
            self.assertEqual(d.status,"invalid_input")
            self.assertFalse(d.attempted)
            self.assertEqual(engine.calls,[])

    async def test_original_preserved(self):
        engine=Fake()
        self.assertTrue((await self.check(engine,"  original  ")).allowed)
        self.assertEqual(engine.calls[0][0][0]["content"],"  original  ")

    async def test_casefold(self):
        self.assertTrue((await self.check(Fake("  NO\n"))).allowed)

    async def test_unknown_status(self):
        self.assertEqual((await self.check(Fake(status=None))).status,"unavailable")

    async def test_concurrent_receipt_isolation(self):
        a,b=await asyncio.gather(self.check(Fake("no","passed",delay=.01)),self.check(Fake("yes","blocked")))
        self.assertTrue(a.allowed)
        self.assertEqual(b.status,"blocked")

    async def test_cancel_propagates(self):
        task=asyncio.create_task(self.check(Fake(delay=1)))
        await asyncio.sleep(.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_timeout_config(self):
        for n in (0, -1, float("nan"), float("inf"),61):
            with self.assertRaises(ValueError):
                InputGuard(Fake(),"input",timeout=n)

    def test_parser_fail_closed(self):
        self.assertEqual(strict_input_parser("no"),(True,[]))
        self.assertEqual(strict_input_parser("yes"),(False,[]))
        self.assertEqual(strict_input_parser("unknown"),(False,[]))
