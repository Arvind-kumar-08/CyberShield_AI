from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app.schemas.admin_ingestion_jobs import JobView, JobSummary
from app.api.routes.admin_ingestion_jobs_factory import job_monitoring_router
from app.services.ingestion import job_monitoring_repository as repo

NOW = datetime.now(timezone.utc)


def row(**changes):
    return dict(id=uuid4(), document_id=uuid4(), document_title="PDF", source_id=uuid4(),
                source_name="CERT-In", version_id=uuid4(), version_number=1,
                version_status="processing", is_current=False, requested_by=uuid4(),
                status="running", attempt_count=1, error_code=None, created_at=NOW-timedelta(seconds=100),
                updated_at=NOW, started_at=NOW-timedelta(seconds=20), finished_at=None,
                lease_expires_at=NOW+timedelta(seconds=10), preview_run_id=None,
                preview_chunks_sha256=None, preview_omitted_pages=None, preview_gate_passed=None,
                preview_approved_at=None, observed_at=NOW) | changes


def counts(**changes):
    return dict(total=5, queued=1, running=1, awaiting_review=1, succeeded=1, failed=1,
                expired_running=0, observed_at=NOW) | changes


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.conn=Mock()
        self.result=self.conn.execute.return_value
        self.text=patch.object(repo,"_text",side_effect=lambda sql:sql)
        self.text.start()
        self.addCleanup(self.text.stop)

    def test_running_elapsed(self):
        out=repo._view(row())
        self.assertEqual(out["latest_attempt_elapsed_seconds"],20)
        self.assertFalse(out["lease_expired"])
        JobView.model_validate(out)

    def test_expired_boundary(self):
        out=repo._view(row(lease_expires_at=NOW))
        self.assertTrue(out["lease_expired"])
        self.assertEqual(out["status"],"running")

    def test_nonnrunning_no_expired(self):
        out=repo._view(row(status="queued",lease_expires_at=None))
        self.assertFalse(out["lease_expired"])
        self.assertIsNone(out["latest_attempt_elapsed_seconds"])

    def test_terminal_duration(self):
        out=repo._view(row(status="succeeded",finished_at=NOW-timedelta(seconds=10),lease_expires_at=None))
        self.assertEqual(out["latest_attempt_elapsed_seconds"],10)

    def test_no_started_at(self):
        out=repo._view(row(status="failed",started_at=None,finished_at=NOW,lease_expires_at=None))
        self.assertIsNone(out["latest_attempt_elapsed_seconds"])

    def test_clock_skew_nonnegative(self):
        self.assertEqual(repo._view(row(started_at=NOW+timedelta(seconds=1)))["latest_attempt_elapsed_seconds"],0)

    def test_review_preview(self):
        out=repo._view(row(status="awaiting_review",lease_expires_at=None,preview_run_id="a"*32,
                           preview_chunks_sha256="b"*64,preview_omitted_pages=[2],preview_gate_passed=True))
        self.assertTrue(out["review_required"])
        self.assertEqual(out["preview"]["omitted_pages"],[2])
        self.assertIsNone(out["latest_attempt_elapsed_seconds"])
        JobView.model_validate(out)

    def test_approved_preview_retained(self):
        out=repo._view(row(status="queued",lease_expires_at=None,preview_run_id="a"*32,
                           preview_chunks_sha256="b"*64,preview_omitted_pages=[2],preview_gate_passed=True,
                           preview_approved_at=NOW))
        self.assertFalse(out["review_required"])
        self.assertEqual(out["preview"]["approved_at"],NOW)

    def test_invalid_error_redacted(self):
        self.assertEqual(repo._view(row(error_code="HTTP token=private"))["error_code"],"unclassified_failure")
        self.assertEqual(repo._view(row(error_code="lease_expired"))["error_code"],"lease_expired")

    def test_list_bound_filters_and_snapshot(self):
        r=row()
        self.result.mappings.return_value.one.return_value={"total":4,"observed_at":NOW}
        self.result.mappings.return_value.all.return_value=[r]
        out=repo.list_jobs(self.conn,status="running",document_id=r["document_id"],
                           version_id=r["version_id"],source_id=r["source_id"],lease_expired=False,limit=1,offset=2)
        self.assertEqual(out["items"],[repo._view(r)])
        self.assertEqual(out["total"],4)
        for call in self.conn.execute.call_args_list:
            sql,params=call.args
            self.assertIn("j.status=:status",sql)
            self.assertIn("=:lease_expired",sql)
            self.assertFalse(params["lease_expired"])
            self.assertEqual(params["document_id"],r["document_id"])
        self.assertIn("ORDER BY j.created_at DESC, j.id DESC",self.conn.execute.call_args.args[0])
        self.assertNotIn("lease_token",self.conn.execute.call_args.args[0])

    def test_empty_page(self):
        self.result.mappings.return_value.one.return_value={"total":9,"observed_at":NOW}
        self.result.mappings.return_value.all.return_value=[]
        self.assertEqual(repo.list_jobs(self.conn,offset=100)["total"],9)

    def test_invalid_pagination(self):
        for lim, off in ((0,0),(101,0),(1,-1),(1,100001),(True,0)):
            with self.assertRaises(ValueError):
                repo.list_jobs(self.conn,limit=lim,offset=off)
        self.conn.execute.assert_not_called()

    def test_detail_and_missing(self):
        r=row()
        self.result.mappings.return_value.one_or_none.return_value=r
        self.assertEqual(repo.get_job(self.conn,r["id"]),repo._view(r))
        self.result.mappings.return_value.one_or_none.return_value=None
        with self.assertRaisesRegex(repo.MonitoringFailure,"ingestion_job_not_found"):
            repo.get_job(self.conn,uuid4())

    def test_summary_zero_filled(self):
        self.result.mappings.return_value.one.return_value=counts(total=0,queued=0,running=0,awaiting_review=0,succeeded=0,failed=0)
        out=repo.summarize_jobs(self.conn)
        self.assertEqual(out["counts"],{s:0 for s in repo.STATUSES})
        JobSummary.model_validate(out)

    def test_summary_expired_subset(self):
        self.result.mappings.return_value.one.return_value=counts(expired_running=1)
        source=uuid4()
        out=repo.summarize_jobs(self.conn,source_id=source)
        self.assertEqual(sum(out["counts"].values()),out["total"])
        self.assertEqual(out["expired_running"],1)
        self.assertEqual(self.conn.execute.call_args.args[1],{"source_id":source})


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.service=Mock()
        self.job=repo._view(row())
        self.base="/api/v1/admin/ingestion/jobs"
        self.detail=self.base+"/"+str(self.job["id"])
        self.headers={"Authorization":"Bearer admin"}
        def auth(authorization:str|None=Header(None)):
            if authorization is None: raise HTTPException(401)
            if authorization!="Bearer admin": raise HTTPException(403)
            return SimpleNamespace(id=uuid4())
        app=FastAPI()
        @app.middleware("http")
        async def correlation(request,call_next):
            request.state.http_request_id="test-id"
            return await call_next(request)
        app.include_router(job_monitoring_router(auth,self.service),prefix="/api/v1")
        self.client=TestClient(app)
        self.addCleanup(self.client.close)

    def test_all_routes_protected(self):
        for url in (self.base,self.base+"/summary",self.detail):
            self.assertEqual(self.client.get(url).status_code,401)
            self.assertEqual(self.client.get(url,headers={"Authorization":"Bearer user"}).status_code,403)
        self.assertEqual(self.service.mock_calls,[])

    def test_list_filters(self):
        self.service.list.return_value=dict(items=[self.job],total=1,limit=1,offset=0,observed_at=NOW)
        r=self.client.get(self.base,headers=self.headers,params=dict(status="running",limit=1,lease_expired="false",
                            document_id=str(self.job["document_id"])))
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers["cache-control"],"no-store")
        self.service.list.assert_called_once_with(status="running",document_id=self.job["document_id"],version_id=None,
                                                   source_id=None,lease_expired=False,limit=1,offset=0)

    def test_summary_route_not_uuid(self):
        self.service.summary.return_value=dict(total=5,counts={s:1 for s in repo.STATUSES},expired_running=0,observed_at=NOW)
        r=self.client.get(self.base+"/summary",headers=self.headers)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json()["counts"]["awaiting_review"],1)
        self.service.get.assert_not_called()

    def test_detail_no_internal_extras(self):
        self.service.get.return_value=self.job|dict(lease_token="secret",storage_key="private",raw_error="private")
        r=self.client.get(self.detail,headers=self.headers)
        self.assertEqual(r.status_code,200)
        for k in ("lease_token","storage_key","raw_error"):
            self.assertNotIn(k,r.json())

    def test_invalid_filters(self):
        for q in ("status=ready","limit=0","offset=-1","source_id=not-uuid","lease_expired=maybe"):
            self.assertEqual(self.client.get(self.base+"?"+q,headers=self.headers).status_code,422)
        self.service.list.assert_not_called()

    def test_unknown_job(self):
        self.service.get.side_effect=repo.MonitoringFailure("ingestion_job_not_found")
        r=self.client.get(self.detail,headers=self.headers)
        self.assertEqual(r.status_code,404)
        self.assertEqual(r.json()["request_id"],"test-id")
        self.assertEqual(r.json()["error_code"],"ingestion_job_not_found")

    def test_unavailable(self):
        self.service.summary.side_effect=repo.MonitoringFailure("ingestion_monitoring_unavailable")
        r=self.client.get(self.base+"/summary",headers=self.headers)
        self.assertEqual(r.status_code,503)
        self.assertEqual(r.json()["error_code"],"ingestion_monitoring_unavailable")

    def test_no_mutations(self):
        for method in ("POST","PATCH","DELETE"):
            self.assertEqual(self.client.request(method,self.detail,headers=self.headers).status_code,405)


if __name__=="__main__":
    unittest.main()
