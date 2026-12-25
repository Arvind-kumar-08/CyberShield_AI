from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, MagicMock, patch
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from app.schemas.admin_ingestion_actions import ApproveRequest, RetryRequest
from app.services.ingestion import job_actions as actions
from app.api.routes.admin_ingestion_actions_factory import actions_router

NOW=datetime.now(timezone.utc)
JOB=uuid4()
VERSION=uuid4()
ACTOR=uuid4()

def row(**kw):
    return dict(job_id=JOB,version_id=VERSION,job_status="awaiting_review",version_status="pending",
        active=True,is_current=False,chunk_count=0,lease_token=None,lease_expires_at=None,
        preview_run_id="a"*32,preview_chunks_sha256="b"*64,preview_omitted_pages=[2,5],
        preview_gate_passed=True,preview_approved_at=None,updated_at=NOW,error_code=None,
        attempt_count=1,storage_key="data/knowledge_base/uploads/"+"c"*32+".pdf",
        content_hash="d"*64,file_size_bytes=50,page_count=5)|kw

def payload(**kw):
    return dict(expected_updated_at=NOW.isoformat(),run_id="a"*32,chunks_sha256="b"*64,
                reviewed_pages=[2,5])|kw

class PolicyTests(TestCase):
    def test_valid_review(self):
        self.assertEqual(actions.review_state(row()).omitted_pages,(2,5))
    def test_blocked_review(self):
        for changes in (dict(active=False),dict(is_current=True),dict(chunk_count=1),
                        dict(lease_token=uuid4()),dict(job_status="running"),dict(preview_approved_at=NOW)):
            with self.subTest(changes=changes),self.assertRaises(actions.ActionFailure):
                actions.review_state(row(**changes))
    def test_retry_requires_approval(self):
        with self.assertRaises(actions.ActionFailure):
            actions.retry_state(row(job_status="failed",version_status="failed",error_code="embedding_failed"))
    def test_retry_preserves_approved_preview(self):
        self.assertTrue(actions.retry_state(row(job_status="failed",version_status="failed",
            error_code="embedding_failed",preview_approved_at=NOW)).can_embed)
    def test_retry_without_preview(self):
        self.assertIsNone(actions.retry_state(row(job_status="failed",version_status="failed",
            error_code="prepare_failed",preview_run_id=None)))
    def test_terminal_failures(self):
        for code in ("structural_gate_failed","validate_preview_failed",None):
            with self.subTest(code=code),self.assertRaises(actions.ActionFailure):
                actions.retry_state(row(job_status="failed",version_status="failed",error_code=code,preview_approved_at=NOW))
    def test_stale_timestamp(self):
        with self.assertRaises(actions.ActionFailure):
            actions.guard_stamp(row(),NOW-timedelta(seconds=1))
    def test_wrong_hash_no_db_write(self):
        service=actions.JobActions(Mock(),".")
        service.snapshot=Mock(return_value=row())
        with self.assertRaisesRegex(actions.ActionFailure,"review_identity_mismatch"):
            service.mutate(JOB,ApproveRequest(**payload(chunks_sha256="f"*64)),ACTOR,"approve")
        service.engine.begin.assert_not_called()
    def test_stale_after_artifact_validation(self):
        engine=MagicMock()
        service=actions.JobActions(engine,".")
        service.snapshot=Mock(return_value=row())
        with patch.object(actions,"validated_preview"), patch.object(actions,"read_state",
            return_value=row(updated_at=NOW+timedelta(seconds=1))), patch.object(actions,"approve_review") as approve:
            with self.assertRaisesRegex(actions.ActionFailure,"job_state_changed"):
                service.mutate(JOB,ApproveRequest(**payload()),ACTOR,"approve")
            approve.assert_not_called()
    def test_successful_approval_delegation(self):
        engine=MagicMock()
        service=actions.JobActions(engine,".")
        before=row();service.snapshot=Mock(return_value=before)
        after=row(job_status="queued",preview_approved_at=NOW,updated_at=NOW+timedelta(seconds=1))
        with patch.object(actions,"validated_preview"),patch.object(actions,"read_state",side_effect=[before,after]),patch.object(actions,"approve_review") as approve:
            result=service.mutate(JOB,ApproveRequest(**payload()),ACTOR,"approve")
            self.assertEqual(result["status"],"queued")
            approve.assert_called_once()

class RouteTests(TestCase):
    def setUp(self):
        def admin(authorization:str|None=Header(default=None)):
            if not authorization: raise HTTPException(401)
            if authorization!="admin": raise HTTPException(403)
            return SimpleNamespace(id=ACTOR)
        self.service=Mock()
        self.service.mutate.return_value=dict(job_id=JOB,version_id=VERSION,updated_at=NOW,
                                              action="approve",status="queued",version_status="pending")
        app=FastAPI()
        app.include_router(actions_router(admin,self.service),prefix="/api/v1")
        self.client=TestClient(app)
        self.url=f"/api/v1/admin/ingestion/jobs/{JOB}"
        self.headers={"Authorization":"admin"}
    def test_guest_and_user_denied(self):
        for headers,status in (({},401),({"Authorization":"user"},403)):
            self.assertEqual(self.client.post(self.url+"/approve",json=payload(),headers=headers).status_code,status)
        self.service.mutate.assert_not_called()
    def test_approve(self):
        r=self.client.post(self.url+"/approve",json=payload(),headers=self.headers)
        self.assertEqual(r.status_code,202)
        self.assertEqual(r.headers["Cache-Control"],"no-store")
        self.assertEqual(self.service.mutate.call_args.args[2:],(ACTOR,"approve"))
    def test_invalid_pages(self):
        for pages in ([2,2],["2"],[0],[True],[]):
            self.assertEqual(self.client.post(self.url+"/approve",json=payload(reviewed_pages=pages),headers=self.headers).status_code,422)
        self.service.mutate.assert_not_called()
    def test_naive_timestamp(self):
        self.assertEqual(self.client.post(self.url+"/retry",json={"expected_updated_at":"2026-01-01T00:00:00"},headers=self.headers).status_code,422)
    def test_retry_conflict(self):
        self.service.mutate.side_effect=actions.ActionFailure("retry_not_allowed")
        r=self.client.post(self.url+"/retry",json={"expected_updated_at":NOW.isoformat()},headers=self.headers)
        self.assertEqual(r.status_code,409)
        self.assertEqual(r.json()["error_code"],"retry_not_allowed")
    def test_source_download(self):
        self.service.source.return_value=b"%PDF-test"
        r=self.client.get(self.url+"/review/source",headers=self.headers)
        self.assertEqual(r.content,b"%PDF-test")
        self.assertEqual(r.headers["Cache-Control"],"no-store")
        self.assertEqual(r.headers["X-Content-Type-Options"],"nosniff")
    def test_review(self):
        self.service.review.return_value=dict(job_id=JOB,version_id=VERSION,updated_at=NOW,
            run_id="a"*32,chunks_sha256="b"*64,omitted_pages=[2,5],page_count=5,accepted_chunks=8)
        r=self.client.get(self.url+"/review",headers=self.headers)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json()["omitted_pages"],[2,5])
