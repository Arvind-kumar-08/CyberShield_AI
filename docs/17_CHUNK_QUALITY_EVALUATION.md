# CyberShield AI — Phase 17: Chunk quality evaluation

## Objective

Evaluate the output of Phase 16 before sending any chunks to the Gemini
embedding API. Separate machine-checkable integrity from human-verified
semantic quality. This phase makes no API calls, does not rerun OCR or modify
the extracted documents, and writes no database records.

Inputs are the existing successful full extraction and chunking artifacts for
CyberSafety.pdf (38 physical pages) and digital-threat-report-2024.pdf (48
physical pages). The earlier extraction succeeded; actual chunk quality has
not yet been measured on these PDFs.

## Implementation

Add only `scripts/evaluate_chunks.py`. It uses Python's standard library.
It reads document.json, manifest.json, chunking_report.json, chunks.jsonl
and rejected.jsonl. Source SHA-256, the extracted JSON SHA-256, full-document
page coverage and accepted/rejected counts must match.

### Run from the project root (Windows CMD)

```cmd
set "CYBER=data/processed/docling/e9dff11c3d63a03ee5244309ac04233cc9efbbb74d1536edefb6acfb59786bc4/scanned/full"
set "THREAT=data/processed/docling/8e222744e648b2d694c98b3e4781bbd60de4ca9cea441af986daf28258a5da4e/mixed/full"

.venv-docling\Scripts\python.exe -m scripts.evaluate_chunks --chunk-dir "%CYBER%/chunking/hybrid-384"
.venv-docling\Scripts\python.exe -m scripts.evaluate_chunks --chunk-dir "%THREAT%/chunking/hybrid-384"
```

The default document directory is two levels above the chunk directory,
matching Phase 16's directory convention. If custom output was used, specify
`--document-dir` explicitly. If the chunking directory doesn't exist, first
run Phase 16's chunk_document command; do not re-extract PDFs. The script
does not overwrite an existing evaluation directory. For experiments select
a different `--output-dir`; preserve completed human review files.

Output under each `hybrid-384/evaluation/`:

- `chunk_quality_report.json`: automated diagnostics.
- `source_review.csv`: parsed text items or table cells for which the
  normalized text was not found in associated chunks/page evidence.
- `semantic_review.csv`: 15 chunks per PDF by default, with text, page
  references and empty human-rating fields.

## Automated diagnostics

| Metric | Calculation / interpretation |
|---|---|
| Structural integrity | Check nonempty content, unique chunk index, source identity, recorded token bound, tokenizer and pipeline, item reference validity and page range |
| Token distribution | Min, max, mean, 50th and 95th percentiles of recorded BGE tokenizer counts; NOT the actual Gemini input token count |
| Page coverage | Distinct pages referenced by valid chunks divided by source physical pages |
| Content pages not represented | Pages with non-furniture parsed text or tables but no valid chunk |
| Exact raw-text duplicates | Normalize Unicode, case and whitespace; count occurrences beyond the first per matching group; not semantic duplication |
| Source text item reference coverage | Number of parsed items whose IDs occur in valid chunks; headings may be present in text without their own item IDs |
| Source item text-match coverage | Look for normalized source text within its related chunks, joined same-reference raw text, or chunks on its documented pages |
| Tables | Presence of table item references |
| Table cells | Count nonempty source cell values found in chunks referencing that table |
| Rejections | Keep prior rejected chunks and identify invalid accepted records |

These are diagnostic proxies, not a proof of OCR correctness or semantic
completeness. Some matches may arise from duplicated text, a split item may not
match a joined candidate exactly, Markdown escaping/layout can affect the
match, and repeated cell values may hide a missing row. A table cell's value
being present does not prove it is tied to the correct header. The evaluator
does not measure text which was never extracted into document.json.

The structural gate passes only if there is at least one valid chunk, no
structurally invalid accepted chunks, no rejected candidates, the prior
mechanical gate passed, and every detected table is represented. This is
not permission to publish the corpus; omissions, duplicate groups,
source_review.csv, page coverage and semantic review must also be inspected.

## Image-heavy documents

Under Docling's usual serializer settings, OCR text nested under a PictureItem
can be omitted from chunks. The evaluator reports picture_text separately,
following each text item's parent chain. Captions and headings are tracked
separately. Decorative furniture is excluded from source-text match coverage.
If important picture text is missing, inspect the original pages and consider
enabling `MarkdownParams(traverse_pictures=True)` in a separately versioned
chunker run. Do not automatically include every screenshot label or decorative
word. Preserve the baseline and compare new quality reports. Visual meaning
that cannot be read as text requires a later multimodal strategy.

## Manual semantic quality review

Open semantic_review.csv in Excel or an editor, compare each sample against
the original PDF physical page(s), and fill 1–5 in every score column.
Tables have their own score; leave N/A for non-table chunks. Scores are
human judgments, not invented by this script.

