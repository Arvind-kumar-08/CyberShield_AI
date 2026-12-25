# Phase 39.2 — Standalone LangChain query rewriting

## Design

Query rewriting is retrieval-oriented query transformation, not answer
generation or domain enforcement. Keep original query separately; future
integration embeds/reranks the effective retrieval query, while context and
generation use original query. No changes to current RAG or Redis keys in
this standalone release. No cloud observability upload enabled.

- **off** (default): zero calls and original query.
- **conditional**: cheap heuristic skips well-formed interrogative queries;
  fragments or selected conversational cues are candidates. Imperfect for
  multilingual, ambiguous or technically detailed input.
- **always**: explicit experimental mode; call model for each valid query.
  The model may still keep the original.
- LCEL: ChatPromptTemplate | ChatGroq bound to JSON object response format.
  Native async invocation with owned HTTPX clients and no retry; a 5 s
  default outer timeout. Model defaults to openai/gpt-oss-20b.
- Pydantic strict schema: action keep/rewrite and query of at most 500
  characters. No extra keys; no control characters; keep requires exact
  original. Simple conservative exact protected-term checks detect loss of
  uppercase acronyms, numeric identifiers, quoted spans and common negators.
  This is a lexical check, not semantic equivalence or an injection guard.
  A malicious/incorrect rewrite can still pass. No new facts/domain changes
  are allowed by the prompt, but this is not guaranteed.
- Invalid output, timeout or provider error falls back to original query.
  Cancellation propagates. Real provider usage (when exposed) is retained
  even when output validation fails; unknown usage is null, not zero.
- Result preserves original/effective query, status, reason, attempt flag,
  timing, model, prompt version and tokens. Smoke CLI prints those values
  only; do not pass private queries. No raw exception text.
- LangSmith trace context explicitly disabled around the chain. Groq still
  receives the query when a model call is made. Do not send secrets or
  sensitive real customer data. No production authorization or guardrail
  implementation in this release.

## Dependencies and Windows validation

Do not upgrade current environment packages blindly. Create a temporary
constraint file from current installed versions, then preview resolution:

```powershell
$constraints = Join-Path $env:TEMP "CyberShield_existing_packages.txt"
.\.venv\Scripts\python.exe -m pip list --format=freeze | Set-Content -LiteralPath $constraints -Encoding ascii
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pip install --dry-run -c "$constraints" langchain-core langchain-groq
```

If dry run fails, stop and inspect conflict. If it succeeds install the same
constrained packages and run pip check again, then record resolved versions
in project dependency management before integration. LangSmith is a transitive
dependency of LangChain Core. No NeMo install yet.

```powershell
.\.venv\Scripts\python.exe -m pip install -c "$constraints" langchain-core langchain-groq
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_query_rewriter.py" -v
.\.venv\Scripts\python.exe -m scripts.test_query_rewriting --query "What is phishing?" --mode conditional --allow-model-calls
.\.venv\Scripts\python.exe -m scripts.test_query_rewriting --query "fake mails help" --mode conditional --allow-model-calls
```

First example expected skipped, second may return rewritten or kept depending
on model. Fallback means inspect the safe reason; not a passed provider check.
The model smoke requires a valid GROQ_API_KEY in existing .env or environment.
Model calls may consume quota.

Optional environment settings: QUERY_REWRITE_MODE=off (default),
QUERY_REWRITE_MODEL=openai/gpt-oss-20b, QUERY_REWRITE_TIMEOUT_SECONDS=5,
QUERY_REWRITE_MAX_OUTPUT_TOKENS=512. Smoke script explicitly overrides mode.
No server settings modified by installer.

## Testing and next step

13 simulated-chain unit cases passed in development environment. One LCEL
prompt/composition test is skipped there because LangChain is absent. With
compatible LangChain installed, it should execute without network access.
Actual Groq invocation, installed version compatibility and runtime RAG
integration remain to be verified on the developer's Windows system.

Phase 39.3: inject optional rewriter into RAG resources and pipeline, preserve
original question and exact effective retrieval query in traces, isolate cache
identities and prompt versions as appropriate, update per-stage diagnostics,
token telemetry and offline experiment controls. Do not change current
baseline until comparative evaluation shows acceptable results.

References:
- https://console.groq.com/docs/structured-outputs
- https://reference.langchain.com/python/langchain-groq/chat_models/ChatGroq/http_async_client
