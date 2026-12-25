import unittest
from copy import deepcopy
from types import SimpleNamespace
from uuid import UUID

from app.services.evaluation.regression_contract import (select_questions,make_scopes,compare_regression,
    summarize_pairs,serialized_scope,verify_trace_sources,FROZEN_SHA256)
from app.services.evaluation.target_evaluation import ScopeIntegrityError,CaseRejected,METRICS

V1,V2,V3=map(UUID,( "00000000-0000-0000-0000-000000000001","00000000-0000-0000-0000-000000000002","00000000-0000-0000-0000-000000000003"))
BASE={V1:("a"*64,32),V2:("b"*64,139)}
TARGET=SimpleNamespace(version_id=V3,source_sha256="c"*64,chunk_count=65)
SOURCES={"a":{"sha256":"a"*64},"b":{"sha256":"b"*64}}
IDS={V1:UUID(int=11),V2:UUID(int=12),V3:UUID(int=13)}
DATASET={"dataset_version":"rag-ground-truth-v2","review_status":"frozen","sources":SOURCES,
         "questions":[{"id":str(i),"split":"test","reviewed":True,"answerable":i<4,
                       "question":"Synthetic question?","reference_facts":["fact"] if i<4 else [],
                       "evidence":[{"source":"a","pages":[7]}] if i<4 else []} for i in range(6)]}
SCOPES=make_scopes(BASE,TARGET,SOURCES,IDS)

class ContractTests(unittest.TestCase):
    def test_stratified(self):
        q,n=select_questions(DATASET,3)
        self.assertEqual([x["id"] for x in q],["0","1","4"])
        self.assertEqual(n,6)
    def test_unreviewed(self):
        data=deepcopy(DATASET);data["questions"][5]["reviewed"]=False
        with self.assertRaises(ScopeIntegrityError): select_questions(data,1)
    def test_baseline_mismatch(self):
        with self.assertRaises(ScopeIntegrityError): make_scopes({V1:BASE[V1]},TARGET,SOURCES,IDS)
    def test_duplicate_document(self):
        with self.assertRaises(ScopeIntegrityError): make_scopes(BASE,TARGET,SOURCES,{**IDS,V3:IDS[V1]})
    def test_duplicate_hash(self):
        with self.assertRaises(ScopeIntegrityError): make_scopes(BASE,SimpleNamespace(version_id=V3,source_sha256="a"*64,chunk_count=1),SOURCES,IDS)
    def test_scope_does_not_mutate_baseline(self):
        self.assertEqual(len(BASE),2)
        self.assertEqual(len(SCOPES["candidate"]),3)
    def test_foreign_retrieved_chunk(self):
        with self.assertRaises(ScopeIntegrityError):
            verify_trace_sources({"corpus_scope":serialized_scope(BASE),
                                  "retrieval":{"chunks":[{"source_sha256":"c"*64}]}},BASE)

class RunTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.checks=0;self.scores=0
    async def check(self,scope): self.checks+=1
    async def run_trace(self,q,scope):
        return {"corpus_scope":serialized_scope(scope),
                "retrieval":{"chunks":[{"source_sha256":"a"*64}]},
                "response":{"status":"success" if q["answerable"] else "abstained",
                            "answer":"synthetic","diagnostics":{"total_latency_ms":100,
                            "guardrails":{"input":{"attempted":True,"status":"allowed"},
                                          "output":{"attempted":True,"status":"allowed"}}},
                            "generation":{"provider":"groq","model":"test"}}}
    def validate(self,trace,q,hashes,scope):
        assert trace["corpus_scope"]==scope
        assert hashes=={v[0] for v in scope.values()}
    def pages(self,trace,q,sources):
        return {"hit":True,"page_recall":1.0,"reciprocal_rank":1.0} if q["answerable"] else None
    async def score(self,q,trace):
        self.scores+=1
        return {"metrics":{m:1.0 if len(trace["corpus_scope"])==2 else 0.8 for m in METRICS},
                "latency_ms":100,"usage":{"total_token_count":200}}
    async def run_case(self,**kw):
        args=dict(check_scope=self.check,run_trace=self.run_trace,validate_trace=self.validate,
                  page_evidence=self.pages,score=self.score,delay=0)
        args.update(kw)
        return await compare_regression(DATASET,FROZEN_SHA256,3,SCOPES,**args)
    async def test_paired_deltas(self):
        report=await self.run_case()
        self.assertEqual(report["status"],"needs_review")
        self.assertEqual(report["summary"]["semantic_deltas"]["faithfulness"]["delta"],-.2)
        self.assertEqual(report["summary"]["semantic_deltas"]["faithfulness"]["paired_questions"],2)
        self.assertEqual(self.scores,4)
        self.assertEqual(report["summary"]["retrieval_deltas"]["hit"]["paired_questions"],2)
        self.assertFalse(report["selection"]["full_test_split"])
    async def test_negative_answerability_change(self):
        async def run(q,scope):
            t=await self.run_trace(q,scope)
            if not q["answerable"] and len(scope)==3:t["response"]["status"]="success"
            return t
        r=await self.run_case(run_trace=run)
        self.assertEqual(r["summary"]["answerability_review_required"],["4"])
        self.assertEqual(self.scores,4)
    async def test_operational_error_is_not_zero(self):
        async def run(q,scope):
            if len(scope)==3: raise CaseRejected("rag_guardrail_unavailable")
            return await self.run_trace(q,scope)
        r=await self.run_case(run_trace=run)
        self.assertEqual(r["status"],"incomplete")
        self.assertEqual(r["summary"]["operational_errors"],3)
        self.assertIsNone(r["summary"]["semantic_deltas"]["faithfulness"]["delta"])
    async def test_route_change_not_compared(self):
        async def run(q,scope):
            t=await self.run_trace(q,scope)
            if len(scope)==3: t["response"]["generation"]["model"]="other"
            return t
        r=await self.run_case(run_trace=run)
        self.assertEqual(r["summary"]["semantic_deltas"]["faithfulness"]["paired_questions"],0)
        self.assertEqual(len(r["summary"]["route_changed_questions"]),3)
    async def test_invalid_scope_stops_before_judge(self):
        async def run(q,scope):
            t=await self.run_trace(q,scope);t["corpus_scope"]={}
            return t
        with self.assertRaises(ScopeIntegrityError): await self.run_case(run_trace=run)
        self.assertEqual(self.scores,0)
    async def test_source_disappears(self):
        async def check(scope):
            self.checks+=1
            if self.checks==2: raise ScopeIntegrityError("deleted")
        with self.assertRaises(ScopeIntegrityError): await self.run_case(check_scope=check)
        self.assertEqual(self.scores,0)
    async def test_abstention_not_scored(self):
        self.assertEqual((await self.run_case())["pairs"][-1]["candidate"]["evaluation_status"],"not_applicable")
if __name__=="__main__": unittest.main()