The sample combines shortest/longest chunks, available table, picture/caption
and multi-page cases, then uses a seeded random fill. This is a diagnostic
sample, not an unbiased population estimate. Change `--sample-size` and
`--seed` to expand the audit, using a fresh output directory.

| Metric | What to check |
|---|---|
| coherence | Does the content form a logical, understandable unit? |
| context_completeness | Is the subject, relevant entity and qualification clear without a preceding chunk? |
| information_preservation | Does the chunk retain faithful facts, warnings, quantities and relevant instructions from its source region? |
| boundary_quality | Are the selected text boundaries sensible; no lost steps or disconnected half-sentences? |
| table_integrity | Are row labels, headers, values and units associated correctly? |
| citation_accuracy | Do recorded physical page numbers lead to the evidence and avoid misleading attribution? |

### Common rating rubric

- **5 — Excellent**: clear, faithful and complete for the material represented.
- **4 — Good**: minor formatting/clarity issue, no material meaning lost.
- **3 — Needs improvement**: noticeable gap or boundary problem, but useful.
- **2 — Poor**: major information loss, ambiguous context or misleading mapping.
- **1 — Unusable**: incorrect/unsupported, badly fragmented or wrong citation.

Add reviewer notes for every 1 or 2 and for any incorrectly transcribed
critical number or warning. A missing critical instruction should be treated
as a blocker regardless of mean score. Source_review.csv is a review queue,
not a set of confirmed errors.

After filling every required score and saving CSV (UTF-8):

```cmd
.venv-docling\Scripts\python.exe -m scripts.evaluate_chunks --review-csv "%CYBER%/chunking/hybrid-384/evaluation/semantic_review.csv"
.venv-docling\Scripts\python.exe -m scripts.evaluate_chunks --review-csv "%THREAT%/chunking/hybrid-384/evaluation/semantic_review.csv"
```

The script creates `semantic_scores.json` with number reviewed, per-metric
mean, rated count and number of scores 1 or 2. Do not use a single average
to hide fail cases. Investigate low scores, especially citations and facts.
A suggested initial target is mean >=4 on each applicable metric, no critical
content errors, and no unresolved source omissions. This is a project target,
not a measured result or industry-standard passing threshold.

## Next phase: Retrieval-based evaluation

Once structural and manual review are acceptable, label questions with
answers and evidence spans from original PDFs independently of generated
chunks. Use stable source file/page/evidence identifiers so changing chunk
sizes doesn't invalidate labels. Start with a diverse set of direct,
paraphrased, scenario, table and multi-evidence questions; evaluate unanswerable
queries separately. Keep a held-out question subset.

We have chosen Gemini for embedding generation, not BGE. The provisional
model is gemini-embedding-2 with 768 output dimensions, maintaining our
pgvector(768) schema; current BGE tokenizer is only a local size estimator.
Use the Google Gen AI SDK, validate the Gemini input limit and returned
dimensions, retain model/configuration identifiers, and never mix vectors
from independent embedding spaces. The model uses formatted query/document
inputs rather than the task_type parameter of gemini-embedding-001.
With Gemini Embedding 2's documented input formatting, select one query
task consistently throughout experiments. No Gemini API call occurs here.

Compare 256, 384 and 512 estimated-token chunks using the same model,
preprocessing, question set, similarity metric and top K. Use Hit@K,
evidence Recall@K, MRR, chunk-level Precision@K, latency and optionally
context token budget. Measure retrieval rather than optimizing structural
counts alone; hold out questions to avoid overfitting. Keep non-answerable
queries separate from the positive relevance metrics.

## Technical concepts covered

- Offline evaluation / automated data-quality gates
- Data lineage and integrity checks using SHA-256
- Source-to-chunk provenance and physical-page citations
- Coverage metrics and their denominators
- Normalization (Unicode NFKC, case folding, whitespace)
- Exact-match duplication detection
- Token count distributions and percentiles (P50/P95)
- Structure-aware table and nested OCR text coverage
- Deterministic mixed diagnostic and random sampling
- Manual semantic-quality rubric and reviewer notes
- Reproducible experiments, immutable outputs and atomic staging
- Proxy metrics versus labelled ground truth
- Separation of embedding-model and tokenizer choice
- Retrieval evaluation design and held-out data

## References

- https://docling-project.github.io/docling/concepts/docling_document/
- https://docling-project.github.io/docling/_generated/examples/advanced_chunking_and_serialization/
- https://ai.google.dev/gemini-api/docs/embeddings

Validation: Python syntax check and synthetic artifact tests passed for
source hash mismatch, invalid provenance, missing nested image text, missing
table cell values, duplicate detection, unscored review rejection, scoring
and overwrite prevention. Actual local CyberShield AI chunk artifacts were
not available here, so real quality results remain pending.
