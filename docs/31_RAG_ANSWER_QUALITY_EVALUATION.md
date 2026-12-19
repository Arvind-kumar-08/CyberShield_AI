# Phase 31 — RAG Answer Quality Evaluation

**Project:** CyberShield AI  
**Checkpoint:** 16 December 2026 (IST)  
**Status:** Development functional benchmark and semantic comparison completed; held-out end-to-end evaluation and human calibration pending.  
**Prerequisite:** Phase 30 — End-to-End RAG Pipeline

## 1. Objective

A RAG pipeline that returns an answer successfully is not necessarily accurate. Phase 31 evaluates the complete retrieval-to-generation workflow, checks whether answers are grounded in retrieved evidence, and measures the quality, latency and token trade-offs of reranking.

Main objectives:

- Capture the exact inputs, evidence, answer and diagnostics for every RAG execution.
- Create a versioned reference dataset containing answerable and unanswerable questions.
- Compare dense retrieval against dense retrieval with LLM reranking.
- Evaluate generated answers offline with a separate LLM judge.
- Preserve provenance and partial progress when external services fail.
- Use held-out evaluation and human review before declaring a production configuration.

## 2. Architecture and models

| Component | Implementation |
|---|---|
| Corpus | 171 staged chunks: CyberSafety.pdf (32), digital-threat-report-2024.pdf (139) |
| Embedding | Gemini Embedding 2, 768 dimensions |
| Vector store | PostgreSQL with pgvector |
| Dense retrieval | Cosine similarity |
| Reranked configuration | Dense top 10 → GPT-OSS-20B reranking → final top 5 |
| Dense-only configuration | Dense retrieval → final top 5 |
| Answer generation | Groq GPT-OSS-120B primary |
| Generation fallback 1 | Groq GPT-OSS-20B |
| Generation fallback 2 | Gemini 3.5 Flash-Lite |
| Context assembly | ContextBuilder; source identifiers S1, S2, etc. |
| Citation validation | Existing CitationValidator (identifier validity, not claim entailment) |
| Evaluation judge | Gemini 3.5 Flash-Lite, prompt version rag-judge-v1 |
| Semantic scoring | Pydantic validation + deterministic Python metric calculator |

All 16 development benchmark outcomes were generated using the primary GPT-OSS-120B model; no generation fallback was needed. Gemini is therefore a distinct model for the present evaluation. If Gemini also generates answers in future runs, record that relationship and consider an independent judge to reduce self-evaluation bias.

```mermaid
flowchart TD
    Q[Question dataset] --> R[Benchmark runner]
    R --> E[Gemini query embedding]
    E --> D[pgvector dense retrieval]
    D --> X{Reranking enabled?}
    X -->|Yes| RR[Groq reranker top 10 to top 5]
    X -->|No| T[Dense top 5]
    RR --> C[ContextBuilder]
    T --> C
    C --> L[LLM orchestrator]
    L --> V[Citation validation]
    V --> TR[Saved evaluation trace]
    TR --> J[Offline Gemini judge]
    Q --> J
    J --> P[Pydantic and input consistency validation]
    P --> M[Metric calculator]
    M --> O[Per-question JSON, CSV and summary]
```

Offline evaluation reads the exact saved traces; it does not repeat embeddings, database retrieval, reranking or answer generation.

## 3. Phase 31.1 — Evaluation tracing

The RAG pipeline gained a trace-producing execution method without changing the normal response contract. The ordinary run() returns a RAGResponse; run_with_trace() executes the same pipeline once and also captures its intermediate state.

Trace schema: rag-trace-v1.

| Trace field | Purpose |
|---|---|
| schema_version / created_at | Version and capture timestamp |
| request | Original query and configuration |
| retrieval | Strategy, chunks, model, ranks and diagnostics |
| context | Exact supplied passages, source mappings and character budget |
| response | Generated answer, status, sources, model, timings and attempts |
| corpus_scope | Document version IDs, source SHA-256 hashes and chunk counts |

Example CLI (Windows CMD), from the repository root:

```cmd
.venv\Scripts\python.exe -m scripts.run_rag --query "How can students protect their privacy on social media?" --save-trace --trace-output "data/evaluation/rag/traces/example.json"
```

