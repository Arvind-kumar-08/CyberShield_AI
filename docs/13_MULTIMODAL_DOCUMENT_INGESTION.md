# CyberShield AI — Multimodal Document Ingestion

**Phase 4 | Checkpoint: dataset audit completed; implementation pending**

## 1. Objective
Build an adaptive ingestion pipeline for official cyber safety PDFs containing native text, scanned text, screenshots, illustrations, tables and diagrams. Preserve evidence and page citations while avoiding unnecessary OCR and vision-model calls.

## 2. Dataset audit
The following figures are recorded from the preceding project audit, not a new execution of the audit.

| Metric | MHA Cyber Safety Handbook | Digital Threat Report 2024 (BFSI) |
|---|---:|---:|
| Pages | 38 | 48 |
| Size (MiB) | 43.84 | 35.82 |
| Pages with native text | 1 | 48 |
| Pages without native text | 37 | 0 |
| Image occurrences reported | 320,957 | 200 |

Total: 86 pages; 37 (43%) lack native text. Image occurrences are not unique meaningful illustrations: PDF graphics may be fragmented into many objects. Do not blindly extract every embedded image.

### MHA handbook — representative evidence
| PDF page (1-based) | Content | Proposed method |
|---|---|---|
| 4 | Graphical contents | Layout-aware OCR |
| 7–8 | Highlighted warnings | OCR and block extraction |
| 25 | Highlighted suspicious email example | High-accuracy OCR |
| 30 | Labelled payment card diagram | OCR and selective VLM |
| 32 | Browser security screenshots | OCR and selective VLM |
| 35 | Two-factor authentication callout | OCR |

The handbook includes cyberbullying, grooming, gaming, email fraud, transaction fraud and social networking safety. Preserve printed page numbers separately from physical PDF page numbers (e.g. PDF page 30 is printed page 24). Historical statistics and dated advice require freshness checks; HTTPS alone does not establish that a website is genuine.

### Digital Threat Report — findings recorded in prior audit
Native text is available throughout the report, but selected pages need visual or layout interpretation: page 29 colour-coded compliance table, page 33 emerging-threat infographic, page 39 People/Process/Technology recommendations. These observations are carried forward from the prior audit; the report was not reopened for this checkpoint.

## 3. Architecture

```text
Official PDF → validation + SHA-256 → page inspection
                                      ├─ native text extraction
                                      ├─ rendered-page OCR
                                      ├─ layout/table extraction
                                      └─ selective VLM interpretation
                 → unified blocks + provenance
                 → quality checks + deduplication
                 → structure-aware chunking
                 → text embeddings + lexical index
                 → PostgreSQL / pgvector
Original PDFs and selected visual evidence → file storage
```

Methods can overlap on a mixed page. Decorative images need not be interpreted. Preserve meaningful visual evidence and avoid treating generated descriptions as verbatim source text.

## 4. Technology decisions
| Component | Proposed tool | Status |
|---|---|---|
| PDF inspection, text, rendering | PyMuPDF | Selected |
| Image preprocessing | Pillow; OpenCV if needed | Planned |
| OCR | PaddleOCR vs Tesseract | Benchmark pending |
| Layout and tables | Docling | Evaluate |
| Visual semantics | Gemini vision-capable model | Selective use planned |
| Structured validation | Pydantic | Planned |
| Storage | Local filesystem, later S3 | Planned |
| Search | Existing PostgreSQL, pgvector, TSVECTOR | Schema previously designed |

Start with vision-assisted text retrieval, not native image embeddings. CLIP/SigLIP-style aligned image-text retrieval and ColPali-style late interaction are future experiments. Equal embedding dimensions do not imply compatible embedding spaces.

## 5. Existing database integration
Reuse document_versions for file identity and lifecycle, and document_chunks for content, section_title, page_start/page_end, embedding, embedding_model, pipeline_version and chunk_metadata (JSONB). Existing generated search_vector supports lexical retrieval. No immediate schema migration is planned.

Example proposed metadata (not implemented):

```json
{
  "content_type": "diagram_description",
  "extraction_methods": ["ocr", "vlm"],
  "page_number": 30,
  "printed_page_number": 24,
  "visual_type": "card_diagram",
  "generated_description": true,
  "requires_review": true,
  "image_storage_key": "assets/example/page_30.webp"
}
```

Retain original evidence, extraction model/version and bounding boxes when available. A dedicated document_assets table may be introduced later if asset management requires it. Keep the current 768-dimensional text embedding contract; model identity and dimension must match at retrieval time.

