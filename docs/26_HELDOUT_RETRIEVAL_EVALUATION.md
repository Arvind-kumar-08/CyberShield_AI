# Phase 26 — Held-out Retrieval Evaluation

**Project:** CyberShield AI  
**Date:** 15 December 2026  
**Status:** Evaluation completed; production integration pending

## 1. Objective

Validate the retrieval configuration selected during development on questions that were not used for tuning. The system retrieves evidence for cybersecurity awareness answers; this phase measures evidence retrieval, not the quality of generated answers.

The preceding development evaluation compared six configurations. Dense Top-10 retrieval followed by GPT-OSS-20B listwise reranking to Top-5 achieved the highest development nDCG@5 (0.8967). Phase 26 freezes that selection and compares it with direct dense Top-5 retrieval on the held-out questions.

## 2. Experimental setup

| Parameter | Value |
|---|---|
| Knowledge base | 171 chunks from two PDFs |
| Development questions | 12 |
| Held-out questions | 8 |
| Embedding model | gemini-embedding-2 |
| Embedding dimensions | 768 |
| Vector database | PostgreSQL + pgvector |
| Reranker | openai/gpt-oss-20b via Groq |
| Reranking approach | Listwise, prompt label listwise-v1 |
| Baseline | Dense Top-5 |
| Selected configuration | Dense Top-10 → LLM rerank → Top-5 |
| Evaluation rows | 16 (8 questions × 2 configurations) |

The two strategies use the same test questions, corpus and initial dense ranking. The baseline takes its first five entries; the reranker receives the first ten and returns the best five. Relevance grades are used only to score the outputs, not as model inputs.

## 3. Pipeline

```mermaid
flowchart TD
    A[Held-out questions] --> B[Gemini query embedding]
    B --> C[pgvector dense retrieval: Top 10]
    C --> D[Baseline: first 5]
    C --> E[GPT-OSS listwise reranking]
    E --> F[Select Top 5]
    D --> G[Compare against relevance labels]
    F --> G
    G --> H[Aggregate metrics and paired comparison]
```

No answer generation, Redis response caching, or WebSocket streaming is evaluated in this phase.

## 4. Technical concepts — study notes

### 4.1 Development vs test set / held-out evaluation

A development set is used to compare strategies, choose hyperparameters and debug behavior. A held-out test set is reserved for evaluating a frozen choice. Unlike model training, this project tunes an application retrieval pipeline around pretrained models.

Example: choose candidate depth 10 using the 12 development queries; then evaluate that same choice on the 8 test queries. Do not choose another depth using those test scores and still call them an independent final test.

**Data leakage:** test information influences the selected configuration or reaches the model as answer labels. This produces overly optimistic results. Keep qrels out of the reranker prompt, keep test and development IDs disjoint, and avoid repeated tuning on the test set.

**Generalization:** performance on unseen questions. This benchmark tests new queries over the same small corpus, not new documents, topics or languages.

### 4.2 Hyperparameter freezing

A hyperparameter is an externally chosen setting, such as candidate depth, final context depth, retrieval weights, model or prompt. Freezing these decisions before the test prevents moving the goalposts. A new configuration needs a new independent test set if it is chosen based on existing held-out results.

### 4.3 Dense retrieval and candidate recall

Dense retrieval represents queries and chunks as numerical vectors and ranks them by similarity. The same embedding model and compatible query/document input formats must be used. The database returns candidates; no downstream reranker can recover evidence outside its candidate pool.

Candidate recall = number of relevant chunks in candidate pool / total known relevant chunks.

Example: if 4 of 6 known relevant chunks are in the first 10 results, candidate recall is 4/6 = 0.667. If the final five include three of those, final recall is 3/6 = 0.5.

### 4.4 Listwise LLM reranking

The LLM sees a query and a list of candidate passages together. It orders candidate IDs by relevance. The final context consists of the first five IDs in that order.

- Pointwise: score each passage independently.
- Pairwise: compare passages in pairs.
- Listwise: rank several passages together.