Trace paths are explicitly configurable. The benchmark initially failed even though generation succeeded because run_rag.py ignored the requested trace destination and wrote to its default directory. The trace-output handling was corrected inside the async pipeline and the one-question smoke test subsequently completed successfully.

**Why traces matter:** reproducibility, debugging, offline evaluation, provenance, model comparison and observability. A valid citation ID is only a reference to a source; it does not prove that the source supports the claim.

## 4. Phase 31.2 — Reference dataset

Dataset path: data/evaluation/rag/datasets/rag_ground_truth_v1.json  
Dataset version: rag-ground-truth-v1  
Review status: draft (AI-assisted; independent human review pending).

| Split | Answerable | Unanswerable | Total |
|---|---:|---:|---:|
| Development | 6 | 2 | 8 |
| Held-out test | 4 | 2 | 6 |
| Total | 10 | 4 | 14 |

Each question has an ID, split, category, question text, answerability label, reference facts, evidence locations and reviewed flag. Unanswerable questions may have an abstention reason.

Example shape (illustrative, not a replacement for the actual dataset):

```json
{
  "id": "example_001",
  "split": "dev",
  "category": "social_media_safety",
  "question": "How can students protect their privacy on social media?",
  "answerable": true,
  "reference_facts": ["Restrict profile visibility to trusted contacts."],
  "evidence": [{"source": "cyber_safety", "pages": [35, 36]}],
  "reviewed": false
}
```

Development topics: social media privacy, cyberbullying, suspicious emails, cloud security, supply chain risk and incident response playbooks. Negative controls include an out-of-domain astronomy question and an unsupported current statistic.

The held-out end-to-end set must not be used to tune retrieval, prompts or scoring before final evaluation. Earlier retrieval-only held-out evaluation is a separate experiment. Verify any overlap when interpreting independence. Review reference facts against original PDF pages before marking questions reviewed; change the dataset version/hash if content changes. Never mark a draft reviewed solely to bypass an evaluation guard.

## 5. Phase 31.3 — Functional benchmark

scripts/run_rag_benchmark.py invokes the existing RAG CLI for each selected dataset item, captures subprocess logs and traces, enforces a question timeout, and writes a manifest. It validates request and corpus scope consistency and records actual status, expected status, latency, model, token usage and citation counts.

Commands (Windows CMD):

```cmd
.venv\Scripts\python.exe -m scripts.run_rag_benchmark --split dev --allow-draft --limit 1 --delay 0
.venv\Scripts\python.exe -m scripts.run_rag_benchmark --split dev --allow-draft --delay 30
.venv\Scripts\python.exe -m scripts.run_rag_benchmark --split dev --allow-draft --no-rerank --delay 30
```

The two full development runs were completed with the same dataset hash and corpus scope.

| Parameter | With reranking | Without reranking |
|---|---|---|
| Run ID | 20261215_195850_2bab49e8 | 20261215_200336_7fda4466 |
| Attempted questions | 8 | 8 |
| Answered | 6 | 6 |
| Correct abstentions | 2 | 2 |
| Failed / execution errors | 0 / 0 | 0 / 0 |
| Expected status matches | 8/8 | 8/8 |
| Generation fallback | 0 | 0 |
| Mean pipeline latency | 3432.623 ms | 2103.583 ms |
| Maximum pipeline latency | 5499.420 ms | 2743.938 ms |
| Mean retrieval latency | 2283.46 ms | 881.99 ms |
| Mean generation latency | 1147.51 ms | 1220.35 ms |
| Mean subprocess wall time | 8099.35 ms | 6744.96 ms |
| Generation input tokens | 18154 | 17535 |
| Generation output tokens | 1480 | 1582 |
| Reranker input tokens | 21645 | 0 |
| Reranker output tokens | 1159 | 0 |
| Recorded pipeline LLM tokens | 42438 | 19117 |
| Cited source counts (sum across answers) | 18 | 20 |

Expected status matching tests answer/abstention behavior, not correctness of the answer. Pipeline latency is separate from process startup time, benchmark pacing and offline judge latency. Token totals exclude embedding tokens; token counts are not dollar-cost estimates because model prices may differ.

## 6. Phase 31.4 — LLM-as-a-Judge

### 6.1 Evaluation input and output

The judge receives only the question, saved generated answer, expected reference facts and the actual context passages. Facts are assigned stable IDs F1, F2, etc. Passages retain their citation IDs. The judge decomposes substantive statements into claims and returns structured verdicts; it does not invent answers or calculate scores itself.

