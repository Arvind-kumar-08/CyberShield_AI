# 20 — Gemini Embedding Generation

**Project:** CyberShield AI  
**Module:** Offline document embedding (before PostgreSQL ingestion)  
**Status:** Implemented; offline tests passed; live Gemini generation pending on the developer machine.

## 1. Why this module exists

Docling has extracted text and tables from the source PDFs, and hybrid chunking has
created candidate passages. Gemini converts each final passage into a dense vector.
Later, the online retrieval service will embed a user question into the same vector
space, use PostgreSQL/pgvector to find nearby passages, combine vector and lexical
retrieval, then generate an answer citing relevant source pages.

This module sends approved-for-embedding **text** chunks only (including the text
representations of tables and any previously reviewed visual annotations). It does
not embed raw PDF images, run an LLM answer generator, update PostgreSQL, or publish
the knowledge base. The source files and existing reports remain unchanged.

### Input state

| Source | Original | Excluded | Consolidated | Embedding candidates |
|---|---:|---:|---:|---:|
| digital-threat-report-2024.pdf | 171 | 24 | 8 | 139 |
| CyberSafety.pdf | 34 | 2 | 0 | 32 |
| Total | 205 | 26 | 8 | 171 |

All 29 previously flagged chunks are resolved. The finalization report still says
`diagnostic_review_only`: not all content has received a complete semantic review.
Retrieval quality must be measured later on an independent labeled question set.

## 2. Model and conventions

- Provider: Gemini Developer API; official Python SDK `google-genai`.
- Model: `gemini-embedding-2`.
- Output dimensions: **768**, compatible with the existing `document_chunks.embedding VECTOR(768)`.
- Input format: `qa-v1` (our internal name).
- Gemini Embedding 2 supports textual retrieval instructions rather than the older
  Embedding 1 task_type argument. Format documents with
  `title: {section_title} | text: {content}` (use `none` absent a title),
  and questions with `task: question answering | query: {question}`.
- 768-dimensional outputs are expected to have unit L2 norm. The service validates
  that norm to within 0.001 rather than silently accepting invalid output.
- Use independent SDK Content objects for a batch: passing multiple raw strings
  directly can make Embedding 2 aggregate them into one vector.
- Keep the model, dimensions and input format fixed for both documents and queries.
  768-dimensional embeddings from different models are not interchangeable.
- Local BGE token counts remain metadata and are **not** Gemini billing counts.

Official references (consulted 2026-12-12):
- https://ai.google.dev/gemini-api/docs/embeddings
- https://googleapis.github.io/python-genai/
- https://ai.google.dev/gemini-api/docs/rate-limits
- https://ai.google.dev/gemini-api/docs/api-key

## 3. Files and setup

Add these files at the indicated paths in the existing repository; use individual
files, not a replacement project archive.

    app/services/embeddings/__init__.py       # empty
    app/services/embeddings/gemini_embedder.py
    scripts/generate_embeddings.py
    tests/test_gemini_embeddings.py
    docs/20_GEMINI_EMBEDDING_GENERATION.md

From the project's root in Windows CMD, activate the main Python environment
(not .venv-docling):

    .venv\Scripts\activate.bat
    uv pip install --python .venv\Scripts\python.exe google-genai python-dotenv httpx

Add these packages to the existing requirements.txt if not already listed:
`google-genai`, `python-dotenv`, `httpx`. Keep the other requirements unchanged.
Record the actual installed versions after live testing with
`uv pip show --python .venv\Scripts\python.exe google-genai python-dotenv httpx`;
pin those versions in your requirements file if following a pinned dependency policy.

Create an API key at https://aistudio.google.com/app/apikey. Put
`GEMINI_API_KEY=your_actual_key` into the existing local .env file, which must be
gitignored. If your FastAPI Pydantic Settings forbids extra dotenv keys, also add
`GEMINI_API_KEY: str | None = None` to the Settings class (or use a separate
process environment variable instead). Do not commit, print, or share the key.

You can alternatively enter the key only into the current CMD session with
`set "GEMINI_API_KEY=your_actual_key"`; no Settings file change is then needed.
Never send private, sensitive or unauthorized material to a third-party API.
Check the provider's data terms and actual API quota before running.

## 4. Run step by step

Offline unit tests:

    .venv\Scripts\python.exe -m unittest discover -s tests -p test_gemini_embeddings.py -v

Dry run; discovers both finalized directories internally and makes zero API calls:

    .venv\Scripts\python.exe -m scripts.generate_embeddings --root data/processed/docling --dry-run

Expect 139 + 32 = 171 candidates, model gemini-embedding-2 and dimension 768.

Generate vectors:

    .venv\Scripts\python.exe -m scripts.generate_embeddings --root data/processed/docling --batch-size 8 --rpm 15

Default batch size is 8 separate content entries and the client starts at most 15
SDK calls/minute. This is a configurable client throttle, not a provider quota
guarantee; quotas can also depend on input counts, tokens and the project's tier.
The SDK may use API-specific internal request handling, so do not use the call
count as a billing estimate. Reduce batch size/RPM if needed. If the SDK returns
a single vector for a batch, the count guard stops the run; try --batch-size 1.
On exhausted transient retries or an invalid key, correct the problem and run
the same command again. Never lower validation standards to make a run pass.
Run one process at a time per output directory.

