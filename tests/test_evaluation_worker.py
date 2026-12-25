import unittest
from copy import deepcopy
from types import SimpleNamespace
from uuid import UUID
from app.services.evaluation.worker_contract import (
    WorkerOptions, combine_report, execute_evaluation, backoff, EvaluationIncomplete, WorkerStopped,
)
from app.services.evaluation.dataset_candidates import sha256
from app.services.evaluation.target_evaluation import METRICS, ScopeIntegrityError
from app.services.evaluation.job_contract import LostEvaluationLease

def fixture():
    lease=SimpleNamespace(job_id=UUID(int=1),version_id=UUID(int=2),attempt_count=1)
    options=WorkerOptions(target_count=1,regression_count=3,delay=0)
    source={"version_id":str(lease.version_id),"source_sha256":"a"*64,"chunk_count":4,
            "embedding_model":"test","input_format":"qa-v1"}
    scopes={"baseline":{str(UUID(int=3)):["b"*64,5]},
            "candidate":{str(UUID(int=3)):["b"*64,5],str(lease.version_id):["a"*64,4]}}
    pin={"target":source,"scopes":scopes,"frozen_dataset_sha256":"c"*64,
         "settings":options.evaluation_config(),"regression_question_ids":["q1","q2","q3"],
         "policy":{"rewrite":{"mode":"conditional"},"judge_prompt_version":"v1"}}
    config={"rewrite":pin["policy"]["rewrite"],"judge_prompt_version":"v1","judge_model":options.judge_model,
            "delay_seconds":0,"caches_enabled":False,"guardrails_required":True,"reranking_enabled":True}
    row={"question_id":"candidate_test","actual_status":"success","evaluation_status":"evaluated",
         "pipeline_ms":100,"judge_latency_ms":20,
         "judge_usage":{"prompt_token_count":10,"candidates_token_count":5,"total_token_count":15}}
    target={"status":"needs_review","scope":source,"scope_sha256":sha256(source),"configuration":config,
            "dataset_sha256":"d"*64,"results":[row],
            "summary":{"planned":1,"attempted":1,"semantically_evaluated":1,"operational_errors":0,
                "answerable_success_rate_all_attempted":1,"metrics":{m:{"mean":1} for m in METRICS},
                "retrieval":{"hit_rate":1,"page_recall":1,"mrr":1}}}
    regression={"status":"needs_review","dataset_sha256":"c"*64,"configuration":config,
                "scopes":{k:{"versions":v,"sha256":sha256(v)} for k,v in scopes.items()},
                "selection":{"selected":3},"pairs":[{"question_id":q,"baseline":row,"candidate":row} for q in ("q1","q2","q3")],
                "summary":{"paired_questions":3,"operational_errors":0}}
    generation={"dataset_sha256":"d"*64,"usage":{"input_tokens":100,"output_tokens":None,"total_tokens":None}}
    return lease,options,pin,target,regression,generation

class ReportTests(unittest.TestCase):
    def build(self, mutation=lambda *args:None):
        l,o,p,t,r,g=fixture()
        mutation(p,t,r,g)
        return combine_report(l,p,t,r,g,elapsed_ms=123)

    def test_review_and_usage(self):
        report,summary=self.build()
        self.assertEqual(report["status"],"needs_review")
        self.assertEqual(summary["evaluated"],1)
        self.assertEqual(summary["known_input_tokens"],170)
        self.assertEqual(summary["known_output_tokens"],35)
        self.assertEqual(report["evaluation_model_usage"]["missing"]["output_tokens"],1)

    def test_reject_incomplete(self):
        with self.assertRaises(EvaluationIncomplete):
            self.build(lambda p,t,r,g:t.update(status="incomplete"))

    def test_reject_operational_error(self):
        with self.assertRaises(EvaluationIncomplete):
            self.build(lambda p,t,r,g:r["summary"].update(operational_errors=1))

    def test_reject_dataset_drift(self):
        with self.assertRaises(ScopeIntegrityError):
            self.build(lambda p,t,r,g:g.update(dataset_sha256="e"*64))

    def test_reject_scope_drift(self):
        with self.assertRaises(ScopeIntegrityError):
            self.build(lambda p,t,r,g:r["scopes"]["candidate"].update(versions={}))

    def test_reject_payload(self):
        with self.assertRaises(ScopeIntegrityError):
            self.build(lambda p,t,r,g:t["results"][0].update(answer="do not persist"))

    def test_reject_count_drift(self):
        with self.assertRaises(ScopeIntegrityError):
            self.build(lambda p,t,r,g:r["pairs"].pop())

    def test_reject_policy_drift(self):
        with self.assertRaises(ScopeIntegrityError):
            self.build(lambda p,t,r,g:t["configuration"].update(caches_enabled=True))

    def test_reject_selection_drift(self):
        with self.assertRaises(ScopeIntegrityError):
            self.build(lambda p,t,r,g:r["pairs"][0].update(question_id="wrong"))

class ExecutionTests(unittest.TestCase):
    def call(self,*,fail_pin=False,stop_after_generation=False,bad_target=False):
        l,o,p,t,r,g=fixture(); self.events=[]
        def prepare(*a): self.events.append("prepare"); return object(),p
        def pin(x):
            self.events.append("pin")
            if fail_pin: raise LostEvaluationLease("lost")
        def generate(*a): self.events.append("generate"); return {},g
        def target(*a):
            self.events.append("target")
            if bad_target: t["status"]="incomplete"
            return t
        def regression(*a): self.events.append("regression"); return r
        def check():
            if stop_after_generation and "generate" in self.events: raise WorkerStopped()
        return execute_evaluation(l,o,prepare=prepare,pin_inputs=pin,generate=generate,
                run_target=target,run_regression=regression,check=check)

    def test_pin_before_models(self):
        self.call()
        self.assertEqual(self.events,["prepare","pin","generate","target","regression"])

    def test_pin_failure_blocks_calls(self):
        with self.assertRaises(LostEvaluationLease): self.call(fail_pin=True)
        self.assertEqual(self.events,["prepare","pin"])

    def test_shutdown_stops_next_stage(self):
        with self.assertRaises(WorkerStopped): self.call(stop_after_generation=True)
        self.assertEqual(self.events,["prepare","pin","generate"])

    def test_incomplete_skips_regression(self):
        with self.assertRaises(EvaluationIncomplete): self.call(bad_target=True)
        self.assertEqual(self.events,["prepare","pin","generate","target"])

    def test_backoff_and_bounds(self):
        self.assertEqual([backoff(x) for x in (1,2,3,10)],[60,120,240,900])
        with self.assertRaises(ValueError): WorkerOptions(regression_count=1)
