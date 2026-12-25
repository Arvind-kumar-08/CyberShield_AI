# CyberShield AI — Phase 39.5–39.6: Query Rewriting Evaluation
Date: 24 December 2026 (IST)

## Status and scope

The structured and conversational development comparisons are complete on the user's Windows machine, as verified by the supplied comparison outputs. Phase 39.2 standalone rewriting (14 user-reported tests passed), 39.3 pipeline integration (live CLI smoke passed) and 39.4 observability implementation precede this report. Live Loki verification for rewrite-specific observability is still pending. This report supplements the Phase 39 implementation documentation; it does not modify the source repository.

## Concepts and system architecture

- Query rewriting reformulates a search query to help retrieval, not to answer the question. The original question remains the basis for context assembly and answer generation.
- LangChain encapsulates the rewrite prompt/model call. The rewriter can retain the input, reformulate it, or fall back to the original on invalid output or failure.
- Off mode disables rewriting. Conditional mode uses a lightweight heuristic to bypass well-formed questions; always mode attempts the model for every question. An attempt does not imply an actual rewrite.
- Preserve protected terms (numbers, acronyms, quoted text, negation); format checks alone do not prove semantic equivalence. The heuristic is not a security control or multi-turn history resolver.
- Controlled ablation: compare the same questions, corpus, reranking, timeouts and judge; disable all three caches to prevent cache reuse from distorting measured work.
- End-to-end evaluation is separate from generation. Captured traces are scored with a judge; abstentions are tracked separately and excluded from answer-quality metrics.
- Faithfulness measures support for claims in context; completeness measures expected fact coverage; relevance measures whether the response addresses the question; citation correctness and coverage measure support by cited passages and coverage of claims. Context relevance measures useful passages. These scores are model-based estimates.
- Page evidence hit rate measures whether any expected source page is returned; page recall measures coverage of expected pages. MRR averages reciprocal rank of the first matching evidence passage. These are page-level proxies, not exhaustive chunk-level relevance judgments.
- Report comparison verifies dataset hash, corpus scope, pipeline settings, trace digests, judge configuration, complete assessment status and per-question alignment. Paired semantic scores use the same six answerable questions in each experiment.

## Experiment settings

- Two PDFs, 171 chunks (139 + 32), evaluation snapshot; this does not include all later uploaded documents.
- Structured dataset: rag_ground_truth_v1.json, draft, 8 dev questions (6 answerable, 2 unanswerable). SHA256: 11aab038d93b90a3c289bd3d4ba715d2fa071e10f87848fcfa5ea8e3baee1678.
- Conversational dataset: rag_rewrite_conversational_dev_v1.json, draft, eight paraphrases of those questions, retaining reference facts/evidence. SHA256: 9cba88dc3cccc599800176a09c90b007f023dd7c878a02afb6b758a6bb8bfb50.
- Generator: openai/gpt-oss-120b for all returned runs. Rewriter: openai/gpt-oss-20b, rewrite-v1, 5-second timeout, 512 max output tokens.
- Judge: gemini-3.5-flash-lite, rag-judge-v1, temperature 0, semantic-evaluator-v1.
- Reranking on, 10-second rerank timeout, 20-second retrieval timeout, 180-second question timeout, 30-second delay between questions; embedding/retrieval/answer caches disabled.
- Frozen V2 test dataset (six questions) is separate and was not used for this tuning experiment.

| Mode | Structured run ID | Conversational run ID |
|---|---|---|
| off | 20261224_173019_0457683c | 20261224_175754_66759b4a |
| conditional | 20261224_173452_4fbd6ade | 20261224_180235_74cb33d0 |
| always | 20261224_173935_ea3e59af | 20261224_180730_0864abfb |

## Results

All six runs achieved 8/8 expected statuses, six answers, two correct abstentions, zero execution errors and complete semantic assessment for all six answerable questions. Across conditions: 48 requests, 36 semantically scored answer instances, 12 correct abstention instances (not 48 unique questions). Two comparison reports passed the validation checks. One conditional structured evaluation initially had two pending abstention records; resumption completed them without changing the original traces.

### Structured queries

| Metric | Off | Conditional | Always |
|---|---:|---:|---:|
| Faithfulness | 1 | 1 | 1 |
| Relevance | 1 | 1 | 1 |
| Completeness | 1 | 1 | 1 |
| Citation correctness | 1 | 1 | 1 |
| Citation coverage | 1 | 1 | 1 |
| Context relevance | .8000 | .8000 | .7333 |
| Page evidence hit rate / recall | 1 / 1 | 1 / 1 | 1 / 1 |
| MRR | 1 | 1 | 1 |
| Mean pipeline ms | 3188.860 | 3029.249 | 3978.940 |
| P95 pipeline ms | 3710.657 | 4292.944 | 5058.720 |
| Rewrite attempts / actual rewrites | 0 / 0 | 0 / 0 | 8 / 2 |
| Rewrite tokens | 0 | 0 | 3148 |
| Reported RAG text tokens | 42342 | 42165 | 47649 |

