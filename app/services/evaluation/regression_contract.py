"""Paired regression diagnostics, separate from frozen benchmark and target labels."""
import asyncio
import math
from statistics import mean
from uuid import UUID

from app.services.evaluation.dataset_candidates import sha256
from app.services.evaluation.target_evaluation import (
    CaseRejected, ScopeIntegrityError, METRICS, metric_values, guard_state, duration, safe_usage,
)
from app.services.evaluation.job_contract import digest

FROZEN_SHA256 = "96fbd0019802a7e406e282f816b4c91e980f55c7e37d270319c5b301f028289d"
DEFAULT_COUNT = 3

def select_questions(dataset, count):
    if dataset.get("dataset_version") != "rag-ground-truth-v2" or dataset.get("review_status") != "frozen":
        raise ScopeIntegrityError("frozen_v2_required")
    test = sorted((q for q in dataset["questions"] if q["split"] == "test"), key=lambda q:q["id"])
    if not test or any(q.get("reviewed") is not True for q in test):
        raise ScopeIntegrityError("unreviewed_or_empty_test_split")
    if type(count) is not int or not 1 <= count <= len(test):
        raise ValueError("invalid_regression_count")
    positive = [q for q in test if q["answerable"] is True]
    negative = [q for q in test if q["answerable"] is False]
    if not positive or not negative:
        raise ScopeIntegrityError("missing_answerability_group")
    order=[]
    while positive or negative:
        order.extend(positive[:2]); del positive[:2]
        order.extend(negative[:1]); del negative[:1]
    return order[:count], len(test)

def make_scopes(baseline, target, sources, document_ids):
    expected = {item["sha256"] for item in sources.values()}
    if not baseline or any(not isinstance(k,UUID) or type(v[1]) is not int or v[1]<1 for k,v in baseline.items()):
        raise ScopeIntegrityError("invalid_baseline_scope")
    for h in expected: digest(h)
    if {v[0] for v in baseline.values()} != expected or len(expected)!=len(baseline):
        raise ScopeIntegrityError("baseline_dataset_hash_mismatch")
    if target.version_id in baseline or target.source_sha256 in expected:
        raise ScopeIntegrityError("target_already_in_baseline")
    candidate = {**baseline,target.version_id:(target.source_sha256,target.chunk_count)}
    if set(candidate)!=set(document_ids) or len(set(document_ids.values()))!=len(candidate):
        raise ScopeIntegrityError("missing_or_duplicate_logical_document")
    return {"baseline":dict(baseline),"candidate":candidate}

def serialized_scope(scope):
    return {str(k):list(v) for k,v in scope.items()}

def verify_trace_sources(trace, scope):
    expected = {v[0] for v in scope.values()}
    if trace.get("corpus_scope") != serialized_scope(scope):
        raise ScopeIntegrityError("regression_trace_scope_mismatch")
    for chunk in trace["retrieval"]["chunks"]:
        meta = chunk.get("metadata") or {}
        hashes = [h for h in (chunk.get("source_sha256"),meta.get("source_sha256")) if h is not None]
        if not hashes or len(set(hashes))!=1 or hashes[0] not in expected:
            raise ScopeIntegrityError("regression_retrieved_source_mismatch")

def delta(values):
    return {"paired_questions":len(values),
            "baseline_mean":round(mean(x[0] for x in values),4) if values else None,
            "candidate_mean":round(mean(x[1] for x in values),4) if values else None,
            "delta":round(mean(x[1]-x[0] for x in values),4) if values else None}

def summarize_pairs(pairs):
    comparable={name:[] for name in METRICS}
    retrieval={name:[] for name in ("hit","page_recall","reciprocal_rank")}
    changes=[]
    review=[]
    for pair in pairs:
        a,b=pair["baseline"],pair["candidate"]
        if a["actual_status"]!=b["actual_status"]:
            changes.append({"question_id":pair["question_id"],"baseline":a["actual_status"],"candidate":b["actual_status"]})
        if not pair["expected_answerable"] and (a["actual_status"]=="success" or b["actual_status"]=="success"):
            review.append(pair["question_id"])
        if a["retrieval"] is not None and b["retrieval"] is not None:
            for m in retrieval:
                retrieval[m].append((a["retrieval"][m],b["retrieval"][m]))
        if (a["evaluation_status"]==b["evaluation_status"]=="evaluated"
                and a.get("provider")==b.get("provider") and a.get("model")==b.get("model")
                and a.get("provider") and a.get("model")):
            for m in comparable:
                x,y=a["metrics"][m],b["metrics"][m]
                if x is not None and y is not None:
                    comparable[m].append((x,y))
    operational=sum(p[arm]["evaluation_status"]=="operational_error" for p in pairs for arm in ("baseline","candidate"))
    return {"paired_questions":len(pairs),"operational_errors":operational,
            "status_changes":changes,"answerability_review_required":review,
            "route_changed_questions":[p["question_id"] for p in pairs if
                p["baseline"].get("model") and p["candidate"].get("model") and
                (p["baseline"].get("provider"),p["baseline"].get("model")) !=
                (p["candidate"].get("provider"),p["candidate"].get("model"))],
            "semantic_deltas":{k:delta(v) for k,v in comparable.items()},
            "retrieval_deltas":{k:delta(v) for k,v in retrieval.items()}}

