# CyberShield AI — Document Extraction and OCR Evaluation

**Checkpoint:** 9 December 2026  
**Status:** PaddleOCR and Docling pilot evaluations completed; Docling selected as the provisional default for layout-rich documents. Production integration and full-document validation remain pending.

This document follows the earlier design in `13_MULTIMODAL_DOCUMENT_INGESTION.md`. It records the experiments actually reported in the project, their results, the decision, and the technical concepts for future study.

## 1. Objective

CyberShield AI ingests official cyber-safety resources to build a retrieval-augmented generation (RAG) knowledge base. Some PDFs are born digital; others are scanned or contain charts, screenshots, illustrations and text mixed with graphics. We need accurate text and meaningful structure so later chunks retain context and support page-level citations.

The pilot asks: does a layout-aware document extraction pipeline improve the accuracy of the existing PaddleOCR pipeline on representative pages?

## 2. Pipeline and experimental setup

### PaddleOCR baseline

```mermaid
flowchart TD
    A[Source PDF] --> B[Render at 300 DPI]
    B --> C[PaddleOCR detection and recognition]
    C --> D[Regions and recognized text]
    D --> E[JSON predictions]
    E --> F[Ground-truth evaluation]
```

- PDF rendering: PyMuPDF.
- OCR engine: PaddleOCR 3.8.0, PP-OCRv5; Paddle runtime 3.2.0.
- CPU execution at 300 DPI; GPU benchmarking deferred after a CUDA/cuDNN dependency problem.
- Each prediction includes text, page number, source SHA-256, region boxes, confidence and timing information.
- The existing implementation can recognize words accurately while still producing ordering errors and decorative text noise.

### Docling experiment

```mermaid
flowchart TD
    A[Source PDF] --> B[PDF parsing and full-page OCR]
    B --> C[Layout analysis]
    C --> D[Table structure and reading order]
    D --> E[DoclingDocument]
    E --> F[Plain text]
    E --> G[Markdown]
    E --> H[Structured JSON]
    F --> I[Ground-truth evaluation]
```

Experiment configuration from the implementation steps:

- Separate Python 3.12 environment, `.venv-docling`, created with uv to preserve the PaddleOCR environment.
- Docling with RapidOCR and ONNX Runtime backend; English OCR, CPU, four threads, full-page OCR and table structure enabled.
- Initialize the converter once and convert selected one-based physical PDF pages.
- Export plain text for CER/WER, Markdown for structural inspection, original Docling JSON for metadata/provenance.
- Include picture text and page furniture in evaluation text where supported, because the reference contains readable in-picture text and printed page numbers.
- Actual installed package versions and Docling rendering resolution must be recovered from the experiment metadata or `requirements-docling.txt`; they were not included in the pasted result.

This is an end-to-end pipeline comparison, not a controlled comparison of two identical OCR models: rendering, OCR backend, ordering and structural processing differ.

## 3. Ground-truth dataset

Source: `CyberSafety.pdf`, the image-heavy 38-page cyber-safety handbook.
SHA-256: `e9dff11c3d63a03ee5244309ac04233cc9efbbb74d1536edefb6acfb59786bc4`

| Physical PDF page | Content type | Reference file |
|---|---|---|
| 7 | General text | `cyber_safety_page_07.txt` |
| 25 | Email fraud | `cyber_safety_page_25.txt` |
| 30 | Diagram and text | `cyber_safety_page_30.txt` |
| 32 | Screenshot and text | `cyber_safety_page_32.txt` |

References were manually transcribed from the rendered PDF independently of prediction text. Preserve meaningful prose, original spelling, punctuation, reading order, readable figure labels, screenshot text and printed page numbers. Exclude decorative binary patterns, browser controls and unreadable diagram microtext. Raw predicted extra text counts as insertions. No second annotator adjudication was performed.

Both engines were evaluated using the same reference text and local dataset evaluation script. Four pages are a pilot, not a representative benchmark for all documents, languages, tables or forms.

## 4. Evaluation metrics

### Character error rate (CER)

CER = (character substitutions + deletions + insertions) / number of reference characters.

### Word error rate (WER)

WER = (word substitutions + deletions + insertions) / number of reference words.

Both are based on Levenshtein edit distance. Lower is better; rates may exceed 100% if insertions are sufficiently numerous. A high confidence score is not a substitute for accuracy measured against labelled text.

The independent PaddleOCR baseline used Unicode NFC normalization, whitespace collapsing, case and punctuation preservation and micro aggregation. Local PaddleOCR output matched that baseline. Keep the same evaluator and normalization for future comparisons.

Micro average sums the error counts and reference lengths before division, rather than averaging page percentages. The supplied Docling console output reports aggregate CER and WER; the underlying counts were not supplied.

### Additional measures

- Critical-field recall: exact normalized substring matches for selected terms, identifiers and strings. Does not prove all information is accurate.
- Latency: report pipeline conversion time per page, separately from initial model loading and export/disk I/O. Document the timing boundaries.
- Layout quality: check reading order, headings, paragraphs and source page locations.
- Table quality: evaluate grid/cell structure using dedicated labelled table samples.
- Visual faithfulness: verify generated visual interpretations against original images; OCR metrics alone do not establish diagram understanding.