Conditional skipped all eight clear questions; always kept six, rewrote two. Always had 24.78% higher observed mean latency and lower context relevance by 6.67 percentage points without improved semantic scores.

### Conversational queries

| Metric | Off | Conditional | Always |
|---|---:|---:|---:|
| Faithfulness | .9484 | 1 | .9722 |
| Relevance | 1 | 1 | 1 |
| Completeness | .9583 | 1 | 1 |
| Citation correctness | 1 | 1 | 1 |
| Citation coverage | .8651 | .9667 | .9722 |
| Context relevance | .8333 | .8333 | .7333 |
| Page evidence hit rate / recall | 1 / 1 | 1 / 1 | 1 / 1 |
| MRR | 1 | .8333 | .8056 |
| Mean pipeline ms | 4764.361 | 4394.531 | 4581.891 |
| P95 pipeline ms | 6443.260 | 5930.851 | 8193.629 |
| Rewrite attempts / actual rewrites | 0 / 0 | 8 / 4 | 8 / 4 |
| Mean rewrite attempt ms | N/A | 1174.102 | 1127.482 |
| Rewrite tokens | 0 | 3187 | 3154 |
| Reported RAG text tokens | 39356 | 48714 | 49158 |

Conditional versus off: +5.16 percentage points in faithfulness, +4.17 in completeness, +10.16 in citation coverage. Context relevance unchanged; MRR decreased. Both rewriting modes consumed more text tokens than off for conversational queries. Reported RAG text totals sum generation input/output, reranker input/output and rewrite tokens; exclude embedding usage and offline judge usage. Legacy reranker zeros may conceal missing usage; totals are not full billing.

## Decision and limitations

Recommend conditional as the next default, based on observed quality and avoidance of needless calls on structured queries. This is a provisional engineering choice; no claim of causal latency improvement, universal faithfulness or better ranking. Small paired development set; paraphrases are not independent examples, not a new held-out test. Draft reference facts, one run per condition, limited source corpus, stochastic provider/judge outputs and incomplete fingerprinting of generation/provider settings constrain interpretation. P95 with eight observations is essentially the maximum under the implemented nearest-rank estimator. A 100% status score is not a 100% factual accuracy guarantee. No tests of multi-turn coreference, multilingual robustness, adversarial safety or production load were performed here.

## Reproduction and configuration

Use the existing Phase 39.5 package scripts from the project root. For each dataset run three modes with:
```powershell
.\.venv\Scripts\python.exe -m scripts.run_rag_benchmark --dataset $dataset --split dev --allow-draft --rewrite-mode $mode --delay 30 --retrieval-timeout 20
.\.venv\Scripts\python.exe -m scripts.evaluate_rag_benchmark --run-dir $run --model gemini-3.5-flash-lite --allow-draft --delay 30
```
Resume the same evaluator command if incomplete. Use compare_query_rewrite_runs with --off, --conditional, --always, --judge-model, --judge-prompt-version and a new --output path. Reports:
- data/evaluation/rag/query_rewrite_comparison_dev.json
- data/evaluation/rag/query_rewrite_comparison_conversational_dev.json

Recommended .env configuration (not changed automatically):
```dotenv
QUERY_REWRITE_MODE=conditional
QUERY_REWRITE_MODEL=openai/gpt-oss-20b
QUERY_REWRITE_TIMEOUT_SECONDS=5
QUERY_REWRITE_MAX_OUTPUT_TOKENS=512
```
Remove a stale shell override with `Remove-Item Env:QUERY_REWRITE_MODE -ErrorAction SilentlyContinue`, restart API with its existing .env startup command. Benchmark modes remain explicit; keep caches disabled for controlled evaluations.

## Resume checkpoint — Phase 40

Next: NeMo Guardrails design and compatibility check before installing new dependencies. Add input validation/safety against prompt injection before rewriting and retrieval; treat retrieved documents as untrusted; validate output and cache-hit responses before delivery. Preserve defensive cybersecurity questions, distinguish policy refusals from insufficient evidence and infrastructure errors, and avoid logging sensitive content. Add focused offline and live verification, fail-safe behaviour, latency/token usage reporting and existing admin monitoring integration. Do not replace the working RAG pipeline or add unnecessary observability services. Then perform regression evaluation on reviewed held-out data. Guardrails are not implemented or verified by this report. Live rewrite-specific observability remains an open verification task.
