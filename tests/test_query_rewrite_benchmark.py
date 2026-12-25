import copy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from scripts.rewrite_benchmark_contract import (
    config_for_mode, child_rewrite_env, validate_rewrite, verify_manifest_trace,
    file_sha, rewrite_summary, page_evidence,
)
from scripts.run_rag_benchmark import validate_trace
from scripts.compare_query_rewrite_runs import compare, METRICS

HASH="a"*64
SCOPE={"version":[HASH,5]}
QUESTION={"id":"q1","split":"dev","category":"phishing","question":"fake mails help",
          "answerable":True,"reference_facts":["Avoid suspicious links"],
          "evidence":[{"source":"source1","pages":[1]}],"reviewed":True}

def config(mode):
    return dict(mode=mode,model="openai/gpt-oss-20b",timeout_seconds=5.0,
                max_output_tokens=512,prompt_version="rewrite-v1")

def trace(status="rewritten",original=QUESTION["question"]):
    attempted=status in {"kept","rewritten","fallback"}
    reason={"rewritten":"validated_format","kept":"model_kept","skipped":"well_formed_question",
            "disabled":"mode_off","fallback":"timeout"}[status]
    rid=str(uuid4())
    raw=dict(status=status,reason=reason,attempted=attempted,latency_ms=100.0 if attempted else 0.1,
             model=config("off")["model"] if attempted else None,
             prompt_version=None if status=="disabled" else "rewrite-v1",
             usage=dict(input_tokens=12 if attempted else None,output_tokens=5 if attempted else None,total_tokens=17 if attempted else None))
    return dict(schema_version="rag-trace-v1",corpus_scope=copy.deepcopy(SCOPE),
                request={"query":original},
                retrieval={"query":"Help with fake emails" if status=="rewritten" else original,"request_id":rid},
                context={"query":original,"request_id":rid,"sources":{}},
                response=dict(query=original,request_id=rid,status="success",
                              generation={"request_id":rid,"cited_ids":[]},
                              diagnostics={"query_rewriting":raw}))

def dump(p,x):
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(json.dumps(x),encoding="utf-8")
    return p

class ContractTests(TestCase):
    def test_explicit_mode_overrides_env(self):
        with patch.dict(os.environ,{"QUERY_REWRITE_MODE":"always"}):
            c=config_for_mode("off")
        self.assertEqual(child_rewrite_env(c)["QUERY_REWRITE_MODE"],"off")
        self.assertEqual(c["prompt_version"],"rewrite-v1")

    def test_rewritten_trace_valid(self):
        t=trace()
        self.assertEqual(validate_trace(t,QUESTION,{HASH},None,config("conditional")),SCOPE)
        self.assertEqual(validate_rewrite(t,QUESTION["question"],config("always"))["usage"]["total_tokens"],17)

    def test_legacy_baseline_only(self):
        with self.assertRaises(ValueError):
            validate_rewrite(trace(),QUESTION["question"])
        t=trace("disabled")
        t["response"]["diagnostics"]={}
        self.assertIsNone(validate_rewrite(t,QUESTION["question"]))
        with self.assertRaises(ValueError):
            validate_rewrite(t,QUESTION["question"],config("off"))

    def test_off_cannot_attempt(self):
        with self.assertRaises(ValueError):
            validate_rewrite(trace("kept"),QUESTION["question"],config("off"))

    def test_conditional_clear_question_skips(self):
        q="What is phishing?"
        self.assertEqual(validate_rewrite(trace("skipped",q),q,config("conditional"))["status"],"skipped")
        with self.assertRaises(ValueError):
            validate_rewrite(trace("kept",q),q,config("conditional"))

    def test_always_cannot_skip(self):
        q="What is phishing?"
        with self.assertRaises(ValueError):
            validate_rewrite(trace("skipped",q),q,config("always"))

    def test_fallback_must_keep_original(self):
        t=trace("fallback")
        t["retrieval"]["query"]="other"
        with self.assertRaises(ValueError):
            validate_rewrite(t,QUESTION["question"],config("always"))

    def test_unattempted_chain_fallback(self):
        t=trace("fallback")
        d=t["response"]["diagnostics"]["query_rewriting"]
        d.update(reason="chain_unavailable",attempted=False,model=None,
                 usage=dict(input_tokens=None,output_tokens=None,total_tokens=None))
        self.assertFalse(validate_rewrite(t,QUESTION["question"],config("always"))["attempted"])

    def test_protected_terms(self):
        q="OTP fraud help"
        with self.assertRaises(ValueError):
            validate_rewrite(trace("rewritten",q),q,config("always"))

    def test_original_and_scope_mismatch(self):
        t=trace()
        t["context"]["query"]="other"
        with self.assertRaises(ValueError):
            validate_trace(t,QUESTION,{HASH},None,config("conditional"))
        t=trace()
        with self.assertRaises(ValueError):
            validate_trace(t,QUESTION,{"b"*64},None,config("conditional"))

    def test_digest_and_projection(self):
        t=trace()
        c=config("conditional")
        with TemporaryDirectory() as td:
            p=dump(Path(td)/"trace.json",t)
            row={"trace_sha256":file_sha(p),"query_rewriting":validate_rewrite(t,QUESTION["question"],c)}
            verify_manifest_trace(t,row,QUESTION["question"],c,p)
            row["query_rewriting"]["retrieval_query"]="different"
            with self.assertRaises(ValueError):
                verify_manifest_trace(t,row,QUESTION["question"],c,p)

    def test_page_evidence_matches_source_and_page(self):
        t=trace()
        t["retrieval"]["chunks"]=[
            {"source_sha256":"b"*64,"metadata":{"page_numbers":[1]}},
            {"source_sha256":HASH,"metadata":{"page_numbers":[1,2]}}]
        r=page_evidence(t,QUESTION,{"source1":{"sha256":HASH}})
        self.assertEqual((r["hit"],r["page_recall"],r["reciprocal_rank"]),(True,1.0,0.5))
        t["retrieval"]["chunks"][0]["metadata"]={}
        self.assertIsNone(page_evidence(t,QUESTION,{"source1":{"sha256":HASH}}))

    def test_usage_unknown_not_zero(self):
        t=trace()
        t["response"]["diagnostics"]["query_rewriting"]["usage"]["total_tokens"]=None
        r=validate_rewrite(t,QUESTION["question"],config("conditional"))
        s=rewrite_summary([{"query_rewriting":r},{}])
        self.assertEqual(s["missing_usage"]["total_tokens"],1)
        self.assertEqual(s["unobserved_questions"],1)
        self.assertEqual(s["known_tokens"]["input_tokens"],12)

