import json
import unittest
from copy import deepcopy
from uuid import UUID
from app.services.evaluation.dataset_candidates import CandidateSource, Passage, build_dataset
from app.services.evaluation.target_evaluation import (
    METRICS, CaseRejected, ScopeIntegrityError, evaluate_target, pinned_scope, verify_trace_scope,
)

QUOTE="Always verify unexpected payment requests using a trusted contact channel."
KEY=UUID(int=1)
SOURCE=CandidateSource(UUID(int=50),"a"*64,1,"gemini-embedding-2","qa-v1",
                       (Passage(KEY,0,7,7,QUOTE),))
QUERY="How should unexpected payment requests be verified?"
DATASET=build_dataset(SOURCE,json.dumps({"questions":[dict(question=QUERY,chunk_id=str(KEY),
                        evidence_quote=QUOTE)]}),count=1,model="test")
def trace(status="success", hash_value=SOURCE.source_sha256):
    return {"corpus_scope":pinned_scope(SOURCE),"retrieval":{"chunks":[{"source_sha256":hash_value}]},
            "response":{"status":status,"answer":"Verify using a trusted channel.",
                        "diagnostics":{"total_latency_ms":100,
                                         "guardrails":{"input":{"status":"allowed","attempted":True},
                                                       "output":{"status":"allowed","attempted":True}}},
                        "generation":{"provider":"groq","model":"test"}}}

class TargetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.n_checks=0
        self.n_score=0

    async def check(self):
        self.n_checks+=1

    def validate(self, tr, q, hashes, scope):
        assert hashes=={SOURCE.source_sha256}
        assert scope==pinned_scope(SOURCE)
        assert q["question"]==QUERY

    def pages(self,tr,q,sources):
        assert q["evidence"]==[{"source":"target","pages":[7]}]
        assert sources=={"target":{"sha256":SOURCE.source_sha256}}
        return {"hit":True,"page_recall":1.0,"reciprocal_rank":1.0,"returned_chunks":1}

    async def score(self,q,tr):
        self.n_score+=1
        return {"metrics":{m:1.0 for m in METRICS},"latency_ms":200,
                "usage":{"total_token_count":100}}

    async def run_case(self,fn,**kwargs):
        args=dict(check_source=self.check,run_trace=fn,validate_trace=self.validate,
                  page_evidence=self.pages,score=self.score,delay=0)
        args.update(kwargs)
        return await evaluate_target(SOURCE,DATASET,**args)

    async def success(self,q): return trace()

    async def test_success(self):
        result=await self.run_case(self.success)
        self.assertEqual(result["status"],"needs_review")
        self.assertEqual(result["summary"]["semantically_evaluated"],1)
        self.assertEqual(result["summary"]["metrics"]["faithfulness"]["mean"],1)
        self.assertEqual(result["summary"]["retrieval"]["hit_rate"],1)
        self.assertFalse(result["semantic_labels_verified"])
        self.assertEqual(self.n_checks,3)
        self.assertEqual(self.n_score,1)
        self.assertNotIn(QUOTE,json.dumps(result))
        self.assertNotIn(QUERY,json.dumps(result))

    async def test_wrong_corpus(self):
        async def wrong(q):
            tr=trace(); tr["corpus_scope"]={}; return tr
        with self.assertRaises(ScopeIntegrityError): await self.run_case(wrong)
        self.assertEqual(self.n_score,0)

    async def test_wrong_retrieved_source(self):
        async def wrong(q): return trace(hash_value="b"*64)
        with self.assertRaises(ScopeIntegrityError): await self.run_case(wrong)
        self.assertEqual(self.n_score,0)

    async def test_conflicting_source_metadata(self):
        tr=trace(); tr["retrieval"]["chunks"][0]["metadata"]={"source_sha256":"b"*64}
        with self.assertRaises(ScopeIntegrityError): verify_trace_scope(tr,SOURCE)

    async def test_missing_guardrails(self):
        async def missing(q):
            tr=trace(); del tr["response"]["diagnostics"]["guardrails"]; return tr
        with self.assertRaises(ScopeIntegrityError): await self.run_case(missing)
        self.assertEqual(self.n_score,0)

    async def test_abstained(self):
        async def abstain(q): return trace("abstained")
        result=await self.run_case(abstain)
        self.assertEqual(result["summary"]["answerable_success_rate_all_attempted"],0)
        self.assertEqual(result["summary"]["operational_errors"],0)
        self.assertIsNone(result["summary"]["metrics"]["faithfulness"]["mean"])
        self.assertEqual(self.n_score,0)

    async def test_guardrail_block(self):
        async def blocked(q): raise CaseRejected("rag_input_blocked")
        r=await self.run_case(blocked)
        self.assertEqual(r["summary"]["outcomes"],{"rejected":1})
        self.assertEqual(r["summary"]["operational_errors"],0)
        self.assertEqual(self.n_score,0)

    async def test_guardrail_unavailable(self):
        async def blocked(q): raise CaseRejected("rag_guardrail_unavailable")
        r=await self.run_case(blocked)
        self.assertEqual(r["status"],"incomplete")
        self.assertEqual(r["summary"]["operational_errors"],1)
        self.assertEqual(self.n_score,0)

    async def test_generation_failure(self):
        async def fail(q): return trace("failed")
        r=await self.run_case(fail)
        self.assertEqual(r["summary"]["operational_errors"],1)
        self.assertEqual(self.n_score,0)

    async def test_provider_error(self):
        async def fail(q): raise RuntimeError("private question")
        r=await self.run_case(fail)
        self.assertEqual(r["status"],"incomplete")
        self.assertNotIn("private question",json.dumps(r))

    async def test_judge_failure(self):
        async def fail(q,t): raise RuntimeError("private answer")
        r=await self.run_case(self.success,score=fail)
        self.assertEqual(r["status"],"incomplete")
        self.assertEqual(r["summary"]["outcomes"],{"success":1})
        self.assertIsNone(r["summary"]["metrics"]["faithfulness"]["mean"])

    async def test_recheck_before_judge(self):
        async def check():
            self.n_checks+=1
            if self.n_checks==2: raise ScopeIntegrityError("deleted")
        with self.assertRaises(ScopeIntegrityError): await self.run_case(self.success,check_source=check)
        self.assertEqual(self.n_score,0)

    async def test_tampered_dataset(self):
        d=deepcopy(DATASET); d["questions"][0]["reference_facts"]=["invented"]
        with self.assertRaises(ScopeIntegrityError):
            await evaluate_target(SOURCE,d,check_source=self.check,run_trace=self.success,
                    validate_trace=self.validate,page_evidence=self.pages,score=self.score,delay=0)
        self.assertEqual(self.n_checks,0)

    async def test_unknown_page_metrics(self):
        r=await self.run_case(self.success,page_evidence=lambda *a: None)
        self.assertEqual(r["summary"]["retrieval"]["measured_questions"],0)
        self.assertIsNone(r["summary"]["retrieval"]["hit_rate"])

if __name__=="__main__": unittest.main()
