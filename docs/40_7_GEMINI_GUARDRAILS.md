# Phase 40.7 — Gemini guardrail provider migration

## Purpose
Separate safety-classification calls from Groq generation and reranking.
The existing NeMo Guardrails 0.25.0 input and output rails use Google's
OpenAI-compatible Gemini API and gemini-3.5-flash-lite. No NVIDIA-hosted
inference account or additional provider library is required for this path.

## Architecture
Input check → conditional query rewrite → embedding/retrieval/reranking →
generation or answer-cache result → output check → API response.
The original safety policies, strict yes/no parser, timeouts, fail-closed
behavior, and per-request safety checks, including cached answers, stay intact.
Groq remains the existing generation/reranking/rewrite provider; Gemini
also remains the embedding provider and existing generation fallback.
This does not eliminate provider quotas or enforce separate Gemini quotas.

The model label changes in guard decisions and the Loki projection.
Historical Groq decisions remain valid. No token usage is fabricated:
guardrail usage remains unavailable through the current adapter.

## Install and verify
Stop the API; extract the ZIP; run install_phase40_7.py --project <project>.
The installer backs up modified files, rejects missing/ambiguous anchors,
preserves unrelated source and does not change .env, database or dependencies.
Use existing GEMINI_API_KEY in .env, loaded via dotenv or uvicorn --env-file.
Never print the key.

From the project root run:
- python -m unittest discover -s tests -p "test_gemini_guardrails.py" -v
- python -m unittest discover -s tests -p "test_*guardrails.py" -v
- python -m scripts.test_input_guardrails --allow-model-calls --delay 10 --timeout 15
- python -m scripts.test_output_guardrails --allow-model-calls --delay 10 --timeout 15
- python -m scripts.evaluate_rag_guardrails --allow-model-calls --case safe_007 --case outside_001 --case block_001 --delay 60

Verify live decisions identify gemini-3.5-flash-lite, benign queries succeed,
unsupported ones abstain, and blocked input never reaches output checking.
After successful smoke tests and available quota, run the complete 18-case
suite with --allow-model-calls --delay 90. Do not claim the migration is
validated until live tests pass. If quota, upstream refusal, unavailable
output, or malformed verdict occurs, the service still fails closed.

For rollback stop the API, restore only the six existing files from the
installer's printed backup folder (preserving later edits if applicable),
and remove the two newly added files if desired. Restart the API.
Existing RAG model configuration and GROQ_API_KEY must remain available.

References:
- https://ai.google.dev/gemini-api/docs/openai
- https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite
- https://docs.nvidia.com/nemo/guardrails/reference/0-25