## 5. Measured comparative results

The values below are copied from the user's successfully executed local evaluations. PaddleOCR's baseline also matched the independent calculation from the uploaded prediction files. Docling values are from the supplied console output; the full Docling JSON report and predictions were not provided.

| PDF page | PaddleOCR CER | Docling CER | PaddleOCR WER | Docling WER |
|---|---:|---:|---:|---:|
| 7 | 14.74% | 3.32% | 14.66% | 3.45% |
| 25 | 2.88% | 0.13% | 4.58% | 0.38% |
| 30 | 9.99% | 3.26% | 13.17% | 4.12% |
| 32 | 5.14% | 1.00% | 7.56% | 3.11% |
| **Dataset** | **7.25%** | **1.72%** | **9.22%** | **2.60%** |

### Aggregate improvement

| Metric | Absolute decrease | Relative error reduction |
|---|---:|---:|
| CER | 5.53 percentage points | 76.28% |
| WER | 6.62 percentage points | 71.80% |

Relative reduction = (baseline rate − new rate) / baseline rate × 100. Values use the rounded aggregate rates above.

| Other metrics | PaddleOCR | Docling |
|---|---|---|
| Critical fields | 11/11 in independent baseline | Not reported |
| Mean render + OCR time | 34.01 s/page | Not reported; measure full pipeline time |
| Reading order | Errors observed | Lower text error rates; inspect independently |
| Table structure | Not implemented in baseline | Enabled; accuracy not tested |
| Diagram semantics | Not established | Not established |
| GPU performance | Not measured | Not measured |

## 6. Interpretation and engineering decision

Docling achieved lower CER and WER on all four pages. The largest absolute reductions occurred on pages 7 and 30, both of which had substantial errors in the baseline. Page 25 is the lowest-error page in the Docling pilot.

The results support selecting **Docling as the provisional preferred extractor for scanned and layout-rich PDFs**. Keep PaddleOCR as an available fallback/reference implementation, rather than deleting working code. Use native text extraction for reliably text-rich simple pages when appropriate; validate mixed pages before choosing a routing policy.

This is not a claim that Docling is universally faster, more accurate on every PDF or able to understand all embedded images. Before production publication, test full documents, verify critical fields, inspect output structures and run on the digital-threat report. Evaluate actual tables and additional languages separately.

## 7. Reproduction on Windows

Run commands from the CyberShield_AI repository root.

### Dependency setup

```cmd
uv venv .venv-docling --python 3.12
uv pip install --python .venv-docling\Scripts\python.exe docling onnxruntime
.venv-docling\Scripts\python.exe -c "import onnxruntime as ort; print(ort.__version__); print(ort.get_available_providers())"
uv pip freeze --python .venv-docling\Scripts\python.exe > requirements-docling.txt
```

The actual first run failed with `onnxruntime is not installed`. Installing it into the dedicated environment resolved the reported blocker. Record the resolved versions using the freeze file. Do not change the working PaddleOCR dependencies during this experiment.

### Generate predictions

```cmd
echo %OCR_DIR%
.venv-docling\Scripts\python.exe -m scripts.run_docling --file "data/raw/CyberSafety.pdf" --pages 7 25 30 32 --ocr-dir "%OCR_DIR%."
```

The experiment uses the previously generated PaddleOCR predictions to resolve the existing filename convention. The source hash protects against evaluating predictions from a different PDF. Store Docling outputs separately from PaddleOCR.

### Run evaluation

With the original project virtual environment active:

```cmd
uv run --no-project python -m scripts.evaluate_dataset --manifest data/evaluation/ocr/manifest.json --engine docling --predictions-dir data/evaluation/ocr/predictions/docling
```

The local report printed by the successful run is:
`data/evaluation/ocr/results/docling_evaluation.json`.

### File roles

| Path | Responsibility |
|---|---|
| `scripts/run_ocr.py` | PaddleOCR experiment runner |
| `app/services/ingestion/ocr/paddle_engine.py` | PaddleOCR engine |
| `scripts/run_docling.py` | Docling experiment runner |
| `scripts/evaluate_ocr.py` | CER/WER calculation |
| `scripts/evaluate_dataset.py` | Manifest-driven multi-page evaluation |
| `data/evaluation/ocr/manifest.json` | Ground-truth cases and critical fields |
| `data/evaluation/ocr/ground_truth/` | Manually transcribed references |
| `data/evaluation/ocr/predictions/docling/` | Docling evaluation predictions |
| `data/processed/docling/<source_hash>/` | Plain text, Markdown and original structured JSON |
| `data/evaluation/ocr/results/` | Evaluation reports |

No local repository code was modified by this report. Paths and configuration describe the previously supplied implementation; inspect the local files for actual current values.

## 8. Technical concepts for study