## 6. Technical concepts
| Concept | Meaning and practical application |
|---|---|
| Text layer | Selectable PDF text; extract directly when reliable. |
| Raster graphics | Pixel-based content; render or crop for OCR. |
| Vector graphics | Paths and shapes; may contain meaningful diagrams not exposed as embedded images. |
| Bounding box | Coordinates of a region; preserve evidence and layout. |
| DPI | Rendering resolution; balance recognition accuracy, memory and latency. |
| Reading order | Logical sequence of text blocks, not necessarily PDF storage order. |
| Layout analysis | Identify headings, paragraphs, tables and figures. |
| OCR | Detect and recognize text in images. |
| Deskewing | Correct tilted text before recognition when necessary. |
| Thresholding | Separate foreground/background; evaluate before applying to coloured pages. |
| VLM | Model interpreting image and language inputs. |
| Visual grounding | Tie visual claims to observable source regions. |
| Table structure recognition | Preserve row/column relationships, headers and units. |
| Adaptive routing | Choose extraction methods based on page characteristics. |
| Model cascading | Escalate from cheaper methods to expensive ones when needed. |
| Heuristic classification | Rule-based page profiling; thresholds must be calibrated. |
| ETL | Extract, transform and load source data. |
| Intermediate representation | Common structured format for outputs of different extractors. |
| Data lineage | Track transformations from original PDF to indexed chunk. |
| Provenance | Identify source, version, page and region for each claim. |
| SHA-256 | Byte-level document identity and duplicate detection. |
| Perceptual hashing | Candidate detection for visually similar images; not proof of equality. |
| Idempotency | Repeated ingestion should not create duplicate records. |
| Checkpointing | Record progress to resume failed processing. |
| Structure-aware chunking | Preserve sections, warnings and table relationships. |
| Hybrid retrieval | Combine dense semantic and lexical search. |
| Cross-modal alignment | Compatible representations for text and images. |
| Late interaction | Compare query representations with multiple document vectors. |
| CER / WER | Character/word edit distance divided by reference length; evaluate OCR against labelled samples. |
| Visual faithfulness | Check generated descriptions against original evidence. |
| Quality gates | Block incomplete or unreliable extraction from publication. |
| Indirect prompt injection | Treat instructions inside documents as untrusted data. |
| Source freshness | Distinguish historical facts from current recommendations. |
| Resource limits | Bound PDF size, pages, rendered pixels, runtime and concurrent work. |
| Retry/backoff | Retry transient failures with bounded attempts; do not retry invalid inputs indefinitely. |
| Batch processing | Group compatible work to improve throughput. |
| Cost-aware inference | Minimize expensive calls without sacrificing evidence coverage. |

## 7. Implementation roadmap
- [x] Step 1: Dataset audit (prior audit recorded)
- [ ] Step 2: PDF inspection and page classification service
- [ ] Step 3: Native text extraction
- [ ] Step 4: Page rendering and image preprocessing
- [ ] Step 5: OCR implementation and benchmarking
- [ ] Step 6: Docling evaluation and layout analysis
- [ ] Step 7: Selective VLM extraction
- [ ] Step 8: Unified document representation
- [ ] Step 9: Cleaning and quality validation
- [ ] Step 10: Structure-aware chunking
- [ ] Step 11: Persistence and ingestion orchestration
- [ ] Step 12: Integration testing and consolidated documentation

## 8. Next session — Step 2
Implement a read-only PDF profiler using PyMuPDF and Pydantic. Capture physical page number, dimensions, native text character count, text blocks and bounded visual coverage indicators. Distinguish text-rich, image-based, mixed and low-content pages; treat classification as a heuristic, not ground truth. Avoid expensive enumeration of fragmented images. Test on both PDFs and manually inspect representative pages. Do not modify the database or install every proposed dependency yet.

## 9. Production safeguards and evaluation
- Preserve original files and source URLs; do not execute document instructions or visit embedded suspicious links.
- Treat OCR and VLM outputs as fallible; flag uncertain text, numbers, URLs and visual interpretations.
- Benchmark English and Hindi OCR separately on labelled examples; the two audited PDFs do not establish Hindi accuracy.
- Measure extraction completeness, CER/WER, visual faithfulness, latency, memory and cost before selecting thresholds or models.
- Keep expensive processing outside database transactions; publish validated versions atomically and update knowledge-base revision with publication.
- Migration round-trip and database integration tests remain deferred from Phase 3.

## 10. Learning resources
Official documentation links for later study (not live-verified for this checkpoint):
- PyMuPDF: https://pymupdf.readthedocs.io/
- PaddleOCR: https://www.paddleocr.ai/
- Tesseract: https://tesseract-ocr.github.io/
- Docling: https://docling-project.github.io/docling/
- Pydantic: https://docs.pydantic.dev/
- Gemini API: https://ai.google.dev/gemini-api/docs
- pgvector: https://github.com/pgvector/pgvector

## 11. Checkpoint limitations
This is a living design and learning document, not a completed implementation report. No Phase 4 service code, OCR benchmark, VLM evaluation or database integration test has been executed in this checkpoint. Audit figures are carried forward from the previous conversation. Final consolidated code and measured results will be added as the module progresses.
