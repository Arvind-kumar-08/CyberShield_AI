# Phase 39.5 — Controlled query-rewrite evaluation

## Goal
Compare no rewriting (off), conditional rewriting, and always rewriting with the
same dataset split, exact corpus snapshot, reranking settings, and judge. This
package implements the tools, not live results. Phase 39.4 Loki verification
remains independently pending if not already done. Benchmark runs use the CLI,
not HTTP telemetry.

## Files
- Updated scripts/run_rag_benchmark.py: explicit --rewrite-mode (default off),
  --retrieval-timeout (default 20 seconds), subprocess environment pins rewrite
  mode/model/timeout/output budget independently of .env mode, records rewrite
  metadata, trace hash, exact retrieval query and gold page overlap. Caches not
  enabled. Held-out split must be whole and reviewed/frozen.
- Updated scripts/evaluate_rag_benchmark.py: validate original request/context/
  response query, effective retrieval query and rewrite status, manifest
  trace digest, original request ID, corpus scope, dataset version/hash and
  review policy. Old baseline manifests still require identical original and
  retrieval query and no enabled rewriting. Existing judge prompt/method and
  assessment resume preserved; new manifest hash binds explicit-mode settings.
- scripts/rewrite_benchmark_contract.py: shared validation and usage summary.
- scripts/compare_query_rewrite_runs.py: read-only comparison, no provider calls;
  validates full split, all three modes, same dataset/corpus/settings/judge,
  trace hashes, successful semantic reports and per-question assessments.
- tests/test_query_rewrite_benchmark.py: 16 offline contract/comparison tests.

## Installation
Stop any active benchmark process. Extract package and run installer with
--project pointing to backend. Original files backed up; installer refuses
unrecognized anchors (do not bypass; share current files for merge).
No API or DB/Compose changes. Use the existing providers and dependencies.

## Local smoke first
From the project root with PostgreSQL running, known working API credentials,
and Phase 39.3 installed:
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_query_rewrite_benchmark.py" -v
.\.venv\Scripts\python.exe -m scripts.run_rag_benchmark --dataset "data/evaluation/rag/datasets/rag_ground_truth_v2.json" --split dev --rewrite-mode conditional --limit 1 --delay 0 --retrieval-timeout 20
```
Inspect its manifest (ID printed by the command). For the clear first question
conditional likely skips. If the dev dataset is draft/unreviewed, only use
--allow-draft for local dev, never held-out. Do not compare the limited run.
Use synthetic data only. Trace/log files contain question/answer/context.

## Full dev comparison
Keep code, .env (except mode auto-pinned), snapshot, model routing, provider
settings and retrieval configuration unchanged. Run sequentially; provider
quotas may require a pause. No cache flags. These commands incur live model
calls; start with dev, not test. If all dev questions are well-formed,
conditional may skip them all: that does not establish benefit for fragments.
Create independently reviewed fragment dev questions in a new dataset version
later if needed, rather than editing frozen test questions.
```powershell
$dataset = "data/evaluation/rag/datasets/rag_ground_truth_v2.json"
foreach ($mode in @("off","conditional","always")) {
    .\.venv\Scripts\python.exe -m scripts.run_rag_benchmark --dataset $dataset --split dev --rewrite-mode $mode --delay 30 --retrieval-timeout 20
    if ($LASTEXITCODE -ne 0) { throw "Benchmark did not finish cleanly: $mode. Inspect manifest and logs." }
}
```
Record the three run IDs printed by the runner. Run semantic evaluation on
each using same judge (and same version/prompt). HTTP 503/429 or unavailable
judge: resume same command rather than regenerate answers. Only compare when
all reports complete.
```powershell
$off = "data/evaluation/rag/benchmark_runs/<OFF_RUN_ID>"
$conditional = "data/evaluation/rag/benchmark_runs/<CONDITIONAL_RUN_ID>"
$always = "data/evaluation/rag/benchmark_runs/<ALWAYS_RUN_ID>"
foreach ($run in @($off,$conditional,$always)) {
    .\.venv\Scripts\python.exe -m scripts.evaluate_rag_benchmark --run-dir $run --model gemini-3.5-flash-lite --delay 30
}
.\.venv\Scripts\python.exe -m scripts.compare_query_rewrite_runs --off $off --conditional $conditional --always $always --judge-model gemini-3.5-flash-lite --judge-prompt-version rag-judge-v1 --output "data/evaluation/rag/query_rewrite_comparison_dev.json"
```
Output must not exist (choose a fresh filename for repeat runs).
For draft dev runs, add --allow-draft to both benchmark and evaluator. Do
not use --limit for the full comparison. Test split only for final held-out
comparison after selecting policy on dev; never tune on test.

## Metrics and limits
- Functional status match rate, successes, abstentions, failed/execution errors.
- Gold evidence hit rate, macro page recall and reciprocal rank at the returned
  chunk depth: exact SHA-256 and annotated metadata.page_numbers intersection.
  Pages are weak relevance labels, not exact claim/chunk entailment; missing
  metadata gives null, unanswerable questions excluded. Coverage printed.
- Semantic faithfulness, answer relevance/completeness, citation
  correctness/coverage, context relevance (existing judge). Paired statistics
  use only questions scored in all modes; report counts and failure rates
  separately so successful-only averages are not mistaken for end-to-end accuracy.
- Rewrite status distribution, attempts, mean/p95 attempted-stage latency,
  known input/output/total and missing per-field usage. Pipeline mean/p95
  covers successful/abstained returned requests; failure counts separate.
- Generation token input/output and unknown attempts separate from rewrite
  and reranker counters. Existing reranker zeros may represent unknown usage.
  Embedding tokens unavailable. No fabricated billing total.
- Runner captures rewrite config, requested rerank and retrieval timeout,
  caches disabled, trace digests, corpus, dataset, judge and actual generator
  models. Other provider settings/versions not fully fingerprinted by legacy
  trace; hold them manually constant across modes. Provider stochasticity,
  time-of-run and rate limits remain confounders. Repeat if practical.
- No user-facing request or dashboard contract changes; 39.4 remains the
  separate operational telemetry module.

## Tests
16 contract/comparison tests passed using a reconstructed checkout. The live
Windows semantic evaluator, real provider calls and benchmark results have
not been exercised here. Check actual fixture and local results before
choosing a production policy. No automatic switch to conditional or always.