Optional query smoke test after setup (one additional API call; this checks vector
shape, not relevance):

    .venv\Scripts\python.exe -c "from dotenv import load_dotenv; load_dotenv(); from app.services.embeddings.gemini_embedder import GeminiEmbedder; e=GeminiEmbedder(); v=e.embed_query('What is phishing?'); print(len(v)); e.close()"

Expect 768.

## 5. Artifacts and integrity

Each source retains its own directory:

    embedding-ready-v1/
      embedding_candidates.jsonl
      excluded_chunks.jsonl
      finalization_report.json
      embeddings/
        gemini-embedding-2-768-qa-v1/
          embedding_manifest.json
          embeddings.jsonl
          embedding_report.json

- Manifest fixes the candidate file and finalization report SHA-256 hashes,
  source identity, model, dimension and formatting version.
- embeddings.jsonl is an atomic snapshot after each successful batch and is also
  the final data artifact. The original record's chunk_index, content, title,
  pages, local token count, pipeline_version and provenance are preserved.
  Added fields are embedding (768 floats), embedding_model, and metadata.embedding
  with dimension, input_format and a SHA-256 fingerprint of the exact model input.
  Original chunk indices may have gaps; do not renumber them.
- On restart the script verifies the manifest, revalidates each stored vector
  and record against the corresponding input, and resumes after the existing
  prefix. Changed source files fail closed instead of mixing old and new data.
- A completed report is produced only once all candidates have valid vectors.
  It records vector count, norm range, duration, fingerprint of embeddings.jsonl,
  and publication_status=not_published. On rerun a matching complete artifact
  is skipped. If a report or artifact is corrupt, preserve it and investigate.
- Atomic replacement avoids truncated JSON after a normal interruption. It does
  not guarantee recovery from every OS/disk/power failure. A request completed
  just before a process crash can be repeated if its batch was not committed.

No API keys are written into these files. Treat the files as knowledge-base data;
do not unnecessarily commit generated vectors or content to the Git repository.

## 6. Concepts covered

| Concept | Application in CyberShield AI |
|---|---|
| Dense embedding | A real-valued vector representing passage semantics. |
| Embedding space | Queries and documents must be encoded compatibly to compare their meaning. |
| Asymmetric retrieval | Short questions and long documents get different purpose-specific formatting. |
| Matryoshka representation | Model supports variable output length; we select 768 dimensions to balance storage and retrieval quality. |
| Dimensionality | Must match the database's VECTOR(768) field. |
| L2 normalization | Unit length ensures vector direction can represent similarity independent of magnitude. |
| Cosine similarity | Measures angle similarity; for normalized vectors, it equals the dot product. |
| Cosine distance | pgvector's cosine distance is one minus cosine similarity. Smaller distances rank closer. |
| Batch inference | Independent passages are embedded as separate content objects in a single SDK call. |
| Rate limiting | Throttles request starts; provider limits may also involve tokens, requests/day and other constraints. |
| Exponential backoff and jitter | Bounded waits on transient HTTP 429/5xx and eligible network failures avoid immediate retry storms. Permanent errors stop instead. |
| Provider abstraction | Provider-specific details are kept out of ingestion logic so the retrieval service can reuse the adapter. |
| Data validation | Counts, source fingerprints, finite numbers, exact dimensions and expected norm protect downstream writes. |
| Checkpoint and resumability | Completed batches survive a stopped run and the next run continues rather than re-embedding them. |
| Idempotency | Completed matching runs do not issue new embedding requests. Requests in an interrupted uncommitted batch may repeat. |
| SHA-256 fingerprinting | Detects input changes and ties the generated output to the exact candidate run. |
| Atomic file replacement | Same-directory temporary files avoid publishing a partially written artifact. |
| Metadata lineage | Existing page and document references remain attached for citations and audit. |
| Model versioning | Different models or formatting conventions need explicitly separated indexes or a full coordinated re-embedding. |
| Offline testing | Mock provider verifies the processing logic without network calls or billing. |

## 7. Evaluation gates

Expected generation reports (not measured yet):

| Source | generated_vectors | embedding_dimension | invalid_vectors |
|---|---:|---:|---:|
| Digital Threat Report | 139 | 768 | 0 |
| CyberSafety | 32 | 768 | 0 |

Expected norm approximately 1 for every vector. Confirm both reports say
`status=complete` and `publication_status=not_published`.

This validates **vector integrity**, not semantic quality. A 768-dimensional vector
with norm 1 can still retrieve the wrong passage. After storing in pgvector, use
a manually labeled set of real cybersecurity questions with relevant source pages,
compare dense vs sparse vs hybrid retrieval, and calculate Recall@k, MRR,
and nDCG@k. Assess latency and examine retrieval mistakes. Only then decide
whether chunking, embedding configuration or retrieval ranking needs improvement.

## 8. Test status and next module

Five offline tests passed in the assistant workspace: formatting, vector validation,
separate inputs and response counts, resume/idempotency, transient and permanent
error handling. They use a mock provider and do not establish that the user's key,
installed SDK, account quota, or live model call works.

Next: after the two actual embedding reports are available, implement PostgreSQL
ingestion with the existing SQLAlchemy models and Alembic schema, transactionally
associate source/document/version/chunk records, verify exactly 171 rows' vectors,
then explicitly decide when to publish and bump the knowledge-base revision.
Do not build an approximate-nearest-neighbor index prematurely for this small corpus;
start with exact cosine-distance retrieval and measure before introducing HNSW.
