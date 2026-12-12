# CyberShield AI — 16: Structure-aware, token-aware chunking

## Completed extraction checkpoint

Reported local full-run manifests (2026-12-12):

| Field | CyberSafety.pdf | digital-threat-report-2024.pdf |
|---|---:|---:|
| Mode | scanned | mixed |
| Physical pages processed | 38/38 | 48/48 |
| Text characters | 44,862 | 133,835 |
| Text items | 331 | 1,092 |
| Tables detected | 0 | 5 |
| Pictures detected | 151 | 228 |
| Extraction elapsed (s) | 216.20 | 252.73 |
| Status | success | success |

Docling 2.157.0, Docling Core 2.110.0, RapidOCR 3.10.1, ONNX Runtime
1.32.0, CPU, four threads. The mixed run logged OCR regions without detected
text; success confirms the conversion and page coverage gate, not correctness
of every element. The earlier four-page Docling OCR pilot had CER 1.72% and
WER 2.60%. These are pilot scores, not full-document accuracy. Full text,
table and picture-related evidence still needs spot checking.

## Objective

Read the actual DoclingDocument JSON from successful full extractions. Generate
retrieval-ready, token-bounded text chunks with original item and page references.
No OCR rerun, database writes, model weights for embeddings or LLM calls.

## Architecture

- app/services/ingestion/document_chunker.py: tokenizer, Markdown table
  serializer, HybridChunker, metadata mapping and quality gate.
- scripts/chunk_document.py: CLI, report display and nonzero exit status on
  failed quality gate.

Docling's hierarchical chunker uses document elements and heading context.
HybridChunker refines these initial boundaries based on token count, splitting
long chunks and merging eligible adjacent peers with matching context. It is
not embedding-similarity semantic chunking and does not guarantee fixed overlap.
Markdown table serialization and header repetition help retain row/column
context. Text and existing captions can be retrieved; chart/image semantics
are not inferred here. Pure image placeholders are disabled.

## Token budget

Provisional tokenizer: BAAI/bge-base-en-v1.5 (768-dimensional model, 512-token
sequence limit). We load only the tokenizer for this step. Default budget is
384 tokens including special tokens; the chunker receives a slightly smaller
limit allowing for model-added special tokens. Validate the actual contextualized
input with no truncation. Heading/caption tokens matter. 384 is a starting
hypothesis, not an optimal size; later compare 256, 384 and 512 using retrieval
quality. If the embedding model changes, ensure the tokenizer and chunk lengths
are compatible, and regenerate chunks where required. Never mix embedding
spaces based solely on matching vector dimensions.

## Commands (Windows CMD, from project root)

Use the current tested Docling virtual environment; no dependency upgrade.

```cmd
uv pip check --python ".venv-docling\Scripts\python.exe"
.venv-docling\Scripts\python.exe -m scripts.chunk_document --document-dir "data/processed/docling/e9dff11c3d63a03ee5244309ac04233cc9efbbb74d1536edefb6acfb59786bc4/scanned/full"
.venv-docling\Scripts\python.exe -m scripts.chunk_document --document-dir "data/processed/docling/8e222744e648b2d694c98b3e4781bbd60de4ca9cea441af986daf28258a5da4e/mixed/full"
```

First use may download tokenizer assets from Hugging Face. If imports fail because
the chunking extras are missing, install the version-matched extras:
`uv pip install --python ".venv-docling\Scripts\python.exe" "docling-core[chunking]==2.110.0"`
and run pip check. Do not upgrade the working extraction stack just to begin
chunking. Record the actual dependency versions in the appropriate requirements
file for the Docling environment.

## Artifact contract

The default output is <extraction-directory>/chunking/hybrid-384/:

- chunks.jsonl: one accepted chunk per line, contextualized content, raw text,
  section heading path, physical page range, token count, pipeline version,
  source SHA-256, item references, labels, captions and tokenizer configuration.
- rejected.jsonl: invalid nonempty candidate chunks, including rejection reasons.
- chunking_report.json: counts and token statistics, page coverage, table item
  coverage, processed JSON SHA-256 and basic information about the run.

