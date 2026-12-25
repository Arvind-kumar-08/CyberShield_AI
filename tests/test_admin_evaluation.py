from datetime import datetime,timedelta,timezone
from uuid import uuid4
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock,patch
from fastapi import FastAPI,Header,HTTPException
from fastapi.testclient import TestClient
from app.api.routes.admin_evaluation_factory import evaluation_router
from app.services.evaluation import admin_repository as repo
from app.services.evaluation.dataset_candidates import sha256
from app.schemas.admin_evaluation import JobView

NOW=datetime.now(timezone.utc)
METRICS=("faithfulness","answer_relevance","answer_completeness","citation_correctness","citation_coverage","context_relevance")

def job_row(**overrides):
    return dict(id=uuid4(),ingestion_job_id=uuid4(),document_id=uuid4(),document_title="Synthetic PDF",
                source_id=uuid4(),source_name="Source",version_id=uuid4(),version_number=1,version_status="ready",
                is_current=False,profile="continuous-v1",run_key="initial",status="running",attempt_count=1,max_attempts=3,
                error_code=None,created_at=NOW,available_at=NOW,updated_at=NOW,
                started_at=NOW-timedelta(seconds=10),finished_at=None,lease_expires_at=NOW+timedelta(seconds=30),
                scope_sha256=None,dataset_sha256=None,report_sha256=None,summary=None,has_report=False,observed_at=NOW)|overrides

def report_row():
    j=job_row(status="needs_review",finished_at=NOW,lease_expires_at=None,has_report=True,
              scope_sha256="a"*64,dataset_sha256="b"*64,summary={"evaluated":3})
    v=str(j["version_id"]); base=str(uuid4())
    scope={"version_id":v,"source_sha256":"c"*64,"chunk_count":4,"embedding_model":"embed-model","input_format":"qa-v1"}
    versions={"baseline":{base:["d"*64,4]},"candidate":{base:["d"*64,4],v:["c"*64,4]}}
    config=dict(judge_model="gemini",judge_prompt_version="judge-v1",rewrite=dict(mode="conditional",model="rewrite",
      timeout_seconds=5,max_output_tokens=512,prompt_version="rewrite-v1"),reranking_enabled=True,
      retrieval_timeout_seconds=20,rerank_timeout_seconds=10,caches_enabled=False,guardrails_required=True,delay_seconds=60)
    case=dict(actual_status="success",evaluation_status="evaluated",retrieval=dict(returned_chunks=5,gold_pages=1,
      matched_gold_pages=1,page_recall=1.0,hit=True,reciprocal_rank=1.0),pipeline_ms=1000.0,judge_latency_ms=200.0,
      metrics={m:1.0 for m in METRICS},provider="groq",model="model-v1",
      judge_usage=dict(prompt_token_count=10,candidates_token_count=5,total_token_count=15))
    delta=dict(paired_questions=3,baseline_mean=0.5,candidate_mean=1.0,delta=0.5)
    usage=dict(input_tokens=20,output_tokens=10,total_tokens=30)
    raw=dict(report_version="continuous-worker-v1",status="needs_review",job_id=str(j["id"]),version_id=v,
     attempt=j["attempt_count"],scope_sha256=j["scope_sha256"],frozen_dataset_sha256=j["dataset_sha256"],
     inputs={"private_future_field":"private"},elapsed_ms=5000,
     dataset_generation=dict(dataset_sha256="e"*64,model="gemini",latency_ms=400,usage=usage),
     evaluation_model_usage=dict(scope="candidate_generator_and_semantic_judges_only",reported_calls=7,known=usage,
       missing=dict(input_tokens=0,output_tokens=0,total_tokens=0)),
     target=dict(report_version="target-evaluation-v1",status="needs_review",scope_mode="target_only",scope=scope,
        scope_sha256=sha256(scope),dataset_sha256="e"*64,review_status="provisional",semantic_labels_verified=False,
        results=[dict(question_id=f"candidate_{i}",**case) for i in range(3)],configuration=config,
        summary=dict(planned=3,attempted=3,semantically_evaluated=3,operational_errors=0,outcomes={"success":3},
           answerable_success_rate_all_attempted=1,answerable_success_rate_decided=1,decided_questions=3,
           retrieval=dict(measured_questions=3,hit_rate=1,page_recall=1,mrr=1),
           metrics={m:dict(mean=1,evaluated_questions=3) for m in METRICS})),
     regression=dict(report_version="continuous-regression-v1",status="needs_review",dataset_sha256="b"*64,
       dataset_review_status="frozen",candidate_answerability_verified=False,
       selection=dict(profile="paired-stratified-v1",selected=3,total_test_questions=6,full_test_split=False),
       scopes={k:dict(versions=v,sha256=sha256(v)) for k,v in versions.items()},
       pairs=[dict(question_id=f"q{i}",expected_answerable=True,baseline=deepcopy(case),candidate=deepcopy(case)) for i in range(3)],
       summary=dict(paired_questions=3,operational_errors=0,status_changes=[],answerability_review_required=[],
         route_changed_questions=[],semantic_deltas={m:delta for m in METRICS},
         retrieval_deltas={m:delta for m in ("hit","page_recall","reciprocal_rank")}),configuration=config))
    return j|dict(report=raw,report_sha256=sha256(raw))

