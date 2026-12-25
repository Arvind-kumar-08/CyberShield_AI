"""In-memory target-only evaluation orchestration. No provider or DB imports."""
import asyncio
import math
from collections import Counter
from statistics import mean
from app.services.evaluation.dataset_candidates import CandidateError, build_dataset, canonical_bytes, sha256

METRICS = ("faithfulness", "answer_relevance", "answer_completeness",
           "citation_correctness", "citation_coverage", "context_relevance")
REJECTION_CODES = {"rag_input_blocked", "rag_output_blocked", "rag_guardrail_unavailable", "rag_invalid_input"}

class ScopeIntegrityError(RuntimeError):
    pass

class CaseRejected(RuntimeError):
    def __init__(self, code):
        self.code = code if code in REJECTION_CODES else "rag_guardrail_unavailable"
        super().__init__(self.code)

def duration(value):
    return round(value, 3) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None

def safe_usage(raw, keys):
    raw = raw if isinstance(raw, dict) else {}
    return {k: raw[k] if type(raw.get(k)) is int and raw[k] >= 0 else None for k in keys}

def metric_values(values):
    result = {}
    for name in METRICS:
        v = values[name]
        if v is not None and (type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1):
            raise ValueError("invalid_metric")
        result[name] = v
    return result

def validate_dataset(source, dataset):
    # Reconstruct through the same evidence validator rather than trusting persisted labels.
    try:
        questions = dataset["questions"]
        raw = {"questions": [{"question": q["question"], "chunk_id": q["evidence"][0]["chunk_id"],
                               "evidence_quote": q["evidence"][0]["quote"]} for q in questions]}
        rebuilt = build_dataset(source, canonical_bytes(raw).decode(), count=len(questions),
                                model=dataset["generator_model"])
        if canonical_bytes(rebuilt) != canonical_bytes(dataset):
            raise ScopeIntegrityError("candidate_dataset_mismatch")
    except (KeyError, IndexError, TypeError, ValueError):
        raise ScopeIntegrityError("candidate_dataset_invalid") from None

def pinned_scope(source):
    return {str(source.version_id): [source.source_sha256, source.chunk_count]}

def verify_trace_scope(trace, source):
    if trace.get("corpus_scope") != pinned_scope(source):
        raise ScopeIntegrityError("trace_scope_mismatch")
    chunks = trace["retrieval"]["chunks"]
    if not isinstance(chunks, list):
        raise ScopeIntegrityError("invalid_trace_chunks")
    for chunk in chunks:
        meta = chunk.get("metadata") or {}
        hashes = [h for h in (chunk.get("source_sha256"), meta.get("source_sha256")) if h is not None]
        if not hashes or any(h != source.source_sha256 for h in hashes):
            raise ScopeIntegrityError("retrieved_source_mismatch")

def page_question(question):
    evidence = question["evidence"][0]
    start, end = evidence["page_start"], evidence["page_end"]
    if end-start > 1000:
        raise ScopeIntegrityError("evidence_page_range_too_large")
    return {**question, "evidence": [{"source": "target", "pages": list(range(start, end+1))}]}

def guard_state(diagnostics, stage):
    raw = diagnostics.get("guardrails", {}).get(stage, {})
    return raw.get("status") if raw.get("attempted") is True else None

def summarize(rows):
    evaluated = [r for r in rows if r["evaluation_status"] == "evaluated"]
    measured = [r["retrieval"] for r in rows if r.get("retrieval") is not None]
    n = len(rows)
    successes = sum(r["actual_status"] == "success" for r in rows)
    decided = sum(r["actual_status"] in {"success", "abstained", "rejected"} for r in rows)
    rates = {}
    for name in METRICS:
        vals = [r["metrics"][name] for r in evaluated if r["metrics"][name] is not None]
        rates[name] = {"mean": round(mean(vals), 4) if vals else None, "evaluated_questions": len(vals)}
    return {"planned": n, "attempted": n, "semantically_evaluated": len(evaluated),
            "operational_errors": sum(r["evaluation_status"] == "operational_error" for r in rows),
            "outcomes": dict(Counter(r["actual_status"] for r in rows)),
            "answerable_success_rate_all_attempted": successes/n if n else None,
            "answerable_success_rate_decided": successes/decided if decided else None,
            "decided_questions": decided,
            "retrieval": {"measured_questions": len(measured),
                          "hit_rate": round(mean(m["hit"] for m in measured),4) if measured else None,
                          "page_recall": round(mean(m["page_recall"] for m in measured),4) if measured else None,
                          "mrr": round(mean(m["reciprocal_rank"] for m in measured),4) if measured else None},
            "metrics": rates}