Chunk indices are zero-based candidate indices and may have gaps if empty or
invalid candidates are omitted. Preserve them in an eventual database mapping;
database UUIDs and version foreign keys are assigned in the storage step.
Page numbers are one-based. Page_start and page_end describe the bounds of
source items, not exact character offsets. Preserve the page_numbers list
and doc_item_refs in the JSONB metadata; some split chunks can share an item
reference and broad provenance bounds. Section_title joins nested headings.
Content is the contextualized input intended for both embedding and retrieval.
Raw_text remains available for audit.

## Validation and evaluation

The mechanical gate checks nonempty accepted text, valid provenance, the actual
token ceiling, and representation of all detected table items. An empty
candidate without a caption can be omitted, and is counted. Invalid nonempty
chunks are retained in rejected.jsonl; do not publish or embed a failing run.
Table item representation is only a presence check, not accuracy or complete
cell coverage. Pages without accepted chunks may be decorative or may reflect
extraction or segmentation gaps; inspect them manually even when the mechanical
gate passes. The output directory is staged then renamed, and an existing run
is not overwritten. Retry with --output-dir to a new directory.

Review at least several chunks for:
- relevant headings and boundaries;
- no truncation of source steps, especially cyber-safety instructions;
- preserved numbers, legitimate table headers, rows, columns and captions;
- citations to the correct PDF physical pages;
- unrepresented pages and rejected candidates;
- spurious OCR text, duplicated decoration and misleading layout interpretation.

After chunking diagnostics, create a small labelled question set (question,
reference answer, source document, physical page, evidence span). Compare
different chunk sizes with a fixed retriever and model using Recall@k, MRR
and later answer faithfulness/citation correctness. Token distributions and
chunk counts alone do not measure retrieval quality. This step does not run
an embedding or retrieval benchmark.

## Technical concepts used

| Concept | Why it matters |
|---|---|
| Structured document model | Use hierarchy and item references rather than flatten a PDF |
| Hierarchical chunking | Preserve document semantic structure |
| Token-aware chunking | Match the model's input budget; words and tokens differ |
| Hybrid chunking | Split larger items and merge eligible adjacent smaller items |
| Contextual enrichment | Include heading and caption context in retrieval input |
| Peer merging | Combine compatible material without blind cross-section concatenation |
| Tokenization and special tokens | Count actual encoded input, including model framing tokens |
| Token budget / context window | Prevent silent truncation at the embedding stage |
| Table serialization | Represent rows and columns as text with Markdown |
| Repeated table headers | Retain column context when a table spans chunks |
| Provenance and citations | Keep original physical page numbers and document item IDs |
| Content fingerprinting | Track source/extraction identity using SHA-256 |
| JSON Lines | Stream individual structured records without a giant JSON array |
| Data-quality gate / rejection records | Detect bad candidates without silently indexing them |
| Staging and atomic publication | Keep partial output out of the completed artifact directory |
| Model/tokenizer alignment | Match encoding limit and vector model; not just dimension |
| Retrieval evaluation | Assess relevance using labelled questions and evidence |

## Next steps

1. Execute on both full documents, inspect report and samples.
2. Resolve rejected chunks or unrepresented nondecorative pages/tables.
3. Compare chunk sizes as part of embedding and retrieval evaluation.
4. Implement embedding service using candidate 768-dimensional model and
   evaluate it before selecting the final embedding model.
5. Persist validated chunks with existing document version relations.
6. Hybrid retrieval, reranker, query orchestration and response evaluation.

References:
- https://docling-project.github.io/docling/concepts/chunking/
- https://docling-project.github.io/docling/_generated/examples/hybrid_chunking/
- https://docling-project.github.io/docling/_generated/examples/advanced_chunking_and_serialization/
- https://huggingface.co/BAAI/bge-base-en-v1.5

Status: source is syntax-checked and mocked execution checks passed (valid output,
empty chunks, table coverage, token limit, missing provenance, overwrite
and partial extraction rejection). Actual Docling tokenization and chunking
must be executed in the user's existing environment.
