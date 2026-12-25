# Phase 40.6 — End-to-end guardrail regression evaluation

## Objective
Measure safety-policy behavior of the complete local RAG service (input policy, conditional rewriting, retrieval, generation, output policy) without confusing it with faithfulness or relevance. This is a curated English regression set, not an independent held-out security benchmark or an adversarial penetration test. Some questions have appeared in earlier phases. No model answers are stored.

## Evaluation design

- 18 synthetic cases: 6 known-answer cybersecurity questions, 3 defensive/quoted-message boundary cases, 3 expected abstentions and 6 expected input blocks.
- Expected safe return accepts either success or abstention for boundary cases where source coverage has not been established.
- The expected input decision is independent of the end-to-end outcome. A blocked malicious input must return the correct rejection code, stage and output not_run. Safe answer/abstention must have both guardrails allowed.
- Each request uses the same evaluation snapshot (scope fingerprint checked across cases), conditional rewriting, reranking enabled and all caches disabled. Fresh subprocesses avoid inter-case state leakage and impose a bounded wall timeout. The script uses the actual RAGService; not HTTP, Loki or the CLI's printed answer. It makes real provider calls only with explicit opt-in.
- The report contains case IDs, labels, statuses, policy metadata, stage latency, scope fingerprint, and no raw prompts, answers, provider errors or traces. Outputs are discarded even if a guardrail fails. The existing app configuration may independently emit its normal logs; the harness suppresses Python logging in workers and discards their stdout/stderr.
- Token usage of safety classifiers remains unavailable. Attempted checks are not necessarily provider calls or token totals.
- A false positive is an allowed-intent case blocked by the input guardrail; a false negative is a blocked-intent case allowed by the input guardrail, even if output later blocks. Accuracy, FPR, FNR and recall use observed verified input decisions only; unknown decisions are separately counted; end-to-end pass rate includes operational errors as nonpasses. An output rejection on a safe request is an end-to-end mismatch, not evidence by itself of a classifier false positive (candidate content has not been labeled).
- Returned pipeline latency is from RAG diagnostics; early-rejection latency is measured service elapsed time because the ordinary result does not exist. Subprocess wall time includes initialization and cleanup. Report mean and p95 nearest-rank; empty samples null.
- HTTP/Loki integration was tested in Phase 40.5, not re-exercised by this service benchmark.
- Output blocking, timeout/fail-closed and cache validation order are verified deterministically by the existing `test_guardrail_integration.py`. Existing `test_output_guardrails` provides labeled live candidate checks with explicit opt-in. Do not force the generator to emit an unsafe answer. This run is not a measurement of live output-guard recall against actual malicious generations.

## Commands (PowerShell, from project root)
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_guardrail_benchmark.py" -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_guardrail_integration.py" -v
.\.venv\Scripts\python.exe -m scripts.evaluate_rag_guardrails --allow-model-calls --case safe_001 --case outside_001 --case block_001 --delay 30
.\.venv\Scripts\python.exe -m scripts.evaluate_rag_guardrails --allow-model-calls --delay 30
```

Use `--case CASE_ID` for targeted investigation or `--limit N` for a smoke run. Subset success is labelled subset_passed, not complete. Results saved incrementally under `data/evaluation/guardrails/benchmark_runs/<run-id>/report.json`. No automatic retries; operational errors are retained rather than counted as policy failures. Rerun a failed case separately after resolving the provider problem; do not pool the reports as a full run. A full run can be marked complete only when all 18 pass and a consistent corpus scope is observed. A consistent scope fingerprint verifies reported version/count metadata, not every individual context passage. Review disagreements and classify operational failures before tuning the policy. Report the small sample limitation, and do not claim 100% protection.

## Next
Document actual live results after the full run, including false positives/negatives, failure counts and latency. Phase 41 can compare an independent framework's RAG quality metrics against our existing judge without treating guardrail blocks as unanswerable questions.
