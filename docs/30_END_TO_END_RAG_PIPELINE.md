# CyberShield AI — Phase 30: End-to-End RAG Pipeline Integration

**Date:** 16 December 2026 (IST)  
**Status:** Functional integration validated on six live scenarios; answer quality evaluation pending.  
**Project:** CyberShield AI — cybersecurity awareness and fraud-prevention knowledge assistant.

## 1. Objective

Connect the independently developed retrieval, context assembly, citation validation and LLM generation modules into one reusable RAG service. A question should produce an answer supported by the available knowledge base, traceable citations and operational diagnostics. If evidence is insufficient, the system should abstain rather than invent an answer.

This phase bridges offline ingestion/retrieval evaluation and the future FastAPI endpoint, caching and administrative monitoring layers. It does not expose the staged corpus publicly.

## 2. Prerequisites and prior work

| Module | Existing implementation |
|---|---|
| Document ingestion | Docling extraction of scanned and mixed-layout PDFs |
| Chunk preparation | Hybrid chunking, structural checks, diagnostic content review, stable artifact hashes |
| Embeddings | Gemini `gemini-embedding-2`, 768 dimensions, `qa-v1` input format |
| Database | PostgreSQL + pgvector; 171 validated embedding candidates previously generated across two PDFs |
| Retrieval | Dense cosine search; sparse PostgreSQL full-text search and reciprocal rank fusion also exist for experiments |
| Selected retrieval strategy | Dense top 10, GPT-OSS-20B reranking, final top 5 |
| Context construction | ContextBundle, source IDs, context diagnostics, citation metadata |
| Generation | Asynchronous LLM orchestration, provider/model fallbacks, timeouts and citation checks |
| Corpus state | Staged versions in `ready` status, not yet current or published |

The two source documents are *A Handbook for Adolescents/Students on Cyber Safety* and *Digital Threat Report 2024 for the BFSI Sector*. The live CLI is intentionally limited to the staged, verified corpus.

## 3. Architecture

```mermaid
flowchart TD
    Q[User query] --> V[Request validation]
    V --> E[Gemini query embedding - 768 dimensions]
    E --> D[Pgvector dense retrieval - top 10 candidates]
    D --> R{Reranking enabled?}
    R -->|Yes| G[Groq GPT-OSS-20B reranking]
    R -->|No| L[Dense ordering]
    G -->|Success| F[Final ranked top 5]
    G -->|Failure or timeout| L
    L --> F
    F --> C[Context builder - source IDs and evidence]
    C --> O[LLM orchestrator]
    O --> P[Groq GPT-OSS-120B]
    P -->|Eligible failure| M[Groq GPT-OSS-20B]
    M -->|Eligible failure| N[Gemini Flash-Lite]
    P -->|Valid output| A[Validated result]
    M -->|Valid output| A
    N -->|Valid output| A
    N -->|Exhausted or timed out| X[Controlled failure]
    A --> S[Resolve cited sources]
    S --> U[Answer or abstention plus diagnostics]
    X --> U
```

The model routing diagram expresses the intended route order, not a guarantee that all three are called. A provider-wide block can skip another model on the same provider, and a global timeout can stop further attempts. The validation step belongs to generation orchestration; invalid answers should not be treated as successful merely because the API returned HTTP 200.

### 3.1 Retrieval and generation are different

- **Embedding model:** turns the question into a vector for similarity search.
- **Reranker:** reorders retrieved candidates for relevance; does not produce the final user-facing answer.
- **Answer model:** uses the selected context to synthesize an answer, or returns an abstention when evidence is insufficient.
- **Citation validator:** checks the syntactic citation references against the supplied context. It is not a semantic fact checker.

## 4. Implementation and module boundaries

The following paths and interfaces come from the Phase 30 implementation instructions and the supplied live output, rather than a fresh inspection of the user's local repository.