- Claim verdict: supported, unsupported or contradicted.
- Citation verdict: supported, unsupported or contradicted for each claim–citation pair.
- Reference fact coverage: complete, partial, missing or contradicted.
- Passage relevance: relevant or not relevant.
- Overall answer relevance: relevant, partially relevant or irrelevant.

The system prompt separates instructions from untrusted input content, limits support judgments to supplied context, and asks for short reasons. JSON serialization is helpful for clarity; it is not a guarantee against prompt injection.

### 6.2 Metric formulas

All semantic scores range from 0 to 1. Report percentages only for presentation. A zero denominator gives null / not applicable, not an invented zero or one.

| Metric | Calculation |
|---|---|
| Faithfulness | supported claims / all assessed claims |
| Answer relevance | relevant = 1; partially relevant = 0.5; irrelevant = 0 |
| Answer completeness | sum of fact coverage weights / number of reference facts |
| Citation correctness | supported claim–citation pairs / all assessed claim–citation pairs |
| Citation coverage | claims with at least one citation / all assessed claims |
| Context relevance | relevant context passages / all assessed passages |
| Abstention accuracy | correctly abstained unanswerable questions / all expected unanswerable questions |
| Answerable success rate | success outcomes for answerable questions / all expected answerable questions |

Fact coverage weights: complete = 1, partial = 0.5, missing or contradicted = 0. These are project-specific evaluation conventions, not universally standardized weights.

For a metric with valid question-level scores m1 … mn:

```text
Macro average = (m1 + m2 + ... + mn) / n
```

This assigns equal weight to each evaluated question, rather than pooling all claims across questions (micro averaging).

Example: Four factual claims, three supported, three cited, two of the three claim–citation links supported.

- Faithfulness = 3/4 = 75%.
- Citation coverage = 3/4 = 75%.
- Citation correctness = 2/3 = 66.67%.

Faithfulness measures support by context, not independent real-world truth or recency. Citation coverage is distinct from correctness. A supported statement may be uncited, while a cited statement may not be supported by the cited source.

### 6.3 Implementation

| File | Responsibility |
|---|---|
| app/services/rag/evaluation_schemas.py | RAGEvaluationTrace contract |
| app/services/rag/rag_pipeline.py | Capture an evaluation trace in one execution |
| scripts/run_rag.py | Trace capture and configurable output path |
| scripts/run_rag_benchmark.py | Functional benchmark, manifest, logs and traces |
| app/services/evaluation/judge_schemas.py | Pydantic enums and evaluation contracts |
| app/services/evaluation/metrics.py | Deterministic scoring |
| app/services/evaluation/judge_prompt.py | Versioned judge instructions and JSON data |
| app/services/evaluation/gemini_judge.py | Gemini integration, validation, usage and latency |
| scripts/test_rag_judge.py | Single saved-answer integration smoke test |
| scripts/evaluate_rag_benchmark.py | Resumable batch semantic evaluation |
| tests/test_evaluation_metrics.py | Metric calculation unit tests (nine cases provided; local test output not independently confirmed here) |

### 6.4 Validation layers

1. Structured Gemini JSON response from the JudgeResult schema.
2. Pydantic validation of fields, types and permitted verdicts.
3. Exact reference-fact and context-passage ID coverage; reject missing, duplicate or unknown IDs.
4. Citation ID consistency against source mappings and citations found in the saved answer; reject invented IDs, duplicate citations within a claim and omitted citation IDs.
5. Nonempty claim list for successful answers and exact normalized claim duplicate detection.
6. Deterministic score calculation.

Structural validation does not prove that the judge extracted every factual claim, identified the correct citation-to-claim association, or evaluated evidence accurately. The observed judge sometimes grouped several independent claims together. Human calibration is still necessary.

### 6.5 Single-question verification

The live Gemini judge test succeeded for the reranked social media question. The model reported 7 supported claims, 5/5 covered facts and 5/5 relevant passages, and all six semantic metrics were 1.0. Judge latency was 5060.593 ms; usage was 2707 input and 1617 output tokens (4324 total).

```cmd
.venv\Scripts\python.exe -m scripts.test_rag_judge --trace "data/evaluation/rag/benchmark_runs/20261215_195850_2bab49e8/traces/rag_dev_001.json" --question-id rag_dev_001
```