Listwise ranking can consider context across candidates, but it incurs token cost, latency, possible position bias, and invalid structured responses. The reranker should return a valid permutation of the candidate IDs, not invented IDs. A JSON schema constrains response shape; application-level permutation checks are still required.

### 4.5 Relevance labels (qrels) and graded relevance

A qrel associates a question ID with chunk IDs and relevance grades. The grading scheme in this project uses 0 (not relevant), 1 (supporting/partially relevant) and 2 (directly relevant). Unjudged chunks are not proven irrelevant; treating them as non-relevant for scoring can undercount useful evidence.

Binary metrics count known chunks with positive grades as relevant. Graded metrics such as nDCG give higher weight to highly relevant evidence. Labels were AI-assisted rather than independently human-validated, so annotation bias remains a limitation.

### 4.6 Precision@K

Precision@K = relevant results among the first K / K.

Example: grades [2, 0, 1, 2, 0] at K=5 contain three relevant results, giving precision = 3/5 = 0.60.

High precision means the context has less irrelevant material, although it does not guarantee that all necessary evidence was found.

### 4.7 Recall@K

Recall@K = relevant results among the first K / total known relevant chunks.

If the same question has six known relevant chunks, three relevant retrieved chunks yield recall = 3/6 = 0.50. Recall can be low even when precision is high if a question has many relevant chunks.

### 4.8 MRR@K (Mean Reciprocal Rank)

Reciprocal rank = 1 / rank of the first relevant result, or 0 when none is present within K. MRR is the mean across queries.

Example: first relevant ranks [1, 2, no hit] give reciprocal ranks [1, 0.5, 0] and MRR = 0.50.

MRR = 1 means every evaluated query had a relevant result at rank one. It does not mean all returned chunks were relevant.

### 4.9 DCG, IDCG and nDCG@K

Discounted Cumulative Gain rewards highly relevant results at early positions. With exponential gain:

```text
DCG@K  = sum((2^grade_i - 1) / log2(i + 1)), i = 1..K
IDCG@K = DCG of the ideal relevance-sorted ranking
nDCG@K = DCG@K / IDCG@K
```

For a ranking with grades [2, 0, 1] and ideal grades [2, 1, 0]:

- DCG@3 = 3/1 + 0/log2(3) + 1/2 = 3.5.
- IDCG@3 = 3 + 1/log2(3) ≈ 3.6309.
- nDCG@3 ≈ 0.964.

A perfect ranking has nDCG 1 when ideal gain is nonzero. Across queries, report the arithmetic mean of per-query nDCG.

### 4.10 Hit Rate and Direct Hit Rate

Hit Rate@K measures the proportion of queries with at least one relevant result in the first K. Direct Hit Rate@K measures the proportion with at least one directly relevant (grade 2) result. These metrics do not measure the ordering of all results or the completeness of evidence.

### 4.11 Paired comparison and ablation

A paired comparison measures both configurations on each same test question. Compute the change in nDCG for question q as nDCG_reranked(q) − nDCG_baseline(q). Aggregate differences and count improved, degraded, unchanged cases.

An ablation removes or changes a pipeline component to measure its contribution. This comparison changes both reranking and accessible candidate depth (5 vs 10); it assesses the two complete strategies, not the isolated causal effect of reranking alone. To isolate reranking, use the same Top-10 candidate pool and compare its original first five against its reranked first five. The results here should not be described as proving a statistical causal effect.

### 4.12 Latency, median and P95

Mean latency = sum of latency measurements / number of measurements.

Median (P50) is the middle of sorted measurements (or average of the middle two for even sample size). P95 estimates the upper tail: roughly 95% of measurements are at or below it. The evaluator uses inclusive percentile interpolation. With only eight samples, P95 is unstable and should not be treated as a production SLA.

The measured API latency excludes the preceding embedding and database retrieval stages. It can include SDK retries and other waiting inside reranking. End-to-end chatbot latency will also include answer generation and networking.

### 4.13 Token consumption and estimated cost