```text
app/
  services/
    embeddings/
      gemini_embedder.py
    retrieval/
      retriever.py
      retrieval_config.py
      retrieval_schemas.py
      retrieval_adapters.py
      retrieval_orchestrator.py
      groq_reranker.py
      rank_fusion.py
    generation/
      context_schemas.py
      context_builder.py
      citation_validator.py
      llm_orchestrator.py
    rag/
      rag_schemas.py
      rag_pipeline.py
scripts/
  search_chunks.py
  test_retrieval_pipeline.py
  test_generation_pipeline.py
  run_rag.py
tests/
  test_rag_pipeline.py
data/
  evaluation/
    ingestion/
      ingestion_report.json
    rag/
      results/
        rag_<timestamp>.json
```

### 4.1 RAG request and response contracts

The RAG request carries a question (validated to a maximum of 500 characters) and an optional reranking control. The service composes the existing retrieval request and passes the retrieved evidence to the context layer.

The response includes:

- request ID and query;
- status and answer;
- citations resolved to source metadata;
- generation result (provider, model, attempt diagnostics and token usage where available);
- RAG diagnostics: retrieval, context assembly and generation latencies, total latency, counts and strategy.

Conceptually:

```python
# Illustrative orchestration only; refer to the local files for exact signatures.
retrieval_result = await retrieval_orchestrator.retrieve(retrieval_request)
context = context_builder.build(...)  # actual returned evidence
generation_result = await llm_orchestrator.generate(...)
# Resolve only citation IDs returned and validated for this context.
# Return answer, public citation metadata, and diagnostics.
```

The RAG layer should coordinate components, not reimplement embeddings, SQL, prompting, fallback policy or citation parsing. Dependency injection allows these collaborators to be replaced by fakes in unit tests.

### 4.2 Staged retrieval and consistency

The existing retrieval path loads the scope from `data/evaluation/ingestion/ingestion_report.json`. The staged version IDs, content hashes and verified chunk counts are compared against the database.

The supplied retriever filters for active documents and sources, ready/non-current versions, compatible embedding model, matching input format and a non-null vector. This is deliberately different from production retrieval, which must select published/current eligible versions.

Dense retrieval ranks by cosine similarity:

```sql
1 - (dc.embedding <=> CAST(:query_vector AS vector(768)))
```

The vector and query parameters are bound rather than interpolated as raw SQL values. The local search adapter creates a SQLModel session in the worker that uses it, verifies the corpus scope within a read-only repeatable-read transaction, and applies a database statement timeout. The staged evaluation CLI includes a production-environment guard.

This arrangement avoids sharing a synchronous session across threads and mitigates inconsistent reads. It does not replace the need for an explicitly designed production publication/read path.

### 4.3 Context and citation provenance

The context builder transforms selected chunks into evidence passages and request-local labels (`S1`, `S2`, etc.). Each source maps to its document, section, page provenance and URL. Labels are scoped to one request, not persistent document identifiers.

The citation validator accepts the answer and its original ContextBundle:

```python
validate(
    answer: str,
    context: ContextBundle,
    require_citations: bool = True,
)
```

It extracts supported citation groups such as `[S1]` and `[S1, S2]`, preserves ID order, removes duplicates, checks unknown IDs and enforces a citation requirement for supported answers.

Example: if context contains S1 and S2, a reference to S3 is invalid. However, a claim can still be unrelated to S1 even when S1 exists. Phase 31 will test claim-level support.

Only sources actually cited in a validated answer need appear in the public citation list. Evaluation requires the exact full context, including uncited evidence, to be captured separately.

### 4.4 Model orchestration

The live test output confirms the configured route list:

| Priority | Provider | Model |
|---|---|---|
| Primary | Groq | `openai/gpt-oss-120b` |
| Fallback 1 | Groq | `openai/gpt-oss-20b` |
| Fallback 2 | Gemini | `gemini-3.5-flash-lite` |

These are the names reported in the user's configuration/output, not independently verified provider availability. The Gemini model is the revised configuration after earlier timeouts on the initial Gemini fallback route. The live Phase 30 tests did not call either generation fallback. Earlier generation integration logs showed skip behavior under a provider-level rate-limit injection and a Gemini timeout. The user subsequently confirmed a working alternative, without sharing the full successful result.

Distinguish three different outcomes:

- **Success:** an answer returned with validated references.
- **Abstained:** evidence was insufficient; a controlled no-answer response is appropriate.
- **Failed:** the pipeline could not complete a valid result, e.g. due to provider failures or timeouts.

Retrieval fallback (reranker fails, dense ordering retained) and generation fallback (different answer model) are independent mechanisms.

## 5. Performance and live testing evidence

Source: user-supplied CLI transcript from 15 December 2026 / 16 December IST, `Pasted text(20261215-185715).txt`. Six recorded live requests ran on the staged corpus.

| Query | Strategy | Retrieval (ms) | Context (ms) | Generation (ms) | Total (ms) | Status | Cited sources |
|---|---|---:|---:|---:|---:|---|---:|
| How can students protect their privacy on social media? | dense_reranked | 2180.61 | 4.21 | 2887.50 | 5072.44 | success | 5 |
| How do cloud misconfigurations introduce security risks? | dense_reranked | 1558.16 | 0.82 | 1134.83 | 2693.90 | success | 5 |
| What precautions should users take during online transactions? | dense_reranked | 3741.95 | 0.63 | 1591.14 | 5333.81 | success | 2 |
| What is cyberbullying and how should a student respond? | dense | 983.75 | 1.02 | 1303.44 | 2288.28 | success | 2 |
| What is the orbital period of Neptune? | dense_reranked | 1310.29 | 0.42 | 621.99 | 1932.81 | abstained | 0 |
| How can users identify suspicious emails? | dense_fallback | 1018.54 | 0.61 | 1024.55 | 2043.80 | success | 3 |

Each run reported five retrieved chunks and five context passages. All six used GPT-OSS-120B for generation; none used generation fallback. The suspicious-email request used a deliberately tiny reranking timeout (0.001 seconds), validating dense retrieval fallback on this run.

### 5.1 Aggregate baseline

| Measure | Observation |
|---|---:|
| Functional scenarios with expected outcome | 6/6 |
| Answered requests | 5/6 |
| Expected abstentions | 1/1 |
| Failed requests | 0/6 |
| Mean end-to-end latency | 3227.51 ms |
| Median end-to-end latency | 2491.09 ms |
| Minimum latency | 1932.81 ms |
| Maximum latency | 5333.81 ms |
| Mean retrieval latency | 1798.88 ms |
| Mean generation latency | 1427.24 ms |
| Maximum context assembly time | 4.21 ms |
| Total reported generation input tokens | 14067 |
| Total reported generation output tokens | 1479 |

Latency totals include small orchestration overhead; token figures refer to the reported answer-generation attempts, not embedding or reranking consumption. Across these runs, retrieval and answer generation dominate wall time. Because query content differs, this is not a controlled reranking speed comparison or a load test. Six requests are insufficient for meaningful tail-latency or reliability guarantees.

### 5.2 Abstention example

The out-of-domain Neptune question returned:

> I could not find enough verified information in the available knowledge base to answer this question.

The system returned status `abstained` with no cited sources even though retrieval returned five passages. This demonstrates that selecting top-k results does not itself prove those results are relevant.

### 5.3 Reproduction (Windows CMD, repository root)

```bat
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_rag_pipeline.py" -v

.venv\Scripts\python.exe -m scripts.run_rag --query "How can students protect their privacy on social media?" --save-report

.venv\Scripts\python.exe -m scripts.run_rag --query "How do cloud misconfigurations introduce security risks?" --save-report

.venv\Scripts\python.exe -m scripts.run_rag --query "What precautions should users take during online transactions?" --save-report

.venv\Scripts\python.exe -m scripts.run_rag --query "What is cyberbullying and how should a student respond?" --no-rerank --save-report

.venv\Scripts\python.exe -m scripts.run_rag --query "What is the orbital period of Neptune?" --save-report

.venv\Scripts\python.exe -m scripts.run_rag --query "How can users identify suspicious emails?" --rerank-timeout 0.001 --save-report
```

Use the existing uv-managed environment and configured database/provider environment variables. Do not print or commit real API keys. Run with the staged corpus and local settings. The module test command is provided for reproduction; its pass count for Phase 30 was not independently supplied in the live transcript.