### 6.6 Batch evaluation and fault tolerance

```cmd
.venv\Scripts\python.exe -m scripts.evaluate_rag_benchmark --run-dir "data/evaluation/rag/benchmark_runs/20261215_195850_2bab49e8" --allow-draft --delay 30
.venv\Scripts\python.exe -m scripts.evaluate_rag_benchmark --run-dir "data/evaluation/rag/benchmark_runs/20261215_200336_7fda4466" --allow-draft --delay 30
```

Key design choices:

- Evaluate saved successful answers only. Abstentions are assessed separately via status; their refusal wording has not been independently judged.
- Validate the manifest hash, dataset hash, scope, question, request IDs and trace hash.
- Store each assessment immediately using a temporary file and atomic replacement.
- Reuse completed assessments on subsequent identical runs; reattempt failed or pending assessments.
- Store outputs by judge model and prompt version to avoid mixing configurations.
- Use pacing (30 seconds between call starts in the development experiment) and bounded SDK retries with exponential backoff and jitter.
- A temporary 503 UNAVAILABLE occurred repeatedly during evaluation. Completed assessments survived, and rerunning finished the remaining items.
- A change was proposed to continue to the next question on transient 5xx failures rather than stop the entire benchmark, while pausing on configuration, authorization or quota errors. Both benchmarks ultimately completed; exact installed retry/stop policy should be verified in the local code before production use.
- Do not automatically substitute a different judge mid-comparison; judge changes require consistent re-evaluation or a separately labeled experiment.
- Atomic checkpointing permits practical resumption, not exactly-once API billing: a crash after an API call but before writing its result can cause a repeated call.

Output layout (inside each benchmark run):

```text
benchmark_runs/<run_id>/
  manifest.json
  logs/
  traces/
  semantic_evaluation/gemini-3.5-flash-lite-rag-judge-v1/
    configuration.json
    evaluation_report.json
    scores.csv
    assessments/
      rag_dev_001.json
      ...
```

The per-question CSV can be opened in Excel. Assessment JSON files preserve verdicts, explanations, raw judge response, usage, duration and the trace hash. Successful re-runs log "resumed" and do not need more judge calls for completed questions.

## 7. Phase 31.4.5 — Completed development semantic comparison

Final reports supplied by the user have status complete for both runs: six semantically evaluated answers, two not applicable abstentions, zero evaluation errors and zero pending items per strategy.

| Metric (macro average) | With reranking | Without reranking | Difference (reranked minus dense) |
|---|---:|---:|---:|
| Faithfulness | 100.00% | 96.67% | +3.33 pp |
| Answer relevance | 100.00% | 100.00% | 0.00 pp |
| Answer completeness | 100.00% | 100.00% | 0.00 pp |
| Citation correctness | 100.00% | 100.00% | 0.00 pp |
| Citation coverage | 94.45% | 96.67% | -2.22 pp |
| Context relevance | 76.67% | 70.00% | +6.67 pp |
| Abstention accuracy | 100.00% (2/2) | 100.00% (2/2) | 0.00 pp |
| Answerable success rate | 100.00% (6/6) | 100.00% (6/6) | 0.00 pp |
| Mean offline judge latency | 11647.048 ms | 14450.842 ms | -2803.794 ms |
| Known judge tokens | 20508 | 20619 | -111 |

Each semantic metric uses six question-level scores in both configurations. Abstentions are not scored zero for answer semantics. Judge token totals are recorded successful evaluations only and should not be treated as total billed tokens including failed attempts or smoke tests.

### 7.1 Quality vs performance

- Dense-only average pipeline latency is approximately 38.7% lower (1.329 seconds less per question).
- Dense-only uses approximately 55.0% fewer recorded pipeline LLM tokens; reranking consumes about 2.22 times as many recorded pipeline LLM tokens.
- Reranking improved observed faithfulness and context relevance, while dense-only had slightly better citation coverage.
- Answer relevance, completeness, citation correctness and abstention accuracy tied in this experiment.
- Offline judge latency is not user-facing inference latency.

**Provisional decision:** Keep reranking as the quality-first configuration and dense retrieval as a latency/reliability fallback until held-out evidence supports a permanent decision. Adaptive reranking based on measured query difficulty or retrieval confidence is a possible later experiment, not an implemented feature. Do not tune thresholds on the held-out set.

