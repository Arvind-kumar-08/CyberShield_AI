"""Wiring tests against existing real RBAC dependencies and mocked auth service."""
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.api import auth_dependencies as auth_deps
from app.api.routes import admin_monitoring
from app.api.http_middleware import configure_http
from app.schemas.auth import PublicUser
from app.services.auth.auth_service import AuthService
from app.services.observability.loki_client import LokiClient


class AdminMonitoringRBACTests(unittest.TestCase):
    def setUp(self):
        app=FastAPI()
        configure_http(app)
        app.include_router(admin_monitoring.router,prefix="/api/v1")
        self.service=Mock(spec=AuthService)
        self.service.authenticate.return_value=PublicUser(
            id=uuid4(),email="sample@example.com",full_name="Example",role="user",is_active=True)
        app.dependency_overrides[auth_deps.get_auth_service]=lambda:self.service
        self.client=TestClient(app)
        self.addCleanup(self.client.close)
        self.base="/api/v1/admin/monitoring/requests"
        self.headers={"Authorization":"Bearer synthetic-test-token"}
        self.fetch=patch.object(LokiClient,"_fetch",return_value=[])
        self.upstream=self.fetch.start()
        self.addCleanup(self.fetch.stop)

    def test_missing_token(self):
        self.assertEqual(self.client.get(self.base).status_code,401)
        self.upstream.assert_not_called()

    def test_regular_user_cannot_read_any_monitoring_endpoint(self):
        for suffix in ("","/"+str(uuid4()),"/"+str(uuid4())+"/payload"):
            self.assertEqual(self.client.get(self.base+suffix,headers=self.headers).status_code,403)
        self.upstream.assert_not_called()

    def test_existing_admin_dependency_allows_admin(self):
        self.service.authenticate.return_value=self.service.authenticate.return_value.model_copy(update={"role":"admin"})
        response=self.client.get(self.base,headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        self.upstream.assert_called_once()

    def test_no_payload_access_outside_local_environment(self):
        self.service.authenticate.return_value=self.service.authenticate.return_value.model_copy(update={"role":"admin"})
        with patch.object(admin_monitoring,"settings",Mock(APP_ENV="production")), \
                patch.dict("os.environ",{"OBSERVABILITY_ADMIN_PAYLOAD_ACCESS":"true"}):
            response=self.client.get(self.base+"/"+str(uuid4())+"/payload",headers=self.headers)
        self.assertEqual(response.status_code,403)
        self.upstream.assert_not_called()