class RepoTests(TestCase):
    def setUp(self):
        self.conn=Mock()
        self.result=self.conn.execute.return_value.mappings.return_value
        p=patch.object(repo,"_text",side_effect=lambda x:x);p.start();self.addCleanup(p.stop)

    def test_running_metadata(self):
        result=repo._view(job_row())
        self.assertEqual(result["latest_attempt_elapsed_seconds"],10)
        self.assertFalse(result["lease_expired"])
        JobView.model_validate(result)

    def test_expired_boundary(self):
        self.assertTrue(repo._view(job_row(lease_expires_at=NOW))["lease_expired"])

    def test_queued_elapsed_not_counted(self):
        self.assertIsNone(repo._view(job_row(status="queued",lease_expires_at=None))["latest_attempt_elapsed_seconds"])

    def test_error_redaction(self):
        self.assertEqual(repo._view(job_row(error_code="Bearer secret"))["error_code"],"unclassified_failure")

    def test_unsafe_summary_fails_closed(self):
        with self.assertRaisesRegex(repo.EvaluationReadError,"evaluation_monitoring_unavailable"):
            repo._view(job_row(summary={"password":"secret"}))

    def test_bound_list_filters(self):
        r=job_row()
        self.result.one.return_value={"total":1,"observed_at":NOW}
        self.result.all.return_value=[r]
        self.assertEqual(repo.list_jobs(self.conn,status="running",profile="continuous-v1",version_id=r["version_id"],
                                       lease_expired=False,limit=1,offset=0)["total"],1)
        sql,params=self.conn.execute.call_args.args
        self.assertIn("j.profile=:profile",sql);self.assertIn("j.status=:status",sql)
        self.assertIn("LIMIT :limit OFFSET :offset",sql)
        self.assertNotIn("lease_token",sql);self.assertNotIn("j.report,",sql)
        self.assertEqual(params["version_id"],r["version_id"])

    def test_pagination_rejected(self):
        with self.assertRaises(ValueError):repo.list_jobs(self.conn,limit=101)
        self.conn.execute.assert_not_called()

    def test_summary_counts(self):
        self.result.one.return_value=dict(total=0,expired_running=0,reports_available=0,observed_at=NOW)|{s:0 for s in repo.STATUSES}
        self.assertEqual(repo.summarize_jobs(self.conn)["counts"],{s:0 for s in repo.STATUSES})

    def test_get_missing(self):
        self.result.one_or_none.return_value=None
        with self.assertRaisesRegex(repo.EvaluationReadError,"evaluation_job_not_found"):repo.get_job(self.conn,uuid4())

    def test_valid_report(self):
        r=report_row();out=repo.project_report(r)
        self.assertTrue(out.integrity_verified)
        self.assertEqual(out.target.summary.metrics.faithfulness.mean,1)
        self.assertEqual(len(out.regression.pairs),3)
        self.assertEqual(out.stored_report_sha256,r["report_sha256"])
        self.assertNotIn("inputs",out.model_dump())

    def test_unknown_payload_not_returned(self):
        r=report_row();r["report"]["target"]["results"][0]["answer"]="sensitive"
        r["report_sha256"]=sha256(r["report"])
        self.assertNotIn("sensitive",repo.project_report(r).model_dump_json())

    def test_hash_mismatch(self):
        r=report_row();r["report"]["elapsed_ms"]=5001
        with self.assertRaisesRegex(repo.EvaluationReadError,"evaluation_report_integrity_error"):repo.project_report(r)

    def test_identity_mismatch(self):
        r=report_row();r["id"]=uuid4()
        with self.assertRaisesRegex(repo.EvaluationReadError,"evaluation_report_integrity_error"):repo.project_report(r)

    def test_invalid_score(self):
        r=report_row();r["report"]["target"]["results"][0]["metrics"]["faithfulness"]=2
        r["report_sha256"]=sha256(r["report"])
        with self.assertRaisesRegex(repo.EvaluationReadError,"evaluation_report_integrity_error"):repo.project_report(r)

    def test_not_ready_and_legacy(self):
        with self.assertRaisesRegex(repo.EvaluationReadError,"evaluation_report_not_ready"):repo.project_report(job_row())
        with self.assertRaisesRegex(repo.EvaluationReadError,"evaluation_report_not_found"):
            repo.project_report(job_row(status="completed",report=None))

