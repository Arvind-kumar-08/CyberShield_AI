"""Pure validation for durable evaluation jobs; no database or provider imports."""
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
import re
from uuid import UUID

DEFAULT_PROFILE = "continuous-v1"
DEFAULT_LEASE_SECONDS = 120
DEFAULT_MAX_ATTEMPTS = 3

class LostEvaluationLease(RuntimeError):
    pass

class EvaluationJobConflict(RuntimeError):
    pass

@dataclass(frozen=True)
class EvaluationLease:
    job_id: UUID
    version_id: UUID
    token: UUID
    attempt_count: int
    max_attempts: int
    expires_at: datetime

def key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value):
        raise ValueError("Invalid evaluation key")
    return value

def digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Expected lowercase SHA-256")
    return value

def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Expected integer in [{low}, {high}]")
    return value

def error_code(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,99}", value):
        raise ValueError("Invalid machine-readable error code")
    return value

def summary_metrics(value):
    # Flat, bounded numerical summaries only; no question text or raw assessment.
    if not isinstance(value, dict) or len(value) > 40:
        raise ValueError("Invalid summary")
    result = {}
    counts = {"planned", "attempted", "evaluated", "failed", "pending", "operational_errors",
              "correct_abstentions", "expected_unanswerable", "known_input_tokens", "known_output_tokens"}
    scores = {"faithfulness", "answer_relevance", "answer_completeness", "citation_correctness",
              "citation_coverage", "context_relevance", "page_recall", "hit_rate", "mrr",
              "abstention_accuracy", "answerable_success_rate"}
    latency = {"mean_pipeline_ms", "p95_pipeline_ms", "mean_judge_ms"}
    for name, item in value.items():
        if name not in counts | scores | latency:
            raise ValueError("Unknown summary metric")
        if item is None:
            result[name] = None
            continue
        if name in counts:
            result[name] = integer(item, 0, 10**12)
        else:
            if type(item) not in (float, int) or not isfinite(item) or not 0 <= item <= (1 if name in scores else 10**9):
                raise ValueError("Invalid metric value")
            result[name] = item
    return result
