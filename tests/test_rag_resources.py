import asyncio
import unittest

from app.services.rag.rag_resources import (
    RAGResources,
    RAGResourceBusy,
    RAGResourcesClosed,
    finish_cleanup,
)


def make_owner():
    return RAGResources(
        embedder=object(),
        reranker=None,
        reranker_model=None,
        generation_config=None,
        providers={},
    )


class TestRAGResources(unittest.IsolatedAsyncioTestCase):
    async def test_lease_serializes_requests(self):
        owner = make_owner()
        entered = asyncio.Event()

        async def second():
            async with owner.lease():
                entered.set()

        async with owner.lease() as actual:
            self.assertIs(actual, owner)
            task = asyncio.create_task(second())
            await asyncio.sleep(0)
            self.assertFalse(entered.is_set())

        await task
        self.assertTrue(entered.is_set())

    async def test_busy_times_out_without_leaking_slot(self):
        owner = make_owner()
        async with owner.lease():
            with self.assertRaises(RAGResourceBusy):
                async with owner.lease(timeout_seconds=0.01):
                    self.fail("second request entered busy lease")

        async with owner.lease(timeout_seconds=0.1):
            pass

    async def test_exception_releases_lease(self):
        owner = make_owner()
        with self.assertRaises(ValueError):
            async with owner.lease():
                raise ValueError("injected error")
        async with owner.lease(timeout_seconds=0.1):
            pass

    async def test_shutdown_waits_for_active_lease(self):
        owner = make_owner()
        async with owner.lease():
            shutdown = asyncio.create_task(owner.stop_accepting())
            await asyncio.sleep(0)
            self.assertFalse(shutdown.done())
            with self.assertRaises(RAGResourcesClosed):
                async with owner.lease():
                    self.fail("entered closing owner")
        await shutdown
        with self.assertRaises(RAGResourcesClosed):
            async with owner.lease():
                self.fail("entered closed owner")

    async def test_cancelled_waiter_does_not_leak_lock(self):
        owner = make_owner()
        async def wait_for_lease():
            async with owner.lease():
                pass
        async with owner.lease():
            task = asyncio.create_task(wait_for_lease())
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        async with owner.lease(timeout_seconds=0.1):
            pass

    async def test_cancelled_request_drains_cleanup_before_unlock(self):
        owner = make_owner()
        cleanup_started = asyncio.Event()
        allow_cleanup = asyncio.Event()

        async def cleanup():
            cleanup_started.set()
            await allow_cleanup.wait()

        async def request():
            async with owner.lease():
                try:
                    await asyncio.Event().wait()
                finally:
                    await finish_cleanup(cleanup())

        task = asyncio.create_task(request())
        await asyncio.sleep(0)
        task.cancel()
        await cleanup_started.wait()
        task.cancel()
        await asyncio.sleep(0)
        try:
            with self.assertRaises(RAGResourceBusy):
                async with owner.lease(timeout_seconds=0.01):
                    self.fail("worker cleanup still active")
        finally:
            allow_cleanup.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        async with owner.lease(timeout_seconds=0.1):
            pass


if __name__ == "__main__":
    unittest.main()