Input and output tokens measure model work and may affect quotas and price. The evaluator uses a configured estimate:

```text
estimated_cost_usd = input_tokens / 1,000,000 × 0.17
                   + output_tokens / 1,000,000 × 0.36
```

These are the benchmark's configured rates, not verified current prices or a billing statement. Failed requests and provider-side accounting may not be fully captured.

### 4.14 Checkpointing, resumability and atomic writes

A checkpoint is a durable record of completed work. Each successful evaluation is written with a unique experiment:question_id key. A restarted script skips completed keys, so a rate limit or process interruption does not discard previous work.

The existing JSON helper writes to a temporary file, then replaces the checkpoint file. This reduces the chance of leaving a partially written checkpoint during ordinary interruption. It is not a multi-writer transaction; do not run two evaluators against the same checkpoint simultaneously.

### 4.15 SHA-256 fingerprints and reproducibility

A fingerprint hashes the selected input JSON files, configuration, and specified Python source files to detect changes before reusing a checkpoint. If the fingerprint differs, the script refuses to resume and mix inconsistent results.

A hash detects differences in the hashed inputs; it does not guarantee deterministic model outputs or capture all transitive dependencies, provider-side model updates, environment changes or database index changes. Freeze dependency versions and log exact model and pipeline versions for a more reproducible experiment.

### 4.16 Structured output and permutation validation

For a candidate list [A, B, C], [B, A, C] is valid, whereas [A, A, C], [A, B] and [A, B, X] are invalid. Check list length, uniqueness, ID membership, and exact agreement between the first K ranked IDs and the selected context. Fail explicitly if an evaluation cannot produce a valid ranking; do not silently substitute the baseline and call it an LLM result.

### 4.17 HTTP 429 and fault tolerance

HTTP 429 signals provider throttling. The evaluator prints Retry-After and available request/token headers, saves completed results and exits. Resume after the indicated delay. Do not assume a short token reset means all quotas are reset. Production code should use bounded retry, backoff, jitter, timeouts and a marked fallback path. Evaluation and production fallback behavior must remain distinguishable.

## 5. Actual results

Source: the uploaded held-out JSON report and the earlier development reranking report in this conversation.

| Metric | Dense baseline | Dense Top-10 + GPT-OSS Top-5 | Absolute change |
|---|---:|---:|---:|
| nDCG@5 | 0.712179 | 0.860389 | +0.148211 |
| Precision@5 | 0.500000 | 0.575000 | +0.075000 |
| Recall@5 | 0.516288 | 0.577652 | +0.061364 |
| MRR@5 | 0.906250 | 1.000000 | +0.093750 |
| Hit Rate@5 | 1.000000 | 1.000000 | 0 |
| Direct Hit Rate@5 | 1.000000 | 1.000000 | 0 |
| Candidate Recall | 0.516288 (Top-5) | 0.602652 (Top-10) | +0.086364 |

Relative nDCG gain = (0.8603893279480813 − 0.7121788066428647) / 0.7121788066428647 × 100 = **20.81%**.

This is a relative improvement, not an increase of 20.81 percentage points; the absolute change is approximately 14.82 points on a 0–100 nDCG scale.

### Development vs held-out

| Split | Questions | Dense baseline nDCG@5 | Selected reranking nDCG@5 |
|---|---:|---:|---:|
| Dev | 12 | 0.834560 | 0.896728 |
| Test | 8 | 0.712179 | 0.860389 |

The selected strategy improved mean nDCG on both splits. The test set is small and shares the same corpus, so this is preliminary evidence, not proof of broad production generalization.

### Per-question nDCG comparison

| Question ID | Baseline | Reranking | Delta | Outcome |
|---|---:|---:|---:|---|
| q04 | 1.0000 | 0.9904 | -0.0096 | Degraded |
| q07 | 0.7003 | 0.8473 | +0.1470 | Improved |
| q08 | 0.8262 | 0.8262 | 0.0000 | Unchanged |
| q11 | 0.6886 | 0.8869 | +0.1983 | Improved |
| q12 | 0.7715 | 0.8119 | +0.0405 | Improved |
| q15 | 0.7262 | 0.8790 | +0.1527 | Improved |
| q16 | 0.6288 | 0.8152 | +0.1864 | Improved |
| q20 | 0.3558 | 0.8262 | +0.4704 | Improved |

