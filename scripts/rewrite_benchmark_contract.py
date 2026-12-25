"""Shared validation for explicit query-rewrite experiments and legacy baselines."""
import hashlib
import math
from collections import Counter
from statistics import mean

from app.services.query_rewriting.query_rewriter import (
    PROMPT_VERSION, RewriteSettings, should_rewrite, protected_terms,
)

MODES = ("off", "conditional", "always")
REASONS = {
    "disabled": {"mode_off"},
    "skipped": {"well_formed_question"},
    "kept": {"model_kept", "unchanged"},
    "rewritten": {"validated_format"},
    "fallback": {"chain_unavailable", "timeout", "provider_error", "invalid_output",
                 "keep_mismatch", "protected_term_changed"},
}


def config_for_mode(mode):
    s = RewriteSettings(mode=mode)
    return dict(mode=s.mode, model=s.model, timeout_seconds=s.timeout_seconds,
                max_output_tokens=s.max_output_tokens, prompt_version=PROMPT_VERSION)


def child_rewrite_env(config):
    return {
        "QUERY_REWRITE_MODE": config["mode"],
        "QUERY_REWRITE_MODEL": config["model"],
        "QUERY_REWRITE_TIMEOUT_SECONDS": str(config["timeout_seconds"]),
        "QUERY_REWRITE_MAX_OUTPUT_TOKENS": str(config["max_output_tokens"]),
    }


def file_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_rewrite(trace, original, config=None):
    """Check effective text and outcome, not semantic equivalence.

    Legacy runs must be original-query baselines. Explicit-mode runs require
    Phase 39.3 metadata even in off mode. Return the exact manifest projection.
    """
    if any(trace[key]["query"] != original for key in ("request", "context", "response")):
        raise ValueError("Original query mismatch")
    effective = trace["retrieval"]["query"]
    raw = trace["response"]["diagnostics"].get("query_rewriting")
    if config is None:
        if effective != original or (raw and raw.get("status") != "disabled"):
            raise ValueError("Legacy run cannot contain enabled rewriting")
        return None
    if config["mode"] not in MODES or config["prompt_version"] != PROMPT_VERSION:
        raise ValueError("Invalid rewrite configuration")
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Missing rewrite diagnostics")
    status, reason, attempted = raw["status"], raw["reason"], raw["attempted"]
    if status not in REASONS or reason not in REASONS[status] or type(attempted) is not bool:
        raise ValueError("Invalid rewrite outcome")
    mode = config["mode"]
    expected_skip = mode == "conditional" and not should_rewrite(original)
    allowed = {"disabled"} if mode == "off" else {"skipped"} if expected_skip else {"kept","rewritten","fallback"}
    if status not in allowed:
        raise ValueError("Outcome inconsistent with configured mode")
    expected_attempt = status in {"kept","rewritten"} or (status=="fallback" and reason!="chain_unavailable")
    if attempted != expected_attempt:
        raise ValueError("Inconsistent attempt flag")
    if raw.get("model") != (config["model"] if attempted else None):
        raise ValueError("Rewrite model mismatch")
    if raw.get("prompt_version") != (None if status=="disabled" else config["prompt_version"]):
        raise ValueError("Rewrite prompt version mismatch")
    if not isinstance(effective,str) or not 1 <= len(effective) <= 500:
        raise ValueError("Invalid retrieval query")
    if status=="rewritten":
        if effective==original or effective.strip()!=effective or any(ord(c)<32 for c in effective):
            raise ValueError("Invalid rewritten text")
        if not protected_terms(original).issubset(protected_terms(effective)):
            raise ValueError("Protected terms missing")
    elif effective!=original:
        raise ValueError("Unchanged status has different retrieval query")
    latency=raw["latency_ms"]
    if type(latency) not in (int,float) or not math.isfinite(latency) or latency<0:
        raise ValueError("Invalid rewrite latency")
    usage=raw["usage"]
    if not isinstance(usage,dict):
        raise ValueError("Invalid rewrite usage")
    safe_usage={}
    for k in ("input_tokens","output_tokens","total_tokens"):
        v=usage[k]
        if v is not None and (type(v) is not int or v<0 or not attempted):
            raise ValueError("Invalid rewrite token usage")
        safe_usage[k]=v
    return dict(retrieval_query=effective,status=status,reason=reason,attempted=attempted,
                latency_ms=latency,model=raw.get("model"),prompt_version=raw.get("prompt_version"),
                usage=safe_usage)


def verify_manifest_trace(trace, row, original, config, path):
    projected=validate_rewrite(trace,original,config)
    if config is not None:
        if row.get("query_rewriting") != projected or row.get("trace_sha256") != file_sha(path):
            raise ValueError("Trace/manifest rewrite metadata or digest mismatch")
    return projected


def p95(values):
    return sorted(values)[math.ceil(len(values)*.95)-1] if values else None


def rewrite_summary(rows):
    observed=[r["query_rewriting"] for r in rows if r.get("query_rewriting") is not None]
    attempts=[r for r in observed if r["attempted"]]
    counts=Counter(r["status"] for r in observed)
    latencies=[r["latency_ms"] for r in attempts]
    return dict(observed_questions=len(observed),unobserved_questions=len(rows)-len(observed),
                statuses=dict(counts),attempted_questions=len(attempts),
                mean_attempted_latency_ms=round(mean(latencies),3) if latencies else None,
                p95_attempted_latency_ms=p95(latencies),
                known_tokens={k:sum(r["usage"][k] or 0 for r in attempts)
                              for k in ("input_tokens","output_tokens","total_tokens")},
                missing_usage={k:sum(r["usage"][k] is None for r in attempts)
                               for k in ("input_tokens","output_tokens","total_tokens")})


def page_evidence(trace, question, sources):
    """Gold source/page overlap at the returned chunk depth (not semantic entailment).

    Null when answer is unanswerable or metadata is incomplete; empty ranked
    result for answerable question is a measured miss.
    """
    if not question["answerable"]:
        return None
    target={(sources[e["source"]]["sha256"],page) for e in question["evidence"] for page in e["pages"]}
    chunks=trace["retrieval"].get("chunks")
    if not target or not isinstance(chunks,list):
        return None
    found=set()
    first=None
    for rank,chunk in enumerate(chunks,1):
        sha=chunk.get("source_sha256")
        meta=chunk.get("metadata") or {}
        pages=meta.get("page_numbers")
        if not isinstance(sha,str) or not isinstance(pages,list) or not pages or any(type(p) is not int or p<1 for p in pages):
            return None
        matches=target.intersection((sha,p) for p in pages)
        if matches and first is None:
            first=rank
        found.update(matches)
    return dict(returned_chunks=len(chunks),gold_pages=len(target),matched_gold_pages=len(found),
                page_recall=len(found)/len(target),hit=bool(found),reciprocal_rank=1/first if first else 0.0)