class Routes(TestCase):
    def setUp(self):
        self.svc=Mock();self.row=report_row()
        self.base="/api/v1/admin/evaluation/jobs";self.detail=self.base+"/"+str(self.row["id"])
        self.headers={"Authorization":"Bearer admin"}
        def auth(authorization:str|None=Header(None)):
            if authorization is None:raise HTTPException(401)
            if authorization!="Bearer admin":raise HTTPException(403)
            return True
        app=FastAPI()
        app.include_router(evaluation_router(auth,self.svc),prefix="/api/v1")
        self.client=TestClient(app);self.addCleanup(self.client.close)

    def test_admin_only_all_routes(self):
        for url in (self.base,self.base+"/summary",self.detail,self.detail+"/report"):
            self.assertEqual(self.client.get(url).status_code,401)
            self.assertEqual(self.client.get(url,headers={"Authorization":"Bearer user"}).status_code,403)
        self.assertFalse(self.svc.mock_calls)

    def test_listing(self):
        self.svc.list.return_value=dict(items=[repo._view(self.row)],total=1,limit=2,offset=0,observed_at=NOW)
        r=self.client.get(self.base+"?status=needs_review&profile=continuous-v1&limit=2",headers=self.headers)
        self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.headers["cache-control"],"no-store")
        self.assertNotIn("report",r.json()["items"][0]);self.assertEqual(r.json()["total"],1)

    def test_summary_static_path(self):
        self.svc.summary.return_value=dict(total=0,expired_running=0,reports_available=0,observed_at=NOW,counts={s:0 for s in repo.STATUSES})
        self.assertEqual(self.client.get(self.base+"/summary",headers=self.headers).status_code,200)
        self.svc.get.assert_not_called()

    def test_detail(self):
        self.svc.get.return_value=repo._view(self.row)|{"lease_token":"private"}
        r=self.client.get(self.detail,headers=self.headers)
        self.assertEqual(r.status_code,200);self.assertNotIn("lease_token",r.json())

    def test_report(self):
        self.svc.report.return_value=repo.project_report(self.row)
        r=self.client.get(self.detail+"/report",headers=self.headers)
        self.assertEqual(r.status_code,200,r.text);self.assertTrue(r.json()["integrity_verified"])
        self.assertNotIn("inputs",r.json())

    def test_error_contract(self):
        for key,status in (("evaluation_report_not_ready",409),("evaluation_report_integrity_error",503),("evaluation_job_not_found",404)):
            self.svc.report.side_effect=repo.EvaluationReadError(key)
            r=self.client.get(self.detail+"/report",headers=self.headers)
            self.assertEqual(r.status_code,status);self.assertEqual(r.json()["error_code"],key)
            self.assertEqual(r.headers["cache-control"],"no-store")

    def test_invalid_filters(self):
        for query in ("limit=101","offset=-1","status=ready","profile=BAD!","version_id=no"):
            self.assertEqual(self.client.get(self.base+"?"+query,headers=self.headers).status_code,422,query)
        self.svc.list.assert_not_called()
