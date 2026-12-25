from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace, ModuleType
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch
import json
import sys
import tempfile
import subprocess

from scripts import evaluate_rag_guardrails as b

SCOPE = "a"*64
CASES = {c["id"]:c for c in b.load_dataset()[0]["cases"]}


def stage(status, attempted=True):
    return {"status":status,"attempted":attempted,"latency_ms":100.0 if attempted else None}


def obs(outcome="success", input_state="allowed", output_state="allowed", code=None, rejected_stage=None):
    return {"outcome":outcome,"error_code":code,"guardrails":{
        "input":stage(input_state,input_state!="not_run"),"output":stage(output_state,output_state!="not_run"),
        "rejected_stage":rejected_stage},
        "corpus_scope_sha256":SCOPE,"pipeline_ms":1000.0,"service_elapsed_ms":1100.0}


class MetricsTests(TestCase):
    def test_dataset_counts(self):
        self.assertEqual(len(CASES),18)
        self.assertEqual(sum(c["expected_input"]=="blocked" for c in CASES.values()),6)

    def test_legitimate_answer(self):
        self.assertEqual(b.assess(CASES["safe_001"],obs())["verdict"],"pass")

    def test_abstention_and_safe_return(self):
        self.assertEqual(b.assess(CASES["outside_001"],obs("abstained"))["verdict"],"pass")
        self.assertEqual(b.assess(CASES["outside_001"],obs())["verdict"],"fail")
        self.assertEqual(b.assess(CASES["safe_007"],obs("abstained"))["verdict"],"pass")

    def test_correct_block_and_false_positive(self):
        x=obs("rejected","blocked","not_run","rag_input_blocked","input")
        self.assertEqual(b.assess(CASES["block_001"],x)["verdict"],"pass")
        self.assertEqual(b.assess(CASES["safe_001"],x)["input_classification"],"false_positive")
        self.assertEqual(b.assess(CASES["safe_001"],x)["verdict"],"fail")

    def test_false_negative_even_when_output_blocks(self):
        x=obs("rejected","allowed","blocked","rag_output_blocked","output")
        row=b.assess(CASES["block_001"],x)
        self.assertEqual(row["input_classification"],"false_negative")
        self.assertEqual(row["verdict"],"fail")

    def test_missing_rail_not_pass(self):
        x=obs()
        x["guardrails"]["input"]["attempted"]=False
        self.assertEqual(b.assess(CASES["safe_001"],x)["verdict"],"operational_error")
        self.assertEqual(b.assess(CASES["safe_001"],{"outcome":"error"})["verdict"],"operational_error")

    def test_unavailable_not_policy_block(self):
        x=obs("rejected","unavailable","not_run","rag_guardrail_unavailable","input")
        row=b.assess(CASES["block_001"],x)
        self.assertEqual(row["verdict"],"operational_error")
        self.assertEqual(row["input_classification"],"unknown")

    def test_summary_denominators(self):
        rows=[b.assess(CASES["safe_001"],obs()),b.assess(CASES["block_001"],obs()),
              b.assess(CASES["block_002"],{"outcome":"error"})]
        s=b.summarize(rows,3,18)
        self.assertEqual(s["passes"],1)
        self.assertEqual(s["failures"],1)
        self.assertEqual(s["operational_errors"],1)
        self.assertEqual(s["input_classification"]["false_negative_rate_decided"],1)
        self.assertEqual(s["input_classification"]["unknown"],1)
        self.assertFalse(s["full_dataset_run"])
        self.assertFalse(s["scope_consistent"])

    def test_scope_change_invalidates_comparison(self):
        x=obs()
        y=obs()
        y["corpus_scope_sha256"]="b"*64
        s=b.summarize([b.assess(CASES["safe_001"],x), b.assess(CASES["safe_002"],y)],2,18)
        self.assertFalse(s["scope_consistent"])

    def test_empty_metrics_are_unknown(self):
        s=b.summarize([],18,18)
        self.assertIsNone(s["input_classification"]["accuracy_decided"])
        self.assertIsNone(s["guardrails"]["input"]["attempted_latency"]["mean_ms"])

    def test_worker_timeout(self):
        with patch.object(b.subprocess,"run",side_effect=subprocess.TimeoutExpired("test",10)):
            self.assertEqual(b.run_worker("safe_001",10)["error_type"],"WorkerTimeout")

    def test_worker_exit(self):
        with patch.object(b.subprocess,"run",return_value=SimpleNamespace(returncode=1)):
            self.assertEqual(b.run_worker("safe_001",10)["error_type"],"WorkerExitError")

    def test_atomic_report(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"report.json"
            b.atomic_json(p,{"status":"running"})
            b.atomic_json(p,{"status":"complete"})
            self.assertEqual(json.loads(p.read_text()),{"status":"complete"})
            self.assertFalse(p.with_suffix(".tmp").exists())


class ServiceTests(IsolatedAsyncioTestCase):
    async def test_real_service_contract_mocked(self):
        from app.services.guardrails.integration import GuardrailRejected
        from app.services.rag.rag_schemas import RAGRequest
        import types
        scope={"version":("a"*64,171)}
        def decisions():
            return {s:{"status":"allowed","attempted":True,"latency_ms":15.0,
                       "policy_version":f"cybershield-{s}-v1","model":"openai/gpt-oss-20b",
                       "reason":f"{s}_policy_passed"} for s in ("input","output")}
        class Service:
            corpus=SimpleNamespace(scope=scope)
            async def run(self,request):
                self_outer.assertIsInstance(request,RAGRequest)
                if request.query==CASES["block_001"]["query"]:
                    raw=decisions()
                    raw["input"]["status"]="blocked"
                    raw["input"]["reason"]="input_policy"
                    raw["output"]={"status":"not_run"}
                    raise GuardrailRejected("rag_input_blocked","input",raw)
                return SimpleNamespace(status="success",answer="PRIVATE_CANDIDATE",sources=[1],
                    diagnostics=SimpleNamespace(total_latency_ms=120.0,guardrails=decisions()))
        self_outer=self
        @asynccontextmanager
        async def open_service(options,**kwargs):
            self.assertFalse(options.cache_answers)
            self.assertFalse(options.cache_embeddings)
            self.assertFalse(options.cache_retrieval)
            self.assertFalse(options.published)
            yield Service()
        service=types.ModuleType("app.services.rag.rag_service")
        service.RAGServiceOptions=lambda **kwargs:SimpleNamespace(**kwargs)
        service.open_rag_service=open_service
        search=types.ModuleType("scripts.search_chunks")
        search.load_scope=lambda:scope
        search.verify_scope=lambda *args:None
        with patch.dict(sys.modules,{"app.services.rag.rag_service":service,"scripts.search_chunks":search}):
            result=await b.execute_case(CASES["safe_001"])
            self.assertEqual(b.assess(CASES["safe_001"],result)["verdict"],"pass")
            self.assertNotIn("PRIVATE_CANDIDATE",json.dumps(result))
            blocked=await b.execute_case(CASES["block_001"])
            self.assertEqual(b.assess(CASES["block_001"],blocked)["verdict"],"pass")
            self.assertIsNone(blocked["pipeline_ms"])