async def compare_regression(dataset, dataset_hash, count, scopes, *, check_scope, run_trace,
                             validate_trace, page_evidence, score, delay=30):
    digest(dataset_hash)
    if type(delay) not in (int,float) or not math.isfinite(delay) or not 0<=delay<=300:
        raise ValueError("invalid_delay")
    questions,total=select_questions(dataset,count)
    original=sha256(dataset)
    pairs=[]
    calls=0
    for q in questions:
        pair={"question_id":q["id"],"expected_answerable":q["answerable"]}
        for arm in ("baseline","candidate"):
            if calls and delay: await asyncio.sleep(delay)
            calls+=1
            scope=scopes[arm]
            await check_scope(scope)
            row={"actual_status":"error","evaluation_status":"operational_error","retrieval":None}
            try:
                trace=await run_trace(q,scope)
            except CaseRejected as exc:
                row["error_code"]=exc.code
                if exc.code in {"rag_input_blocked","rag_output_blocked"}:
                    row.update(actual_status="rejected",evaluation_status="not_applicable")
            except ScopeIntegrityError:
                raise
            except Exception:
                row["error_code"]="rag_execution_error"
            else:
                try:
                    verify_trace_sources(trace,scope)
                    validate_trace(trace,q,{v[0] for v in scope.values()},serialized_scope(scope))
                    r=trace["response"]; state=r["status"]; diag=r["diagnostics"]
                    if state not in {"success","abstained","failed"}:
                        raise ScopeIntegrityError("unknown_status")
                    if state in {"success","abstained"} and any(guard_state(diag,s)!="allowed" for s in ("input","output")):
                        raise ScopeIntegrityError("guardrail_approval_missing")
                    if state=="success" and (not isinstance(r.get("answer"),str) or not r["answer"].strip()):
                        raise ScopeIntegrityError("empty_success_answer")
                    row.update(actual_status=state,pipeline_ms=duration(diag.get("total_latency_ms")),
                               provider=r["generation"].get("provider"),model=r["generation"].get("model"),
                               retrieval=page_evidence(trace,q,dataset["sources"]))
                except ScopeIntegrityError:
                    raise
                except Exception:
                    raise ScopeIntegrityError("regression_trace_validation_failed") from None
                await check_scope(scope)
                if state=="success" and q["answerable"]:
                    try:
                        j=await score(q,trace)
                        row.update(metrics=metric_values(j["metrics"]),judge_latency_ms=duration(j["latency_ms"]),
                                   judge_usage=safe_usage(j["usage"],("prompt_token_count","candidates_token_count","total_token_count")),
                                   evaluation_status="evaluated")
                    except Exception:
                        row["error_code"]="judge_execution_error"
                elif state=="failed":
                    row["error_code"]="rag_generation_failed"
                else:
                    row["evaluation_status"]="not_applicable"
                    if state=="success" and not q["answerable"]:
                        row["label_review_required"]=True
            await check_scope(scope)
            pair[arm]=row
        pairs.append(pair)
    if sha256(dataset)!=original: raise ScopeIntegrityError("dataset_mutated")
    summary=summarize_pairs(pairs)
    return {"report_version":"continuous-regression-v1","status":"incomplete" if summary["operational_errors"] else "needs_review",
            "dataset_sha256":dataset_hash,"dataset_review_status":"frozen","candidate_answerability_verified":False,
            "selection":{"profile":"paired-stratified-v1","selected":count,"total_test_questions":total,"full_test_split":count==total},
            "scopes":{k:{"versions":serialized_scope(v),"sha256":sha256(serialized_scope(v))} for k,v in scopes.items()},
            "pairs":pairs,"summary":summary}