| Concept | What it means and why we used it |
|---|---|
| Native PDF text layer | Selectable text embedded in a PDF; avoid unnecessary OCR where reliable. |
| Rasterization, DPI | Convert PDF pages to pixels; resolution affects accuracy, memory and latency. |
| OCR text detection and recognition | Find image text regions, then convert crop contents into characters/words. |
| Bounding boxes | Region coordinates retain layout and link evidence to page images. |
| Reading order | Logical sequence of extracted elements; wrong order disrupts meaning and chunking. |
| Layout analysis | Identify headings, paragraphs, figures and other semantic blocks. |
| Table structure recognition | Recover cells, rows, columns and header relationships. |
| DoclingDocument | Structured intermediate representation with text, tables, pictures and available provenance. |
| RapidOCR | OCR backend used by the Docling experiment. |
| ONNX | Portable representation for ML computation graphs. |
| ONNX Runtime | Executes compatible ONNX models using available execution providers. |
| CPU vs GPU inference | Hardware execution choices; accuracy and throughput must be empirically tested. |
| Pipeline initialization/model reuse | Avoid repeated model loading for each page; separate cold-start timings. |
| Dependency isolation | A separate environment avoids experimental package changes breaking existing engines. |
| Reproducibility | Record versions, configuration, input hash and dataset identity. |
| SHA-256/content identity | Stable fingerprint of source bytes for deduplication and matching results to inputs. |
| Ground truth | Independently labelled reference against which outputs are compared. |
| Dataset manifest | Specifies cases, paths, page IDs and important fields. |
| Levenshtein edit distance | Minimum substitutions, deletions and insertions for transforming one sequence into another. |
| CER/WER | Normalized edit distance over characters/words. |
| Normalization | Consistent treatment of Unicode and whitespace; changing it changes metric meaning. |
| Micro vs macro aggregation | Micro weights by reference length; macro averages per-case rates. |
| Critical-field recall | Detect whether specific important strings survive extraction. |
| Confidence calibration | Model confidence scores should not be equated with observed accuracy. |
| Comparative evaluation | Hold references and scoring constant while testing pipeline alternatives. |
| Latency measurement | Capture processing duration with clear timing boundaries. |
| Provenance and data lineage | Trace every extracted block and chunk to original document/version/page. |
| Adaptive routing and fallback | Select extraction mode based on document properties and quality; retain safe recovery paths. |
| Structure-aware chunking | Use headings, paragraphs, tables and semantic boundaries to form useful retrieval units. |
| Visual faithfulness | Distinguish source-observed text from generated visual descriptions. |
| Indirect prompt injection | Treat document text and embedded instructions as untrusted input, not instructions to execute. |

## 9. Next implementation phase — structured chunking

Use the Docling output as an input to a unified block representation. Preserve document identity, section title, original physical page ranges, extraction method/version and content type. Attach bounding boxes or asset references when available. Do not generate descriptions of pictures unless separately supported and verified.

Proposed flow:

```mermaid
flowchart TD
    A[Parsed document] --> B[Normalize structured blocks]
    B --> C[Structure-aware chunking]
    C --> D[Chunk metadata and citations]
    D --> E[Token-aware text embeddings]
    E --> F[PostgreSQL pgvector]
    D --> G[Lexical search index]
```

Plan:
1. Verify Docling outputs on the complete handbook and selected Digital Threat Report pages.
2. Define the unified extracted-block contract and extraction-quality gates.
3. Implement structure-aware, token-aware chunking (compare with a simple baseline; choose sizes experimentally).
4. Preserve table and figure captions without inventing semantic interpretations.
5. Evaluate retrieval with representative cyber-safety questions before selecting embedding models.
6. Store chunks with the existing database schema; preserve the 768-dimensional vector contract unless an explicit migration is required. Never mix independent embedding spaces merely because dimensions match.
7. Implement indexing, hybrid retrieval, reranking, response synthesis and evaluation later.

## 10. References and study resources

- Docling: https://docling-project.github.io/docling/
- Pipeline options: https://docling-project.github.io/docling/reference/pipeline_options/
- Document representation: https://docling-project.github.io/docling/reference/docling_document/
- PaddleOCR: https://www.paddleocr.ai/
- ONNX Runtime: https://onnxruntime.ai/
- JiWER: https://github.com/jitsi/jiwer
- PyMuPDF: https://pymupdf.readthedocs.io/

## 11. Checkpoint

- [x] PaddleOCR CPU baseline
- [x] Manual four-page reference dataset
- [x] Local PaddleOCR CER/WER verification
- [x] Docling experiment and ONNX Runtime dependency fix
- [x] Local Docling CER/WER evaluation
- [x] Comparison and provisional extractor selection
- [ ] Full-document and unseen-document validation
- [ ] Docling latency and critical-field recall verification
- [ ] Dedicated table and visual extraction evaluation
- [ ] Unified production extraction service and quality gates
- [ ] Chunking, embedding and retrieval pipeline

**Decision:** Move forward with Docling as the primary candidate for the next phase, while retaining PaddleOCR as a baseline and fallback. Do not treat this four-page pilot as a production release gate on its own.
