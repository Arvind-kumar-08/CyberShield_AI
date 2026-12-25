"""Check the actual installed auth and RAG call sites, without external I/O."""
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException, Request, Response

from app.api.routes import auth
from app.api.dependencies import get_rag_service
from app.services.security.rate_limiter import RateDecision


def request():
    return Request({"type": "http", "method": "POST", "path": "/",
                    "client": ("192.0.2.10", 5000), "headers": [], "state": {}})


class WiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_rag_rejection_precedes_lease(self):
        with patch("app.api.rate_limits._redis_decision",
                   return_value=RateDecision(False, 0, 20)) as backend, \
             patch("app.api.rate_limits.get_rate_limit_settings") as settings, \
             patch("app.api.dependencies.open_rag_service") as lease:
            settings.return_value = Mock(enabled=True, rag_requests=10, rag_window_seconds=60)
            user_id = uuid4()
            generator = get_rag_service(request(), Mock(id=user_id), Mock())
            try:
                with self.assertRaises(HTTPException) as caught:
                    await anext(generator)
                self.assertEqual(caught.exception.status_code, 429)
                backend.assert_called_once_with("rag", str(user_id), limit=10, window_seconds=60)
                lease.assert_not_called()
            finally:
                await generator.aclose()

    async def test_auth_rejections_precede_service_and_semaphore(self):
        for name in ("login", "register", "refresh"):
            with self.subTest(name=name), \
                 patch("app.api.rate_limits._redis_decision", return_value=RateDecision(False, 0, 20)), \
                 patch("app.api.rate_limits.get_rate_limit_settings") as settings, \
                 patch("app.api.routes.auth.auth_slot") as slot:
                settings.return_value = Mock(enabled=True, **{f"{name}_requests": 5, f"{name}_window_seconds": 60})
                service = Mock()
                with self.assertRaises(HTTPException) as caught:
                    getattr(auth, name)(request=request(), payload=Mock(), response=Response(), service=service)
                self.assertEqual(caught.exception.status_code, 429)
                slot.assert_not_called()
                getattr(service, name).assert_not_called()