async def evaluate_target(source, dataset, *, check_source, run_trace, validate_trace, page_evidence,
                          score, delay=30):
    """Injected seams reuse existing benchmark validation and semantic scorer."""
    if type(delay) not in (int,float) or not math.isfinite(delay) or not 0 <= delay <= 300:
        raise ValueError("invalid_delay")
    validate_dataset(source, dataset)
    dataset_digest = sha256(dataset)
    rows = []
    for i, question in enumerate(dataset["questions"]):
        if i and delay:
            await asyncio.sleep(delay)
        await check_source()
        row = {"question_id": question["id"], "actual_status": "error",
               "evaluation_status": "operational_error", "retrieval": None}
        try:
            trace = await run_trace(question)
        except CaseRejected as exc:
            row["actual_status"] = "rejected" if exc.code in {"rag_input_blocked","rag_output_blocked"} else "error"
            row["evaluation_status"] = "not_applicable" if row["actual_status"] == "rejected" else "operational_error"
            row["error_code"] = exc.code
        except ScopeIntegrityError:
            raise
        except Exception:
            row["error_code"] = "rag_execution_error"
        else:
            # Inconsistent trace is an integrity failure, never a quality score.
            try:
                verify_trace_scope(trace, source)
                validate_trace(trace, question, {source.source_sha256}, pinned_scope(source))
                response = trace["response"]
                status = response["status"]
                diagnostics = response["diagnostics"]
                if status not in {"success", "abstained", "failed"}:
                    raise ScopeIntegrityError("unknown_rag_status")
                if status in {"success", "abstained"} and (
                    guard_state(diagnostics, "input") != "allowed" or guard_state(diagnostics, "output") != "allowed"
                ):
                    raise ScopeIntegrityError("missing_guardrail_approval")
                row.update(actual_status=status, pipeline_ms=duration(diagnostics.get("total_latency_ms")),
                           retrieval=page_evidence(trace, page_question(question), {"target":{"sha256":source.source_sha256}}),
                           retrieval_strategy=diagnostics.get("retrieval_strategy"),
                           provider=response["generation"].get("provider"), model=response["generation"].get("model"))
                if status == "success" and (not isinstance(response.get("answer"),str) or not response["answer"].strip()):
                    raise ScopeIntegrityError("missing_success_answer")
            except Exception:
                raise ScopeIntegrityError("trace_validation_failed") from None
            await check_source()
            if status == "success":
                try:
                    result = await score(question, trace)
                    row.update(metrics=metric_values(result["metrics"]), judge_latency_ms=duration(result["latency_ms"]),
                               judge_usage=safe_usage(result["usage"], ("prompt_token_count","candidates_token_count","total_token_count")),
                               evaluation_status="evaluated")
                except Exception:
                    row["error_code"] = "judge_execution_error"
            elif status == "abstained":
                row["evaluation_status"] = "not_applicable"
            else:
                row["error_code"] = "rag_generation_failed"
        await check_source()
        rows.append(row)
    if sha256(dataset) != dataset_digest:
        raise ScopeIntegrityError("dataset_changed")
    summary = summarize(rows)
    return {"report_version": "target-evaluation-v1", "status": "needs_review" if not summary["operational_errors"] else "incomplete",
            "scope_mode": "target_only", "scope": source.scope(), "scope_sha256": sha256(source.scope()),
            "dataset_sha256": dataset_digest, "review_status": "provisional",
            "semantic_labels_verified": False, "results": rows, "summary": summary}
