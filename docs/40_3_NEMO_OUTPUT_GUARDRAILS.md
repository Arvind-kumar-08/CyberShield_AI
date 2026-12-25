# Phase 40.3 — NeMo Output Guardrails
## Purpose
The standalone output safety layer assesses already-generated candidate answers.
It does not modify the existing RAG generator, retrieval pipeline, API, cache,
database, dependency versions or environment configuration.

## Architecture and decision contract
The pinned NeMo Guardrails 0.25.0 LLMRails engine uses the existing Groq API
credentials and openai/gpt-oss-20b with a separate output-only configuration.
The original question and complete answer are passed as user and assistant
messages to check_async with RailType.OUTPUT. No new answer is generated.
A custom binary parser accepts exactly yes/no (case and outer whitespace ignored).
A request-local receipt records the actual parsed verdict. The asynchronous
lock serializes checks on one instance. The timeout includes lock acquisition.

- allowed: the parser observed one no, NeMo reported passed, and the answer
  is exactly unchanged. The caller can return the original candidate.
- blocked: one yes and matching blocked status. Use the fixed safe refusal.
- invalid_output: invalid question context or candidate, rejected locally with
  no classifier call. Question limit 500 characters; answer limit 20,000.
- unavailable: timeout, exception, missing/multiple/malformed verdict, unknown
  status, modified content, or contradictory verdict/result. Withhold answer.

Decisions contain only status, reason, elapsed time, attempted flag, policy version,
and classifier model. An attempted check does not establish provider token usage.
The component does not log question, answer, or provider exception. The smoke
script suppresses dependency logging; production integration must separately
configure NeMo logging/tracing and existing payload logging to avoid leaks.
The actual text is sent to the configured external classifier provider.
No real credentials or private data should be used in test cases.

## Why two rails?
Input validation prevents disallowed user requests from reaching retrieval and
generation. Output validation checks the generated content even if the original
question was safe. This helps against unsafe generation and indirect injection,
but is not a guaranteed defense. The model-based rail can make mistakes.
It is not a grounding/faithfulness judge, citation verifier, PII redactor, or
complete prompt-injection detector. Do not send raw model/tool errors as answers.

## Verification
Run from the project root with the existing Python environment:
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_output_guardrails.py" -v
.\.venv\Scripts\python.exe -m scripts.test_output_guardrails --allow-model-calls --delay 3 --timeout 15
```
Offline tests mock the SDK, not the model. Live cases use synthetic answer
strings to verify actual NeMo/Groq compatibility and expected allow/block
outcomes, including safe refusal and abstention. Expected 8/8; actual results
must be measured on Windows. Individual failures must be investigated rather
than weakening the policy or bypassing the rail.

## Integration plan (next phase)
Original input -> input check -> query rewriting -> retrieval/context assembly ->
generation (including answer cache hits) -> output check -> final response.
Use fail-closed handling for unavailable checks. Never release rejected text
or its citations; avoid caching unapproved output and check hits too.
Retain real application errors instead of treating them as safe answers.
Preserve distinct statuses and report rail latency and outcome separately.
Context-specific protections, dashboard instrumentation, privacy-safe payload
handling, and expanded adversarial tests remain subsequent work.

## References
- https://docs.nvidia.com/nemo/guardrails/v0.25.0/run-guardrailed-inference/using-python-apis/check-messages
- https://docs.nvidia.com/nemo/guardrails/v0.25.0/configure-guardrails/guardrail-catalog/self-check