Improved: 6; degraded: 1; unchanged: 1. The strongest observed improvement is q20. It illustrates why ranking matters: a relevant result can be present in both sets yet appear much earlier after reranking.

### Reranking latency and token usage

| Measure | Result |
|---|---:|
| Successful reranking evaluations | 8 |
| Mean | 14.293 s |
| Median | 17.582 s |
| P95 | 29.852 s |
| Input tokens | 21,930 |
| Output tokens | 1,252 |
| Estimated total cost | USD 0.00417882 |
| Estimated cost per reranked query | USD 0.00052235 |

## 6. Implementation map

- `scripts/evaluate_retrieval.py`: build the dense candidate report for the test split.
- `scripts/evaluate_llm_reranking.py`: reusable JSON operations, metric aggregation, candidate evaluation and rate-limit diagnostics.
- `scripts/evaluate_heldout.py`: load reviewed test questions, validate candidate reports, fingerprint inputs, resume checkpoints, calculate paired results.
- `app/services/retrieval/groq_reranker.py`: listwise ranking and validation.
- `data/evaluation/retrieval/questions.json`: reviewed question and relevance labels.
- `data/evaluation/retrieval/corpus_review.json`: chunk corpus.

Run from the project root on Windows CMD:

```cmd
.venv\Scripts\python.exe -m scripts.evaluate_retrieval --split test --top-k 10 --candidate-k 20
.venv\Scripts\python.exe -m scripts.evaluate_heldout
```

Use `--report` to pass the actual test candidate report path if it differs from the default. Resume using the same command and unchanged inputs after a failure. Development checkpoint files are separate and should remain untouched.

Outputs under `data/evaluation/retrieval/heldout/`:

- `heldout_checkpoint.json`
- `heldout_report.json`
- `heldout_summary.csv`
- `heldout_question_comparison.csv`

## 7. Decision and next phase

Retain Dense Top-10 + GPT-OSS-20B Top-5 as the provisional quality-oriented retrieval configuration. Keep direct dense Top-5 as the lower-latency fallback and allow reranking to be configurable. Do not use this held-out set for additional tuning.

The measured reranking latency is substantial for a real-time chatbot. Phase 27 should introduce a retrieval orchestrator with dependency injection, timeout budgets, bounded concurrency, explicit fallback metadata, structured diagnostics, and focused unit tests. Redis caching, context assembly, citation-aware generation, streaming and admin monitoring follow in later phases.

## 8. Limitations and future evaluation

- Only two source documents and eight held-out questions; test results may not generalize across larger or changing corpora.
- Relevance labels are AI-assisted and lack independent human validation.
- Corpus recall depends on the completeness of relevance annotations.
- The development run changed the reranker recovery schema mid-benchmark, so its comparison is exploratory.
- The held-out benchmark is a point estimate, not a statistically powered comparison.
- The selected and baseline strategies differ in candidate depth as well as reranking.
- API costs are estimates, and reranking latency may include retries.
- Retrieval metrics alone do not establish answer correctness, faithfulness, citation validity, safety, abstention quality or end-to-end latency.

## 9. Revision checklist

- [ ] Explain why a held-out test set must not be used for tuning.
- [ ] Explain dense retrieval versus listwise reranking.
- [ ] Calculate precision, recall, MRR and nDCG with a small example.
- [ ] Explain candidate recall and why a reranker cannot recover missing candidates.
- [ ] Explain relative improvement versus absolute change.
- [ ] Interpret mean, median and P95 latency.
- [ ] Describe checkpointing, atomic replacement, fingerprinting and structured output validation.
- [ ] Explain why a high nDCG does not guarantee a faithful generated answer.
