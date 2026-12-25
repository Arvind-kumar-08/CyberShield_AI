"""HTTP contract with mocked persistence; no live DB or provider calls."""
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from app.api.routes.admin_documents import router
from app.api.auth_dependencies import get_current_user
from app.api.http_errors import register_exception_handlers
from app.schemas.auth import PublicUser
from app.schemas.document_upload import UploadAccepted
from app.services.ingestion.upload_errors import UploadFailure

class UploadAPITests(TestCase):
    def setUp(self):
        self.app=FastAPI(); register_exception_handlers(self.app); self.app.include_router(router,prefix='/api/v1')
        self.user=PublicUser(id=uuid4(),email='admin@example.com',full_name='Admin',role='admin',is_active=True)
        self.app.dependency_overrides[get_current_user]=lambda:self.user
        self.client=TestClient(self.app); self.addCleanup(self.client.close)
        self.path='/api/v1/admin/documents/upload'
        self.meta={'source_id':str(uuid4()),'title':'Upload test','source_url':'https://example.com/file.pdf'}
        self.mock=patch('app.api.routes.admin_documents.queue_upload').start(); self.addCleanup(patch.stopall)
        self.mock.return_value=UploadAccepted(document_id=uuid4(),version_id=uuid4(),job_id=uuid4(),version_number=1,content_hash='a'*64,file_size_bytes=12,page_count=1)
    def post(self, meta=None): return self.client.post(self.path,data=self.meta if meta is None else meta,files={'file':('x.pdf',b'%PDF-test','application/pdf')})
    def test_admin(self):
        r=self.post(); self.assertEqual(r.status_code,202,r.text); self.assertEqual(r.json()['status'],'queued'); self.mock.assert_called_once()
    def test_user(self):
        self.user=self.user.model_copy(update={'role':'user'}); self.assertEqual(self.post().status_code,403); self.mock.assert_not_called()
    def test_unauthenticated(self):
        def deny(): raise HTTPException(401)
        self.app.dependency_overrides[get_current_user]=deny; self.assertEqual(self.post().status_code,401); self.mock.assert_not_called()
    def test_invalid_metadata(self):
        r=self.post({'title':'no source'}); self.assertEqual(r.status_code,422); self.assertEqual(r.json()['error_code'],'invalid_upload_form'); self.mock.assert_not_called()
    def test_duplicate(self):
        self.mock.side_effect=UploadFailure('duplicate_document_content'); r=self.post(); self.assertEqual(r.status_code,409); self.assertEqual(r.json()['error_code'],'duplicate_document_content')
    def test_wrong_content_type(self):
        self.assertEqual(self.client.post(self.path,json=self.meta).status_code,422); self.mock.assert_not_called()
    def test_http_body_limit(self):
        from app.services.ingestion.upload_config import UploadConfig
        with patch('app.api.routes.admin_documents.configuration',return_value=UploadConfig(max_upload_mib=1)):
            r=self.client.post(self.path,data=self.meta,files={'file':('x.pdf',b'x'*(1200*1024),'application/pdf')})
        self.assertEqual(r.status_code,413); self.assertEqual(r.json()['error_code'],'upload_too_large'); self.mock.assert_not_called()
    def test_openapi(self):
        schema=self.app.openapi()['paths'][self.path]['post']; self.assertIn('multipart/form-data',schema['requestBody']['content'])