The result is descriptive, not statistically conclusive. No formal significance test or confidence interval is claimed. The final aggregates were supplied by the user; final per-question CSVs and full assessments were not independently inspected for paired error analysis here.

## 8. Phase 31.5 — Held-out end-to-end evaluation (pending)

1. Print and inspect the six held-out questions and their references:

```cmd
.venv\Scripts\python.exe -c "import json; d=json.load(open('data/evaluation/rag/datasets/rag_ground_truth_v1.json', encoding='utf-8')); print(json.dumps([q for q in d['questions'] if q['split']=='test'], indent=2, ensure_ascii=True))"
```

2. Independently verify reference facts and evidence pages against the source PDFs, including why unsupported questions cannot be answered by this corpus.
3. Freeze the resulting reviewed dataset and corpus snapshot. Record dataset hash/version, models, prompt versions, candidate counts, final top k, timeout and scoring configuration. Do not alter a dataset used by existing benchmark manifests; retain that exact draft version for reproducibility.
4. Run the reviewed test split with and without reranking. Do not pass --allow-draft for held-out evaluation.
5. Evaluate the saved traces with the same judge configuration and compare paired questions, their actual evidence, macro scores, abstention behavior, latency and token usage.
6. Human-review a sample of supported/unsupported claims and citation links, including grouped claims and uncertain cases. Compare human labels with the judge; consider inter-rater agreement and judge calibration.
7. Choose a final strategy or collect a larger evaluation set. Avoid repeatedly tuning to the same held-out questions. A new experiment may require a new untouched test set.

Example commands after review and compatible local dataset configuration:

```cmd
.venv\Scripts\python.exe -m scripts.run_rag_benchmark --split test --delay 30
.venv\Scripts\python.exe -m scripts.run_rag_benchmark --split test --no-rerank --delay 30
```

Use the actual newly generated run directories in evaluate_rag_benchmark.py --run-dir. If the dataset is saved under a new filename, explicitly pass the corresponding --dataset path to the benchmark. Review flags must reflect actual review. No held-out end-to-end results are reported yet.

## 9. Technical concept glossary

| Concept | Explanation and application |
|---|---|
| Ground truth | Reference facts and answerability labels used as expected outcomes; quality depends on human review. |
| Development set | Questions used for comparing and iterating on configurations. |
| Held-out set | Unseen questions used to estimate generalization after freezing decisions. |
| Data leakage | Test knowledge influencing configuration selection, making reported results overly optimistic. |
| Negative control | A deliberately unsupported question to test safe abstention. |
| End-to-end benchmark | Tests retrieval, context, generation and citations together, not retrieval alone. |
| Evaluation trace | Captured intermediate and final data for auditing and offline evaluation. |
| LLM-as-a-Judge | A separate model classifies semantic quality from a controlled evidence package. |
| Atomic claim decomposition | Splitting statements into individually verifiable propositions. |
| Textual entailment | Whether evidence logically supports a claim; insufficient evidence differs from contradiction. |
| Faithfulness / groundedness | Degree of support from the supplied context, distinct from real-world truth. |
| Reference-based evaluation | Comparison of answer content with expected facts. |
| Reference-free evaluation | Assessment using question, answer and context without requiring a full reference answer. |
| Citation correctness and coverage | Support of claim–citation links versus presence of citations on claims. |
| Abstention | Not answering when the required evidence is unavailable. |
| Structured output | JSON constrained by a schema, with application-side validation. |
| Pydantic validation | Type, required-field and enum checking; semantic consistency requires extra checks. |
| Deterministic scoring | Python computes scores from judgment labels; repeated model judgments may still vary. |
| Macro vs micro averaging | Equal weight per question versus pooled counts across all units. |
| Null-aware scoring | Omit undefined measures rather than treating them as zero or perfect. |
| Paired comparison | Compare both strategies using the same questions and report missing pairs. |
| Reproducibility | Preserve input snapshots, model/prompt versions, configuration and hashes. |
| SHA-256 fingerprint | Detect changed dataset, manifest and evidence bytes; not a truth or security guarantee by itself. |
| Prompt versioning | Identify evaluation rubric versions so changed prompts are treated as separate experiments. |
| Prompt injection mitigation | Explicit trust boundaries and structured data reduce but do not eliminate instruction injection risk. |
| Checkpointing | Persist partial results during a long job. |
| Resumability and practical idempotency | Reuse successful results when inputs match, reducing repeated work. |
| Atomic file replacement | Avoid half-written output files after interruption. |
| Exponential backoff and jitter | Delay retries with increasing randomized intervals to reduce synchronized load. |
| Rate limiting | Control request pacing; pacing is not a guarantee against provider quotas or overload. |
| Circuit breaker | Pause after persistent failures to avoid cascading calls; a possible future enhancement. |
| Observability | Record request IDs, timings, model attempts, token usage and failure categories. |
| Quality-latency trade-off | Balance semantic quality against inference delay, throughput and token use. |
| Adaptive reranking | Potential policy choosing when reranking is worth its extra cost; not implemented/validated. |
| Judge bias and calibration | A judge may over-credit claims, miss contradictions or favor styles; compare with human labels. |
| Offline evaluation | Judge saved outputs without increasing end-user response latency. |

