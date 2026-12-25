"""One bounded Gemini call; no new model vendor or evaluator."""
import os
from time import perf_counter
from app.services.evaluation.dataset_candidates import (
    CandidateError, SYSTEM_PROMPT, build_dataset, request_payload, sha256,
)
DEFAULT_MODEL = "gemini-3.5-flash-lite"

def usage_value(value):
    return value if type(value) is int and value >= 0 else None

def generate_candidates(source, *, count=3, model=DEFAULT_MODEL, timeout=60, client_factory=None):
    if not isinstance(model, str) or not model.strip() or len(model) > 100:
        raise CandidateError("invalid_model")
    if type(timeout) is not int or not 1 <= timeout <= 120:
        raise CandidateError("invalid_timeout")
    payload = request_payload(source, count)
    if client_factory is None:
        key = os.getenv("GEMINI_API_KEY")
        if not key:
            raise CandidateError("missing_gemini_api_key")
        from google import genai
        from google.genai import types
        client_factory = lambda: genai.Client(api_key=key, vertexai=False,
            http_options=types.HttpOptions(timeout=timeout*1000,
                retry_options=types.HttpRetryOptions(attempts=1)))
    start = perf_counter()
    try:
        with client_factory() as client:
            response = client.models.generate_content(model=model, contents=payload,
                config={"system_instruction": SYSTEM_PROMPT, "response_mime_type": "application/json",
                        "temperature": 0.1, "max_output_tokens": 4096})
            raw = response.text
            usage = getattr(response, "usage_metadata", None)
    except Exception as exc:
        code = getattr(exc, "code", None)
        # Avoid echoing potentially sensitive provider bodies.
        raise CandidateError(f"candidate_provider_http_{code}" if type(code) is int and 100 <= code <= 599
                             else "candidate_provider_error") from None
    dataset = build_dataset(source, raw, count=count, model=model)
    return dataset, {"dataset_sha256": sha256(dataset), "model": model,
        "latency_ms": round((perf_counter()-start)*1000, 3),
        "usage": {"input_tokens": usage_value(getattr(usage, "prompt_token_count", None)),
                  "output_tokens": usage_value(getattr(usage, "candidates_token_count", None)),
                  "total_tokens": usage_value(getattr(usage, "total_token_count", None))}}
