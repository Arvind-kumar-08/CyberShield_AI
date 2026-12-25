"""Pure worker orchestration and bounded report construction."""
from dataclasses import dataclass
from statistics import mean
from math import ceil
from time import perf_counter
from app.services.evaluation.job_contract import integer, summary_metrics
from app.services.evaluation.dataset_candidates import canonical_bytes, sha256
from app.services.evaluation.target_evaluation import METRICS, ScopeIntegrityError

class EvaluationIncomplete(RuntimeError): pass
class WorkerStopped(RuntimeError): pass

@dataclass(frozen=True)
class WorkerOptions:
    target_count: int = 3
    regression_count: int = 3
    delay: int = 30
    generator_model: str = "gemini-3.5-flash-lite"
    judge_model: str = "gemini-3.5-flash-lite"
    lease_seconds: int = 120
    poll_seconds: int = 5

    def __post_init__(self):
        integer(self.target_count,1,5)
        integer(self.regression_count,3,6)
        integer(self.delay,0,300)
        integer(self.lease_seconds,30,3600)
        integer(self.poll_seconds,1,300)
        for m in (self.generator_model,self.judge_model):
            if not isinstance(m,str) or not m.strip() or len(m)>100:
                raise ValueError("invalid_model")

    def evaluation_config(self):
        return {"target_count":self.target_count,"regression_count":self.regression_count,
                "delay_seconds":self.delay,"generator_model":self.generator_model,"judge_model":self.judge_model}

def backoff(attempt):
    return min(900,60*2**max(0,min(attempt,5)-1))

def combine_report(lease, pin, target, regression, generation, *, elapsed_ms):
    if target["status"]!="needs_review" or regression["status"]!="needs_review":
        raise EvaluationIncomplete("evaluation_operational_errors")
    t=target["summary"]; r=regression["summary"]
    if t["operational_errors"] or r["operational_errors"]:
        raise EvaluationIncomplete("evaluation_operational_errors")
    if (target["dataset_sha256"]!=generation["dataset_sha256"] or
        target["scope"]!=pin["target"] or target["scope_sha256"]!=sha256(pin["target"]) or
        regression["dataset_sha256"]!=pin["frozen_dataset_sha256"] or
        {k:v["versions"] for k,v in regression["scopes"].items()}!=pin["scopes"] or
        any(v["sha256"]!=sha256(v["versions"]) for v in regression["scopes"].values())):
        raise ScopeIntegrityError("worker_report_identity_mismatch")
    if (t["planned"]!=pin["settings"]["target_count"] or
        t["attempted"]!=t["planned"] or len(target["results"])!=t["planned"] or
        r["paired_questions"]!=pin["settings"]["regression_count"] or
        regression["selection"]["selected"]!=r["paired_questions"] or
        len(regression["pairs"])!=r["paired_questions"]):
        raise ScopeIntegrityError("worker_report_count_mismatch")
    if [p["question_id"] for p in regression["pairs"]]!=pin["regression_question_ids"]:
        raise ScopeIntegrityError("worker_regression_selection_mismatch")
    for arm in (target,regression):
        config=arm["configuration"]
        if (config["rewrite"]!=pin["policy"]["rewrite"] or
            config["judge_prompt_version"]!=pin["policy"]["judge_prompt_version"] or
            config["judge_model"]!=pin["settings"]["judge_model"] or
            config["delay_seconds"]!=pin["settings"]["delay_seconds"] or
            config["caches_enabled"] is not False or config["guardrails_required"] is not True or
            config["reranking_enabled"] is not True):
            raise ScopeIntegrityError("worker_runtime_config_mismatch")
    # Existing diagnostic contracts return metrics and identifiers only, not raw traces.
    # Enforce an additional payload-key denylist as a defense against accidental future leakage.
    forbidden={"question","query","answer","reference_facts","quote","evidence_quote","content",
               "passages","raw_output","trace","api_key","password","authorization","system_prompt","user_prompt"}
    def check(obj):
        if isinstance(obj,dict):
            if forbidden.intersection(obj): raise ScopeIntegrityError("raw_payload_in_report")
            for v in obj.values(): check(v)
        elif isinstance(obj,list):
            for v in obj: check(v)
    rows=target["results"]+[p[a] for p in regression["pairs"] for a in ("baseline","candidate")]
    durations=[x["pipeline_ms"] for x in rows if x.get("pipeline_ms") is not None]
    judge=[x["judge_latency_ms"] for x in rows if x.get("judge_latency_ms") is not None]
    # These token counters cover candidate generation and semantic judge only;
    # RAG generation, reranking, rewriting and guardrail usage are not inferred.
    usage=[generation["usage"]]+[{"input_tokens":x["judge_usage"].get("prompt_token_count"),
            "output_tokens":x["judge_usage"].get("candidates_token_count"),
            "total_tokens":x["judge_usage"].get("total_token_count")} for x in rows if "judge_usage" in x]
    # An operationally complete run can still have no judge calls (e.g. refusals).
    known={k:sum(x[k] for x in usage if type(x.get(k)) is int and x[k]>=0)
           for k in ("input_tokens","output_tokens","total_tokens")}
    missing={k:sum(type(x.get(k)) is not int or x[k]<0 for x in usage) for k in known}
    report={"report_version":"continuous-worker-v1","status":"needs_review",
            "job_id":str(lease.job_id),"version_id":str(lease.version_id),"attempt":lease.attempt_count,
            "scope_sha256":sha256(pin),"frozen_dataset_sha256":pin["frozen_dataset_sha256"],
            "inputs":pin,"dataset_generation":generation,"target":target,"regression":regression,
            "elapsed_ms":elapsed_ms,"evaluation_model_usage":{"scope":"candidate_generator_and_semantic_judges_only",
                "reported_calls":len(usage),"known":known,"missing":missing}}
    check(report)
    if len(canonical_bytes(report))>65536:
        raise ScopeIntegrityError("worker_report_too_large")
    # Flat DB summary deliberately represents target-only quality. Regression deltas live in report.
    summary={"planned":t["planned"],"attempted":t["attempted"],"evaluated":t["semantically_evaluated"],
             "operational_errors":0,"answerable_success_rate":t["answerable_success_rate_all_attempted"],
             **{m:t["metrics"][m]["mean"] for m in METRICS},
             **{m:t["retrieval"][m] for m in ("hit_rate","page_recall","mrr")},
             "known_input_tokens":known["input_tokens"],"known_output_tokens":known["output_tokens"],
             "mean_pipeline_ms":round(mean(durations),3) if durations else None,
             "p95_pipeline_ms":sorted(durations)[ceil(.95*len(durations))-1] if durations else None,
             "mean_judge_ms":round(mean(judge),3) if judge else None}
    return report,summary_metrics(summary)

def execute_evaluation(lease, options, *, prepare, pin_inputs, generate, run_target, run_regression, check):
    start=perf_counter()
    check()
    source,pin=prepare(lease,options)
    pin_inputs(pin)
    check()
    dataset,generation=generate(source,options)
    check()
    target=run_target(source,dataset,options,check)
    check()
    if target["status"]=="incomplete": raise EvaluationIncomplete("target_incomplete")
    regression=run_regression(source,pin,options,check)
    check()
    if regression["status"]=="incomplete": raise EvaluationIncomplete("regression_incomplete")
    return combine_report(lease,pin,target,regression,generation,elapsed_ms=round((perf_counter()-start)*1000,3))