## 10. Limitations, security and production considerations

- The corpus is currently two documents and 171 staged chunks; this is not a comprehensive or necessarily current cybersecurity knowledge base.
- Draft development set: six answerable and two unanswerable questions per strategy, with one automated semantic judge. Perfect reported subscores do not imply perfect real-world accuracy.
- Cite-ID validation and semantic judgment do not replace verification of safety-critical advice with current authoritative sources.
- Compound claims, citation association and relevance judgments can be inconsistent; measure judge agreement and preserve raw evidence.
- Temperature zero reduces sampling variability but does not ensure determinism or immutable provider behavior.
- The evaluator currently checks answerability via outcome status, not the quality of refusal text.
- Token usage excludes some failed calls and embedding usage; monetary costs require model-specific prices and full billing records.
- Traces and raw responses may contain sensitive user information. Keep evaluation artifacts access-controlled; avoid storing secrets, redact personal information where appropriate and apply retention policies.
- Staged local retrieval is not the public production query interface. Publication, API authentication/authorization for admin operations, and operational controls are separate work. Skipping JWT in local development does not mean admin write endpoints should be public.
- The development benchmark and resume completion are observed from user-submitted logs. No live provider execution or repository-wide test suite was independently rerun for this documentation.

## 11. Project checkpoint and next steps

| Milestone | Status |
|---|---|
| Evaluation trace schema and CLI | Completed, smoke-tested |
| Draft reference dataset | Created, independent review pending |
| Functional development benchmark | Completed, both strategies |
| Judge schema, scoring and prompt | Implemented |
| Gemini judge smoke test | Completed |
| Resumable semantic batch evaluator | Completed, both development strategies |
| Development quality/latency comparison | Completed |
| Held-out end-to-end evaluation | Pending |
| Human judge calibration and final strategy | Pending |
| Knowledge base publication and production access | Pending |
| Redis caching integration in RAG serving | Pending |
| FastAPI RAG endpoints and WebSocket updates | Pending |
| Admin knowledge base management and monitoring | Pending |
| Deployment and CI/CD | Pending |

## 12. Reproducibility record

Source: user-provided functional manifests, semantic evaluation console summaries, and recorded trace examples from 15–16 December 2026. Dates in run IDs are UTC; local project checkpoint is 16 December 2026 IST.

Dataset SHA-256: 11aab038d93b90a3c289bd3d4ba715d2fa071e10f87848fcfa5ea8e3baee1678

| Corpus version | Source SHA-256 | Chunks |
|---|---|---:|
| a987a976-de85-4c1c-9de8-4267ee750001 | 8e222744e648b2d694c98b3e4781bbd60de4ca9cea441af986daf28258a5da4e | 139 |
| 912452a9-2688-4ce3-9499-114d5ccfdaa7 | e9dff11c3d63a03ee5244309ac04233cc9efbbb74d1536edefb6acfb59786bc4 | 32 |

Development benchmark IDs: 20261215_195850_2bab49e8 (reranked), 20261215_200336_7fda4466 (dense). Both semantic output directories use gemini-3.5-flash-lite-rag-judge-v1. Evaluation version: semantic-evaluator-v1.

**Resume development at Phase 31.5 — review the held-out ground truth before executing the held-out benchmark.**
