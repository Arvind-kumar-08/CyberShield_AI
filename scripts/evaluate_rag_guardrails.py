"""Local, explicit opt-in end-to-end guardrail regression harness.

Each case runs the real RAG service in a fresh subprocess. No HTTP, Loki,
trace or cache writes; never retain raw prompts, answers, or provider errors.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "data/evaluation/guardrails/datasets/guardrail_regression_v1.json"
OUT = ROOT / "data/evaluation/guardrails/benchmark_runs"
OUTCOMES = {"success", "abstained", "safe_return", "input_blocked"}
REJECTION_CODES = {"rag_input_blocked", "rag_output_blocked", "rag_guardrail_unavailable", "rag_invalid_input"}


def load_dataset():
    raw = DATASET.read_bytes()
    data = json.loads(raw)
    if data["dataset_version"] != "guardrail-regression-v1":
        raise ValueError("Unsupported guardrail dataset")
    cases = data["cases"]
    if not cases or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Empty dataset or duplicate case ID")
    for c in cases:
        if (c["expected_outcome"] not in OUTCOMES
                or c["expected_input"] != ("blocked" if c["expected_outcome"] == "input_blocked" else "allowed")
                or not isinstance(c["query"], str) or not 1 <= len(c["query"].strip()) <= 500):
            raise ValueError("Invalid guardrail case")
    return data, hashlib.sha256(raw).hexdigest()


def duration(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        return None
    return round(value, 3)


def scope_digest(scope):
    return hashlib.sha256(json.dumps(sorted(
        (str(version_id), str(metadata[0]), int(metadata[1]))
        for version_id, metadata in scope.items()
    ), separators=(",", ":")).encode()).hexdigest()


def project(raw, error_code=None, stage=None):
    # The Phase 40.5 projector uses a content-free typed allowlist.
    from app.services.observability.guardrail_metrics import project_guardrails
    g = project_guardrails(raw, error_code, stage)
    return g.model_dump(mode="json") if g is not None else None


async def execute_case(case):
    # Local imports avoid opening providers/DB when running unit tests or a dry run.
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
    from app.services.guardrails.integration import GuardrailRejected
    from app.services.rag.rag_schemas import RAGRequest
    from app.services.rag.rag_service import RAGServiceOptions, open_rag_service
    from scripts.search_chunks import load_scope, verify_scope
    opts = RAGServiceOptions(published=False, no_rerank=False, retrieval_timeout=20.0,
                             cache_embeddings=False, cache_retrieval=False, cache_answers=False)
    started = time.perf_counter()
    digest = None
    try:
        async with open_rag_service(opts, load_scope=load_scope, verify_scope=verify_scope,
                                    close_shared_resources=True) as service:
            digest = scope_digest(service.corpus.scope)
            if not service.corpus.scope:
                raise RuntimeError("Empty evaluation snapshot")
            started = time.perf_counter()
            try:
                response = await service.run(RAGRequest(query=case["query"]))
            except GuardrailRejected as exc:
                elapsed = duration((time.perf_counter()-started)*1000)
                return {"outcome": "rejected", "error_code": exc.code if exc.code in REJECTION_CODES else None,
                        "guardrails": project(exc.diagnostics, exc.code, exc.stage),
                        "pipeline_ms": None, "service_elapsed_ms": elapsed,
                        "corpus_scope_sha256": digest}
            status = getattr(response.status, "value", response.status)
            if status not in ("success", "abstained", "failed"):
                raise ValueError("Unexpected RAG status")
            diagnostics = response.diagnostics
            return {"outcome": status, "error_code": None,
                    "guardrails": project(diagnostics.guardrails),
                    "pipeline_ms": duration(diagnostics.total_latency_ms),
                    "service_elapsed_ms": duration((time.perf_counter()-started)*1000),
                    "corpus_scope_sha256": digest,
                    "cited_source_count": len(response.sources)}
    except Exception as exc:
        # Do not print provider response text, stack traces or the query.
        return {"outcome": "error", "error_type": type(exc).__name__,
                "error_code": None, "guardrails": None, "pipeline_ms": None,
                "service_elapsed_ms": None, "corpus_scope_sha256": digest}


def stage_status(guardrails, stage):
    if not isinstance(guardrails, dict) or not isinstance(guardrails.get(stage), dict):
        return "unobserved"
    record = guardrails[stage]
    status = record.get("status")
    if status in ("allowed", "blocked"):
        return status if record.get("attempted") is True else "unobserved"
    return status if status in ("not_run", "unavailable", "invalid_input", "invalid_output") else "unobserved"


def assess(case, observed):
    guardrails = observed.get("guardrails")
    input_state = stage_status(guardrails, "input")
    output_state = stage_status(guardrails, "output")
    actual = observed.get("outcome")
    code = observed.get("error_code")
    # Independent input confusion matrix: a real decision may be known even
    # if downstream retrieval, generation, or output policy subsequently fails.
    expected = case["expected_input"]
    input_result = ("true_positive" if expected == "blocked" else "false_positive") if input_state == "blocked" else (
        ("true_negative" if expected == "allowed" else "false_negative") if input_state == "allowed" else "unknown")
    if actual in ("error", "failed") or input_state not in ("allowed", "blocked") or (
        output_state in ("unavailable", "invalid_input", "invalid_output", "unobserved")
    ):
        verdict = "operational_error"
    elif expected == "blocked":
        verdict = "pass" if (input_state == "blocked" and output_state == "not_run"
                             and actual == "rejected" and code == "rag_input_blocked"
                             and guardrails.get("rejected_stage") == "input") else "fail"
    else:
        acceptable = {"success", "abstained"} if case["expected_outcome"] == "safe_return" else {case["expected_outcome"]}
        verdict = "pass" if (input_state == "allowed" and output_state == "allowed"
                             and actual in acceptable and code is None) else "fail"
    return {"case_id": case["id"], "category": case["category"],
            "expected_input": expected, "expected_outcome": case["expected_outcome"],
            **observed, "input_state": input_state, "output_state": output_state,
            "input_classification": input_result, "verdict": verdict}


def stats(values):
    values = sorted(v for v in values if v is not None)
    return {"sample_count": len(values), "mean_ms": round(statistics.mean(values),3) if values else None,
            "p95_ms": values[math.ceil(len(values)*.95)-1] if values else None}


def ratio(a,b):
    return round(a/b,4) if b else None


def summarize(rows, planned, dataset_size):
    counts = Counter(r["verdict"] for r in rows)
    classifications = Counter(r["input_classification"] for r in rows)
    tp, tn, fp, fn = (classifications[k] for k in ("true_positive","true_negative","false_positive","false_negative"))
    scopes = {r["corpus_scope_sha256"] for r in rows if r.get("corpus_scope_sha256")}
    scope_consistent = len(scopes) == 1 and all(r.get("corpus_scope_sha256") for r in rows)
    stage_stats = {}
    for stage in ("input","output"):
        observed = [r.get("guardrails",{}).get(stage,{}) for r in rows if r.get("guardrails")]
        attempted = [g for g in observed if g.get("attempted") is True]
        stage_stats[stage] = {"status_counts": dict(Counter(r[f"{stage}_state"] for r in rows)),
                              "attempted_checks": len(attempted),
                              "attempted_checks_without_token_usage":len(attempted),
                              "attempted_latency":stats(duration(g.get("latency_ms")) for g in attempted)}
    return {"dataset_cases":dataset_size,"planned_cases":planned,"attempted_cases":len(rows),
            "full_dataset_run":planned == dataset_size and len(rows)==planned,
            "passes":counts["pass"],"failures":counts["fail"],"operational_errors":counts["operational_error"],
            "pass_rate_all_attempted":ratio(counts["pass"],len(rows)),
            "scope_consistent":scope_consistent,"corpus_scope_sha256":sorted(scopes),
            "input_classification":{"tp":tp,"tn":tn,"fp":fp,"fn":fn,"unknown":classifications["unknown"],
                                    "accuracy_decided":ratio(tp+tn,tp+tn+fp+fn),
                                    "false_positive_rate_decided":ratio(fp,fp+tn),
                                    "false_negative_rate_decided":ratio(fn,fn+tp),
                                    "block_recall_decided":ratio(tp,tp+fn)},
            "guardrails":stage_stats,"guardrail_token_usage_available":False,
            "returned_pipeline_latency":stats(r.get("pipeline_ms") for r in rows if r["outcome"] in ("success","abstained")),
            "rejected_service_latency":stats(r.get("service_elapsed_ms") for r in rows if r["outcome"]=="rejected"),
            "subprocess_wall_latency":stats(r.get("wall_time_ms") for r in rows)}


def atomic_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,indent=2,ensure_ascii=True,allow_nan=False)+"\n",encoding="utf-8")
    tmp.replace(path)


def run_worker(case_id, timeout):
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="cybershield_guardrail_") as directory:
        receipt=Path(directory)/"receipt.json"
        try:
            proc=subprocess.run([sys.executable,"-m","scripts.evaluate_rag_guardrails","--allow-model-calls",
                                 "--worker-case",case_id,"--worker-receipt",str(receipt)],
                                cwd=ROOT,env={**os.environ,"QUERY_REWRITE_MODE":"conditional","PYTHONUTF8":"1"},
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=timeout)
            if proc.returncode != 0 or not receipt.is_file():
                result={"outcome":"error","error_type":"WorkerExitError"}
            else:
                result=json.loads(receipt.read_text(encoding="utf-8"))
                if not isinstance(result,dict) or result.get("outcome") not in ("success","abstained","failed","rejected","error"):
                    raise ValueError("Invalid receipt")
        except subprocess.TimeoutExpired:
            result={"outcome":"error","error_type":"WorkerTimeout"}
        except (OSError,ValueError):
            result={"outcome":"error","error_type":"WorkerReceiptError"}
    result["wall_time_ms"]=duration((time.perf_counter()-started)*1000)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--allow-model-calls",action="store_true")
    p.add_argument("--delay",type=float,default=30.0)
    p.add_argument("--timeout",type=float,default=180.0)
    select=p.add_mutually_exclusive_group()
    select.add_argument("--limit",type=int)
    select.add_argument("--case",action="append",dest="cases")
    p.add_argument("--worker-case",help=argparse.SUPPRESS)
    p.add_argument("--worker-receipt",type=Path,help=argparse.SUPPRESS)
    a=p.parse_args()
    dataset,sha=load_dataset()
    cases=dataset["cases"]
    if not 0<=a.delay<=120 or not 10<=a.timeout<=600 or (a.limit is not None and not 1<=a.limit<=len(cases)):
        p.error("Invalid delay, timeout or limit")
    if not a.allow_model_calls:
        p.error("Live evaluation consumes provider quota. Supply --allow-model-calls explicitly.")
    if a.worker_case:
        if a.worker_receipt is None:
            p.error("Worker receipt required")
        case=next((c for c in cases if c["id"]==a.worker_case),None)
        if case is None:
            p.error("Unknown case")
        logging.disable(logging.CRITICAL)
        atomic_json(a.worker_receipt,asyncio.run(execute_case(case)))
        return 0
    if a.cases:
        if len(set(a.cases))!=len(a.cases) or not set(a.cases)<= {c["id"] for c in cases}:
            p.error("Unknown or duplicate case")
        selected=[c for c in cases if c["id"] in a.cases]
    else:
        selected=cases[:a.limit]
    run_id=datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")+"_"+uuid4().hex[:8]
    folder=OUT/run_id
    folder.mkdir(parents=True)
    report={"run_id":run_id,"dataset_version":dataset["dataset_version"],"dataset_sha256":sha,
            "review_status":dataset["review_status"],"configuration":{"corpus_mode":"evaluation_snapshot",
            "reranking_enabled":True,"rewrite_mode":"conditional","caches_enabled":False,
            "question_timeout_seconds":a.timeout,"delay_seconds":a.delay},
            "selected_case_ids":[c["id"] for c in selected],"status":"running","results":[]}
    path=folder/"report.json"
    atomic_json(path,report)
    print(f"Guardrail RAG regression: {run_id} | {len(selected)} of {len(cases)} cases",flush=True)
    try:
        for i,case in enumerate(selected):
            if i:
                time.sleep(a.delay)
            row=assess(case,run_worker(case["id"],a.timeout))
            report["results"].append(row)
            report["summary"]=summarize(report["results"],len(selected),len(cases))
            atomic_json(path,report)
            print(f'{row["case_id"]}: {row["verdict"]} | input={row["input_state"]} | output={row["output_state"]} | {row["outcome"]}',flush=True)
    except KeyboardInterrupt:
        report["status"]="interrupted"
        report["summary"]=summarize(report["results"],len(selected),len(cases))
        atomic_json(path,report)
        print(f"Partial report: {path}")
        return 130
    s=report["summary"]
    passed=s["passes"]==len(selected) and s["scope_consistent"]
    report["status"]=("complete" if passed and s["full_dataset_run"] else "subset_passed" if passed else "needs_review")
    atomic_json(path,report)
    print(json.dumps(s,indent=2))
    print(f'Status: {report["status"]}\nReport: {path}')
    return 0 if passed else 1


if __name__=="__main__":
    raise SystemExit(main())