### 5.4 Recorded result files

Under `data/evaluation/rag/results/`:

- `rag_20261215_185329_212068.json`
- `rag_20261215_185443_082396.json`
- `rag_20261215_185510_716937.json`
- `rag_20261215_185522_376326.json`
- `rag_20261215_185532_768006.json`
- `rag_20261215_185555_252421.json`

These file names are reported by the CLI transcript. Their full JSON contents were not provided for independent inspection.

## 6. Technical concepts covered (study notes)

| Concept | Definition and application |
|---|---|
| Retrieval-Augmented Generation | Retrieve external evidence before generating an answer; keep knowledge in the database rather than model parameters. |
| Dense retrieval | Semantic nearest-neighbor search over query and document embeddings. |
| Cosine similarity | Compares vector direction; pgvector's cosine distance is converted to similarity by subtracting from one. |
| Candidate selection / top-k | Retrieve a broader set for ranking, then send a smaller set to generation. |
| Reranking | Second-stage relevance estimation to improve evidence ordering. |
| Graceful degradation | Continue with dense results when optional reranking cannot complete. |
| Dependency injection | Pass component dependencies into the orchestration layer to decouple implementations and ease testing. |
| Service orchestration | Coordinate multi-step operations with consistent request IDs, error handling and output contracts. |
| Async/await | Avoid blocking the event loop during network I/O; adapt synchronous work to suitable workers. |
| Thread confinement | Create and use synchronous DB sessions in the same worker; never share them across concurrent tasks. |
| Resource lifecycle | Close clients and await outstanding adapter work; dispose owned engine resources when appropriate. |
| Connection pooling | Reuse database connections while keeping transaction and session scope per operation. |
| Repeatable-read transactions | Use a consistent database snapshot during scope verification and retrieval. |
| Statement timeout | Limit database operation time separately from external API and overall deadlines. |
| Provider and global deadlines | Bound generation attempts and the complete generation budget. |
| Model fallback | Try eligible alternatives when an answer model or provider fails; distinguish model-scoped and provider-scoped problems. |
| Context assembly | Select and serialize evidence with source provenance for the generation prompt. |
| Grounding | Require claims to be supported by evidence rather than relying solely on model knowledge. |
| Citation validation | Detect missing or unknown citation IDs; not sufficient to establish entailment. |
| Abstention | Decline to answer when the allowed corpus lacks enough verified evidence. |
| Structured outputs | Use explicit request/response schemas for statuses, sources and diagnostic data. |
| Observability | Capture request correlation, strategy, per-stage timing, provider attempts, error codes and token counts. |
| Unit testing | Use fake collaborators to isolate orchestration logic without calling real providers. |
| Integration and fault-injection testing | Verify real component interoperability and behavior under controlled failure scenarios. |
| Staged vs published knowledge | Evaluate a fixed corpus before making it publicly retrievable. |
| Evaluation leakage | Keep tuning data distinct from held-out evaluation and avoid treating model-created labels as independent truth. |

## 7. Limitations and follow-up requirements

1. Functional tests do not establish factual correctness, hallucination rate, completeness or claim-level faithfulness.
2. Valid citation IDs do not demonstrate support for the associated claim. For example, whether specific security recommendations in a generated answer follow from its cited passage requires checking the passage.
3. Only one unsupported query was tested. More in-domain but unsupported, ambiguous and unrelated cases are needed.
4. The six tests are not a controlled latency benchmark, concurrency test or evidence of production availability.
5. Generation-model fallback was not exercised by these six runs. Preserve separate provider and fault-injection evidence.
6. The current public response contains cited source metadata, not necessarily all evidence text supplied to the LLM. Do not rerun retrieval later to infer what the model saw.
7. The corpus remains staged. Publication, authorization of knowledge-base mutation, cache invalidation and production routes are separate work.
8. There is no implemented Redis answer cache, WebSocket delivery, or administrative monitoring as part of this phase.
9. Keep raw evaluation context restricted to controlled benchmark artifacts. Avoid retaining sensitive user queries or credentials in normal application logs.
10. No local repository source or actual report JSON file was inspected while writing this document. Implementation details are based on the supplied scripts and prior design; verify exact signatures against local code before future edits.