class ComparisonTests(TestCase):
    def build(self,root):
        dataset=dump(root/"data.json",{"dataset_version":"rag-ground-truth-v2",
            "review_status":"frozen","sources":{"source1":{"sha256":HASH}},"questions":[QUESTION]})
        dirs={}
        for mode,status in (("off","disabled"),("conditional","rewritten"),("always","kept")):
            rd=root/mode
            t=trace(status); c=config(mode)
            tp=dump(rd/"traces/q1.json",t)
            row={"question_id":"q1","question":QUESTION["question"],"split":"dev","actual_status":"success",
                 "request_id":t["response"]["request_id"],"trace_file":str(tp),"trace_sha256":file_sha(tp),
                 "query_rewriting":validate_rewrite(t,QUESTION["question"],c),
                 "status_matches_expectation":True,"total_latency_ms":1000.0,"model":"generator"}
            cfg={"query_rewriting":c,"cache_embeddings":False,"cache_retrieval":False,"cache_answers":False,
                 "reranking_enabled":True}
            m={"run_id":mode,"dataset_path":str(dataset),"dataset_sha256":file_sha(dataset),
               "dataset_version":"rag-ground-truth-v2","dataset_review_status":"frozen","split":"dev",
               "draft_run":False,"planned_questions":1,"corpus_scope":SCOPE,"status":"complete",
               "configuration":cfg,"results":[row]}
            mp=dump(rd/"manifest.json",m)
            out=rd/"semantic_evaluation/judge-v1"
            conf={"benchmark_manifest_sha256":file_sha(mp),"dataset_sha256":file_sha(dataset),
                  "judge_model":"judge","judge_prompt_version":"v1","temperature":0}
            dump(out/"configuration.json",conf)
            dump(out/"evaluation_report.json",{"status":"complete","configuration":conf,"benchmark_run_id":mode,
                 "pipeline_configuration":cfg,"summary":{"semantically_evaluated":1}})
            dump(out/"assessments/q1.json",{"question_id":"q1","question":QUESTION["question"],"actual_status":"success",
                 "expected_answerable":True,"trace_sha256":row["trace_sha256"],"evaluation_status":"evaluated",
                 "metrics":{k:0.5 if mode=="off" else 1.0 for k in METRICS}})
            dirs[mode]=rd
        return dirs

    def test_comparison_paired(self):
        with TemporaryDirectory() as td:
            result=compare(self.build(Path(td)),"judge","v1")
            self.assertEqual(result["paired_successful_answers"]["faithfulness"]["delta_vs_off"]["conditional"],0.5)
            self.assertEqual(result["modes"]["always"]["operational"]["rewrite"]["attempted_questions"],1)

    def test_modified_manifest_rejected(self):
        with TemporaryDirectory() as td:
            dirs=self.build(Path(td))
            p=dirs["always"]/"manifest.json"
            m=json.loads(p.read_text()); m["configuration"]["reranking_enabled"]=False
            dump(p,m)
            with self.assertRaises(ValueError):
                compare(dirs,"judge","v1")

    def test_partial_split_rejected(self):
        with TemporaryDirectory() as td:
            dirs=self.build(Path(td))
            p=dirs["off"]/"manifest.json"
            m=json.loads(p.read_text()); m["planned_questions"]=0
            dump(p,m)
            with self.assertRaises(ValueError):
                compare(dirs,"judge","v1")
