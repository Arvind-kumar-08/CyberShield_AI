# CyberShield AI — 18: Retrieval candidate preparation

## Baseline checkpoint (12 December 2026)

Both full PDFs passed the structural quality gate after normalizing HTML
entities and Markdown escapes in the evaluation script.

| Metric | Digital Threat Report | CyberSafety |
|---|---:|---:|
| Accepted/valid chunks | 171/171 | 34/34 |
| Invalid or rejected chunks | 0 | 0 |
| Parsed body text match | 620/620 (100%) | 184/184 (100%) |
| Parsed headings matched | 151/193 | 18/20 |
| Parsed picture text matched | 14/191 | 10/99 |
| Page coverage | 48/48 | 37/38 |
| Exact duplicate raw text extras | 0 | 1 |
| Source items/cells flagged | 219 | 91 |
| Table cells matched | 55/55 | No tables |

The threat report's review flags fell from 243 to 219. This is improved
evaluation normalization, not a change to chunks. Item text match is a
coverage proxy relative to Docling's parsed data, not OCR accuracy, semantic
quality or retrieval accuracy. All table cells matching does not prove the
meaning of visual highlights or relations is preserved.

CyberSafety physical page 4 is a contents page. Its absence from answer
retrieval is acceptable. Physical pages 1 and 38 are covers with publisher
branding; the actual duplicate records still need inspection.

Prior source-verified 15-chunk semantic review of the threat report:
coherence 4.13/5, context completeness 3.80/5, information preservation
4.13/5, boundary quality 3.93/5, table integrity 2.00/5 (one sample),
citation accuracy 4.73/5. These are diagnostic sample scores, not corpus-wide
or retrieval metrics. CyberSafety semantic review remains pending.

## Objective

Do not rerun OCR or HybridChunker. Separate substantive retrieval candidates
from document navigation/branding, flag uncertain chunks, and restore two
source-verified visual annotations. Keep all baseline artifacts intact.

## Files and workflow

- scripts/prepare_retrieval_chunks.py: policy-driven post-processing CLI.
- data/evaluation/chunking/retrieval_policy.json: source-specific approved
  page roles, visual annotations, and manual review rules. Rules are tied to
  the full PDF SHA-256 rather than file name alone.

The script verifies the extraction identity, successful full-document
manifest, matching structural evaluation, counts, token configuration
and source metadata. It reuses the existing BGE tokenizer solely for
the local 384-token estimate; Gemini is still the planned embedding model.

Three mutually exclusive statuses:
- candidate: eligible to be considered for answer retrieval. This is not
  automatic production publication or a semantic-quality guarantee.
- non_answer: all original pages belong to explicitly reviewed cover,
  contents, divider or bibliography pages. Preserve for audit; a separate
  navigation/metadata search could use them later.
- review: mixed answer/non-answer pages, short chunks (under 32 local tokens),
  exact same context and provenance duplicates, unresolved targeted citation
  issues or token-budget violations. Review and approve before publication;
  do not delete solely because a chunk is short, duplicated, or picture-derived.

A source-specific visual correction applies only if its page and textual anchor
match exactly one existing chunk. Confirm a known standalone OCR suffix in both
raw and contextualized text before removing it from the derived retrieval text.
If it is absent, flag for review rather than guessing. The two approved
annotations record that page 17 highlights Payment Processing Systems
(Case 2) and page 22 highlights Core Banking Systems (Case 7).
The previous page 40/41 provenance concern remains queued for manual review.

The original content, raw text, token count and provenance are never edited.
The nested retrieval object holds the derived retrieval.text, recalculated
local token count, status, reasons, changes and visual annotation provenance.
An eventual database ingestion must map the approved retrieval.text to BOTH
embedding input and searchable/citable stored content, not mix one text for
embedding and another for retrieval.

## Run from the project root (Windows CMD)

Copy the files into the locations listed above. Use the existing working
Docling environment. No new package is required.

```cmd
for /f "delims=" %F in ('dir /s /b data\processed\docling\chunking_report.json') do .venv-docling\Scripts\python.exe -m scripts.prepare_retrieval_chunks --chunk-dir "%~dpF."
```

Only the previously evaluated hybrid-384 runs are expected. If additional
chunking experiments exist, select the two directories explicitly instead
of running the glob. Inside a batch file use %%F.

Each existing chunk directory gains retrieval-v1/ containing:
- retrieval_candidates.jsonl
- review_required.jsonl
- non_answer_chunks.jsonl
- review_queue.csv
- retrieval_preparation_report.json

The three JSONL counts always sum to the original accepted chunk count.
The output directory is published atomically; existing output is not
overwritten. Use --output-dir for a new attempt. --evaluation-dir can point
to the matching evaluation folder if its name is not evaluation-v2.

## Validation and next gate

Source-page role verification used the PDFs matching the reported SHA-256
and page count. The threat report page 47 has institutional descriptions and
is deliberately not excluded as a cover. No blanket picture-text filter
is applied; images can contain critical instructions.

Python syntax/CLI and a test on the supplied 15 threat-report CSV sample
passed using a mock tokenizer. In that test, chunks 2, 161 and 166 were
non-answer, 19 and 144 queued for review, and 67/78 received their verified
visual annotations after removing the reviewed OCR suffixes. The mock token
counts are not real BGE token counts. Full JSONL artifacts, extraction
JSON and the installed tokenizer are on the user's Windows computer, so
final counts and budget validation require the commands above.

Next: inspect both new preparation reports and review queues. Review the
remaining visual content and real short-chunk examples rather than assuming
that 100% parsed body-text coverage proves semantic completeness. Approve
or repair held candidates, document remaining limitations, and test Gemini
embeddings and retrieval with a fixed independently labelled question set.
Do not claim all picture meaning has been captured by two annotations.

## Technical concepts

- Retrieval candidate filtering and metadata classification
- Non-destructive post-processing and immutable baseline artifacts
- Source-aware policy configuration and SHA-256 data lineage
- Content/provenance-aware duplicate detection
- Precision-oriented filtering; short content is not inherently irrelevant
- Human-in-the-loop review and visual layout interpretation
- Contextual enrichment, exact-anchor matching and provenance preservation
- Token recounting after content changes; no silent truncation
- Quality gate versus actual semantic/retrieval accuracy
- Atomic output publication and reproducible run hashes

No OCR, VLM, Gemini, database or Redis calls are made by this module.
