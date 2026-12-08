# CyberShield AI — OCR evaluation checkpoint

## Status
Four reference files were transcribed directly from the rendered source PDF, not copied from PaddleOCR predictions. The source SHA-256 matches all four supplied prediction JSON files. PDF pages use one-based physical page numbering (printed page numbers differ).

## Reference scope
- Preserve meaningful text, reading order, original spelling, punctuation (straight ASCII quotation marks for the quoted word on page 25), diagram labels, readable screenshot text and printed page numbers.
- Do not complete sentences cut off by page boundaries.
- Page 7: omit decorative binary sequences and background illustration lettering.
- Page 30: include readable card diagram labels and the clearly readable example number; omit blurry card microtext, signatures, and miniature expiry/name/security-code values. Labels have a fixed top-to-bottom order; diagrams can have multiple legitimate reading orders.
- Page 32: include readable URL and tab text; omit browser navigation icons.
- Raw predictions are not filtered to match these exclusions: extra OCR output is counted as insertion errors. Thus the metrics measure end-to-end meaningful text extraction, including order and noise, rather than pure glyph recognition.
- References are a first manually transcribed evaluation set, not independently adjudicated by a second annotator.

## Results
Engine: PaddleOCR 3.8.0, PP-OCRv5, Paddle runtime 3.2.0, CPU, 300 DPI.

| PDF page | Type | CER | WER | Critical fields | Render + OCR (s) |
|---|---|---:|---:|---:|---:|
| 7 | General text | 14.74% | 14.66% | 2/2 | 25.13 |
| 25 | Email fraud | 2.88% | 4.58% | 2/2 | 25.93 |
| 30 | Diagram and text | 9.99% | 13.17% | 4/4 | 37.91 |
| 32 | Screenshot and text | 5.14% | 7.56% | 3/3 | 47.07 |
| Total (micro) | 4 pages | 7.25% | 9.22% | 11/11 | 136.04 |

The measured edit distances are 367/5059 reference characters and 78/846 reference words. The calculation uses NFC Unicode normalization, whitespace collapse, case and punctuation preservation, character/word Levenshtein edit distance, micro aggregation, and case-sensitive substring checks for the manifest's critical fields. The results JSON is a separate baseline artifact, calculated independently of the user's local evaluation script (which was not available here). Differences in normalization or aggregation may lead to different local scores.

Mean OCR confidence is a model estimate, not observed accuracy. Critical-field presence does not verify exact meaning, completeness or diagram relationships. These four pages are a small pilot and do not establish production readiness.

## Reproduce in the existing Windows project
1. Extract the ZIP to the CyberShield_AI repository root. Do not replace existing scripts, manifest, or OCR prediction outputs.
2. Run `dir data\evaluation\ocr\ground_truth\*.txt` and `type data\evaluation\ocr\manifest.json`. Confirm the four paths match.
3. Ensure `jiwer` is listed in requirements.txt (installed version: 4.0.0). If missing, install using `uv pip install -r requirements.txt` after adding `jiwer==4.0.0`.
4. Set OCR_DIR to the real directory containing the previously generated page prediction JSON files. Check `echo %OCR_DIR%` and `dir "%OCR_DIR%."` (the dot handles a trailing backslash).
5. Run:
   ```cmd
   uv run --no-project python -m scripts.evaluate_dataset --manifest data/evaluation/ocr/manifest.json --engine paddleocr --predictions-dir "%OCR_DIR%."
   ```
6. Inspect the actual report and compare with the supplied independent baseline; reconcile normalization and aggregation before recording differences.

## Concepts covered
- OCR ground truth and independent annotation
- Dataset manifest and reproducibility via source hash
- Character Error Rate (CER) and Word Error Rate (WER)
- Levenshtein distance (substitution, deletion, insertion)
- Unicode NFC and whitespace normalization
- Micro vs macro aggregation
- Critical field exact substring recall
- Confidence vs empirical accuracy
- Reading order reconstruction and layout noise
- Document rendering and OCR latency

## Next step
Retain PaddleOCR as a baseline. Fix reading order/layout reconstruction and compare the result (or a layout-aware parser such as Docling) on the same frozen references. Add more independently annotated pages, including unseen documents. Evaluate visual relationships separately; OCR alone does not understand diagram arrows or visual meaning. GPU monitoring remains deferred. After evaluating extraction, proceed to chunking, embeddings and retrieval. The original PDF is source material, and its security recommendations are not automatically current or validated advice.