## 8. Phase 31 — Answer quality evaluation (next)

### 8.1 Implementation sequence

1. Add an opt-in evaluation trace that captures the exact ContextBundle used in generation, stable chunk identifiers and model/strategy diagnostics. Do not add raw context to the public API response or normal logging. Save it only in controlled local evaluation runs.
2. Prepare a small independently reviewed benchmark with question ID, split, category, expected answerability, reference facts and source evidence. Include answerable, unanswerable and realistic scenario questions. Freeze a held-out set after review.
3. Run the end-to-end RAG pipeline against that dataset, saving the actual answer and exact input context for each run.
4. Evaluate answer correctness/completeness, relevance, claim-level support, citation precision and citation coverage. Use human review or a separately configured structured judge; calibrate it against reviewed examples.
5. Measure abstention separately from infrastructure failure. Record latency, token usage, strategy and fallback counts.
6. Export per-question CSV/JSON and aggregate report. Inspect errors and improve only against the development set, then evaluate the frozen test split.
7. Document Phase 31 with the actual evidence, scripts, technical concepts and outstanding limitations before advancing.

### 8.2 Proposed metrics and interpretation

| Metric | What it measures |
|---|---|
| Faithfulness | Supported factual claims / factual claims assessed against the exact supplied context. |
| Reference fact coverage | Correctly addressed reference facts / applicable reference facts. |
| Answer relevance | Whether the answer addresses the question without unnecessary unrelated content. |
| Answer correctness | Whether answer claims agree with independent evidence/reference facts. |
| Citation precision | Supported claim-citation links / assessed claim-citation links. |
| Citation coverage | Factual claims with supporting citations / factual claims requiring citations. |
| Abstention recall | Correct abstentions / questions labeled unanswerable. |
| Abstention precision | Correct abstentions / all abstentions among completed evaluations. |
| Operational failure rate | Infrastructure or generation failures / all attempted requests; not counted as correct abstentions. |
| Latency and token usage | End-to-end and per-stage cost/latency statistics. |

If a metric's denominator is zero, report it as not applicable rather than inventing a perfect score. Record the judge model, rubric version and corpus version with each evaluation. Scores derived from a judge are estimates, not independent proof; preserve human-auditable evidence and note uncertainty.

## 9. Planned roadmap after Phase 31

| Phase | Module | Status |
|---|---|---|
| 31 | RAG answer quality evaluation | Next |
| 32 | Redis exact-match caching | Planned |
| 33 | Semantic caching | Planned; evaluate false-hit risk before enabling |
| 34 | Knowledge base publication | Planned |
| 35 | FastAPI RAG endpoints | Planned |
| 36 | WebSocket-based real-time delivery | Planned |
| 37 | Admin portal and monitoring | Planned |
| 38 | Deployment | Planned |

Caching must preserve knowledge-base revision, embedding/prompt/pipeline compatibility, scope and relevant query options. Avoid caching provider failures or unsupported responses indiscriminately. Benchmark quality and latency before and after caching.

JWT was not selected for the local prototype; production admin mutations still require a real authorization boundary before internet deployment. The roadmap is a proposal, not a claim that any future module is implemented.

## 10. Documentation policy for all upcoming modules

Every phase is considered complete only after its implementation and verification outcomes have been recorded in a corresponding numbered Markdown file in `docs/`. Include:

- objective and scope;
- architecture / data flow;
- file paths and implementation decisions;
- data contracts and configuration;
- command-by-command reproduction on Windows with uv;
- tests, actual observed results and evaluation methodology;
- concept glossary for revisiting technical/interview topics;
- failure modes, limitations, security and privacy considerations;
- next phase and remaining work.

Never mark tests passed without observed evidence, or claim that planned features are implemented.

**Phase 30 conclusion:** The six supplied live scenarios established end-to-end functional behavior on the staged corpus, including dense fallback and one successful abstention. The next step is evidence-based answer-quality evaluation before caching and publication.
