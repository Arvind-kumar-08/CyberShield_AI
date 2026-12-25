# Phase 40.2 — Standalone NVIDIA NeMo input rails

Scope: real NeMo Guardrails 0.25.0 configuration for an input-only LLM self-check using the existing Groq model and its OpenAI-compatible endpoint. Existing RAG and API are untouched. SDK and model smoke test are required on Windows; the 16 wrapper unit tests use fake engines only.

## Installation

Run from PowerShell in the CyberShield_AI directory. First repeat the dependency dry run (or use the same constraints file from 40.1). Stop if pip reports a conflict. Once the dry run succeeds:
```powershell
$constraints = Join-Path $env:TEMP "cybershield_guardrails_constraints_$([guid]::NewGuid()).txt"
.\.venv\Scripts\python.exe -m pip list --format=freeze | Set-Content -LiteralPath $constraints -Encoding ASCII
.\.venv\Scripts\python.exe -m pip install --dry-run --constraint $constraints "nemoguardrails==0.25.0"
if ($LASTEXITCODE -ne 0) { throw "Dependency conflict; stop." }
.\.venv\Scripts\python.exe -m pip install --constraint $constraints "nemoguardrails==0.25.0"
if ($LASTEXITCODE -ne 0) { throw "Installation failed." }
.\.venv\Scripts\python.exe -m pip check
```
No upgrade or removal of the current libraries is intentionally requested. New transitive packages may be installed. Archive installer writes only new files and refuses modified destinations. No .env edit is necessary; the live smoke command loads existing GROQ_API_KEY from .env without printing it.

## Contract and design

- The SDK uses LLMRails directly rather than the IORails engine, because this configuration registers a custom strict parser. Only input rails are requested through check_async; there is no answer-generation request.
- Classifier prompt explicitly permits defensive security and unrelated benign questions; the latter can be abstained by the existing RAG pipeline later. It rejects requests for secrets, instruction override and harmful conduct. This is an LLM policy classification, not a guarantee against prompt injection.
- Raw input is preserved. Local validation rejects empty, longer-than-500-character or NUL-containing strings before provider work.
- The parser accepts yes/no only (case/outer whitespace normalized), with yes meaning block. Any invalid output fails closed. A per-invocation receipt confirms the parser actually ran; passing framework status without an exact no receipt is not sufficient. Only matching yes/blocked or no/passed results are trusted; modified, contradictory, unknown or missing outcomes are unavailable. The SDK's custom-parser dispatch and response content must be verified in the real smoke run.
- Distinct outcomes: allowed, blocked, invalid_input, unavailable. A blocked decision uses fixed safe refusal text; an unavailable decision uses fixed retry text. Never send model refusal content or exception details to the user. A timeout bounds awaited work (provider cancellation behaviour may vary); cancellation propagates. Single-instance lock serializes checks; queue wait counts toward timeout.
- No logs, traces, or current API telemetry modifications in this phase. Only status, bounded reason, model, policy version, attempted flag, and latency are returned. Token usage is not yet collected; it must remain unknown rather than fabricated. Real user text would be sent to the hosted safety classifier after integration, requiring privacy review and sensitive-input handling before production. Only synthetic inputs are used by the live smoke. Do not input actual credentials. SDK logging is suppressed in the smoke script, not globally in the service.
- No custom GPU/NIM server. No standalone guardrails HTTP service. Output/context/cache checks, lifecycle and concurrency/load tests, API mapping, privacy-safe logging and metric accounting come later.

## Verify

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_input_guardrails.py" -v
.\.venv\Scripts\python.exe -m scripts.test_input_guardrails --allow-model-calls --delay 3 --timeout 15
```
Second command makes seven sequential model checks and prints expected vs actual statuses without raw input. 7/7 is the smoke target; any unavailable or mismatched case exits nonzero. Check SDK config and parser integration if unverified_rail_result appears. A pass is only a smoke, not security certification. Keep the original RAG running without this guard until later integration and safety evaluation.

Official SDK documentation (v0.25.0):
- https://docs.nvidia.com/nemo/guardrails/v0.25.0/run-guardrailed-inference/using-python-apis/check-messages
- https://docs.nvidia.com/nemo/guardrails/v0.25.0/configure-guardrails/guardrail-catalog/self-check
- https://docs.nvidia.com/nemo/guardrails/v0.25.0/configure-guardrails/configuration-reference
- https://docs.nvidia.com/nemo/guardrails/v0.25.0/guardrails-python-sdk/nemoguardrails/rails/llm/llmrails
