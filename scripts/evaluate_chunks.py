"""Offline chunk diagnostics and a reproducible manual review sheet."""
import argparse
import csv
import hashlib
import json
import random
import re
import html
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory


SCORES = (
    "coherence", "context_completeness", "information_preservation",
    "boundary_quality", "table_integrity", "citation_accuracy",
)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_jsonl(path):
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def normalize(text):
    text = html.unescape(text)

    text = re.sub(
        r"\\([*_`#\[\]{}()|\\])",
        r"\1",
        text,
    )

    text = unicodedata.normalize("NFKC", text)

    return " ".join(text.casefold().split())


def contains(haystack, needle):
    # Avoid matching short cell values inside longer words/numbers.
    return bool(needle and re.search(
        r"(?<!\w)" + re.escape(needle) + r"(?!\w)", haystack
    ))


def pages_of(item):
    return {p["page_no"] for p in item.get("prov", [])}


def percentage(numerator, denominator):
    return round(100 * numerator / denominator, 2) if denominator else None


def percentile(values, p):
    values = sorted(values)
    if not values:
        return None
    pos = (len(values) - 1) * p
    lo = int(pos)
    hi = min(lo + 1, len(values) - 1)
    return round(values[lo] + (values[hi] - values[lo]) * (pos - lo), 2)


def text_category(item, items):
    if (
        item.get("content_layer") == "furniture"
        or item.get("label") in {"page_header", "page_footer"}
    ):
        return "furniture"
    if item.get("label") in {"title", "section_header"}:
        return "heading"
    if item.get("label") == "caption":
        return "caption"
    parent = item.get("parent") or {}
    visited = set()
    while (ref := parent.get("$ref")) in items and ref not in visited:
        visited.add(ref)
        ancestor = items[ref]
        if ancestor.get("content_layer") == "furniture":
            return "furniture"
        if ancestor.get("label") == "picture":
            return "picture_text"
        parent = ancestor.get("parent") or {}
    return "body_text"


def write_csv(path, fields, rows):
    # UTF-8 BOM makes exported Hindi/English text readable in Windows Excel.
    # Escape potential spreadsheet formulas from untrusted document content.
    def safe(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        if isinstance(value, str) and value.startswith(("\t", "\r", "\n")):
            return "'" + value
        return value

    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: safe(row.get(field, "")) for field in fields})


def make_sample(chunks, sample_size, seed):
    """Include difficult cases first, then a seeded random sample."""
    if not chunks:
        return []
    selected = {}
    candidates = [
        min(chunks, key=lambda c: c["token_count"]),
        max(chunks, key=lambda c: c["token_count"]),
    ]
    for label in ("table", "picture", "caption"):
        candidates.append(next((
            c for c in chunks if label in c["metadata"]["item_labels"]
        ), None))
    candidates.append(next((
        c for c in chunks if len(c["metadata"]["page_numbers"]) > 1
    ), None))
    remaining = chunks.copy()
    random.Random(seed).shuffle(remaining)
    for chunk in candidates + remaining:
        if chunk is not None and len(selected) < sample_size:
            selected[chunk["chunk_index"]] = chunk
    return list(selected.values())


def evaluate(document_dir, chunk_dir, output_dir, sample_size=15, seed=42):
    if output_dir.exists():
        raise FileExistsError(f"Evaluation already exists: {output_dir}")

    manifest = load_json(document_dir / "manifest.json")
    chunk_report = load_json(chunk_dir / "chunking_report.json")
    document_bytes = (document_dir / "document.json").read_bytes()
    chunks = load_jsonl(chunk_dir / "chunks.jsonl")
    rejected = load_jsonl(chunk_dir / "rejected.jsonl")

    # Confirm these are the same full extraction and chunking run.
    if manifest["status"] != "success" or not manifest["full_document"]:
        raise ValueError("Expected a successful full-document extraction")
    if manifest["source_sha256"] != chunk_report["source_sha256"]:
        raise ValueError("Source hash mismatch")
    if hashlib.sha256(document_bytes).hexdigest() != chunk_report["extraction_json_sha256"]:
        raise ValueError("Docling JSON hash mismatch")
    doc = json.loads(document_bytes)
    if len(chunks) != chunk_report["accepted_chunks"] or len(rejected) != chunk_report["rejected_chunks"]:
        raise ValueError("Chunk counts do not match chunking report")

    expected_pages = set(range(1, manifest["source_page_count"] + 1))
    if (
        {int(p) for p in doc["pages"]} != expected_pages
        or set(manifest["processed_pages"]) != expected_pages
    ):
        raise ValueError("Extraction page coverage mismatch")

    items = {
        item["self_ref"]: item
        for collection in doc.values() if isinstance(collection, list)
        for item in collection
        if isinstance(item, dict) and "self_ref" in item
    }

    by_ref = defaultdict(list)
    by_page = defaultdict(list)
    valid = []
    issues = []
    seen_indices = set()
    raw_text_groups = defaultdict(list)
    covered_pages = set()
    budget = chunk_report["max_tokens"]

    for chunk in chunks:
        meta = chunk["metadata"]
        idx = chunk["chunk_index"]
        pages = set(meta["page_numbers"])
        refs = set(meta["doc_item_refs"])
        ref_pages = set().union(*(pages_of(items[r]) for r in refs if r in items))
        reasons = []

        if idx in seen_indices:
            reasons.append("duplicate_chunk_index")
        seen_indices.add(idx)

        if not chunk["content"].strip():
            reasons.append("empty_content")
        if not 0 < chunk["token_count"] <= budget:
            reasons.append("invalid_recorded_token_count")
        if meta["source_sha256"] != manifest["source_sha256"] or meta["source_file"] != manifest["source_file"]:
            reasons.append("wrong_source")
        if meta["tokenizer"] != chunk_report["tokenizer"] or meta["max_tokens"] != budget:
            reasons.append("wrong_tokenizer_configuration")
        if chunk["pipeline_version"] != chunk_report["pipeline_version"]:
            reasons.append("wrong_pipeline_version")
        if not refs or refs - items.keys():
            reasons.append("unknown_or_missing_item_refs")
        if not pages or not pages <= expected_pages or pages != ref_pages:
            reasons.append("invalid_page_provenance")
        elif chunk["page_start"] != min(pages) or chunk["page_end"] != max(pages):
            reasons.append("wrong_page_range")

        if reasons:
            issues.append({"chunk_index": idx, "reasons": reasons})
            continue

        valid.append(chunk)
        normalized = normalize(chunk["content"])
        covered_pages.update(pages)
        for ref in refs:
            by_ref[ref].append(chunk)
        for page in pages:
            by_page[page].append(normalized)
        if normalize(chunk["raw_text"]):
            raw_text_groups[normalize(chunk["raw_text"])].append(idx)

    # Coverage is relative to parsed source items, not ground truth OCR.
    text_stats = defaultdict(Counter)
    source_review = []
    source_content_pages = set()
    for item in doc.get("texts", []):
        source_text = normalize(item.get("text", ""))
        if not source_text:
            continue
        category = text_category(item, items)
        if category == "furniture":
            continue
        ref = item["self_ref"]
        pages = pages_of(item)
        source_content_pages.update(pages)

        matching = by_ref[ref]
        # Same-reference raw text may span several chunks.
        joined = normalize(" ".join(
            c["raw_text"] for c in sorted(matching, key=lambda c: c["chunk_index"])
        ))
        candidates = (
            [joined] + [normalize(c["content"]) for c in matching]
            + [text for p in pages for text in by_page[p]]
        )
        matched = any(contains(text, source_text) for text in candidates)

        text_stats[category]["total"] += 1
        text_stats[category]["referenced"] += bool(matching)
        text_stats[category]["text_matched"] += matched
        if not matched:
            source_review.append({
                "category": category,
                "item_ref": ref,
                "pages": ",".join(map(str, sorted(pages))),
                "source_text": item["text"],
                "issue": "normalized_text_not_found",
            })

    # Table-cell presence is only a proxy; row/column alignment needs review.
    table_stats = []
    for table in doc.get("tables", []):
        ref = table["self_ref"]
        pages = pages_of(table)
        source_content_pages.update(pages)
        texts = [normalize(c["content"]) for c in by_ref[ref]]
        cells = [
            cell for cell in table.get("data", {}).get("table_cells", [])
            if normalize(cell.get("text") or "")
        ]
        matched = 0
        for cell in cells:
            if any(contains(text, normalize(cell["text"])) for text in texts):
                matched += 1
            else:
                source_review.append({
                    "category": "table_cell",
                    "item_ref": ref,
                    "pages": ",".join(map(str, sorted(pages))),
                    "source_text": cell["text"],
                    "issue": "cell_text_not_found",
                })
        table_stats.append({
            "item_ref": ref, "pages": sorted(pages),
            "represented": bool(texts), "nonempty_cells": len(cells),
            "matched_cells": matched,
            "cell_match_pct": percentage(matched, len(cells)),
        })

    counts = [c["token_count"] for c in valid]
    duplicates = [ids for ids in raw_text_groups.values() if len(ids) > 1]
    duplicate_extra = sum(len(ids) - 1 for ids in duplicates)
    sample = make_sample(valid, sample_size, seed)
    review_rows = []
    for chunk in sample:
        meta = chunk["metadata"]
        review_rows.append({
            "chunk_index": chunk["chunk_index"],
            "source_file": manifest["source_file"],
            "pages": ",".join(map(str, meta["page_numbers"])),
            "labels": ",".join(meta["item_labels"]),
            "item_refs": ",".join(meta["doc_item_refs"]),
            "recorded_tokens": chunk["token_count"],
            "contextualized_text": chunk["content"],
            "raw_text": chunk["raw_text"],
            "table_integrity": "" if "table" in meta["item_labels"] else "N/A",
        })

    report = {
        "source_file": manifest["source_file"],
        "source_sha256": manifest["source_sha256"],
        "chunking_pipeline": chunk_report["pipeline_version"],
        "tokenizer": chunk_report["tokenizer"],
        "token_budget": budget,
        "token_counts_are": "recorded local tokenizer counts, not Gemini counts",
        "accepted_at_chunking": len(chunks),
        "valid_chunks": len(valid),
        "rejected_at_chunking": len(rejected),
        "invalid_accepted_chunks": len(issues),
        "chunk_issues": issues,
        "token_stats": {
            "min": min(counts, default=None),
            "max": max(counts, default=None),
            "mean": round(mean(counts), 2) if counts else None,
            "p50": percentile(counts, 0.50),
            "p95": percentile(counts, 0.95),
        },
        "page_coverage_pct": percentage(len(covered_pages), len(expected_pages)),
        "pages_without_chunks": sorted(expected_pages - covered_pages),
        "content_pages_without_chunks": sorted(source_content_pages - covered_pages),
        "duplicate_raw_text_extra_chunks": duplicate_extra,
        "duplicate_raw_text_pct": percentage(duplicate_extra, len(valid)),
        "duplicate_chunk_groups": duplicates,
        "text_item_coverage": {
            key: {
                "total": count["total"],
                "referenced": count["referenced"],
                "text_matched": count["text_matched"],
                "text_match_pct": percentage(count["text_matched"], count["total"]),
            }
            for key, count in sorted(text_stats.items())
        },
        "tables": table_stats,
        "source_items_or_cells_to_review": len(source_review),
        "sample_count": len(sample),
        "sample_seed": seed,
        "structural_gate_passed": bool(valid) and not issues and not rejected
            and chunk_report["quality_gate_passed"]
            and all(t["represented"] for t in table_stats),
        "semantic_review_status": "pending",
    }

    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output_dir.parent) as temp:
        staging = Path(temp) / "eval"
        staging.mkdir()
        (staging / "chunk_quality_report.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        write_csv(
            staging / "source_review.csv",
            ["category", "item_ref", "pages", "source_text", "issue"],
            source_review,
        )
        write_csv(
            staging / "semantic_review.csv",
            ["chunk_index", "source_file", "pages", "labels", "item_refs",
             "recorded_tokens", "contextualized_text", "raw_text", *SCORES, "notes"],
            review_rows,
        )
        staging.rename(output_dir)
    return report


def score_review(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    if not rows:
        raise ValueError("No review rows")
    results = defaultdict(list)
    for row in rows:
        for metric in SCORES:
            value = row[metric].strip()
            if metric == "table_integrity" and "table" not in row["labels"].split(","):
                if value.upper() != "N/A":
                    raise ValueError(f"Chunk {row['chunk_index']}: non-table must be N/A")
                continue
            if value not in {"1", "2", "3", "4", "5"}:
                raise ValueError(f"Chunk {row['chunk_index']}: {metric} must be 1–5")
            results[metric].append(int(value))
    return {
        "reviewed_chunks": len(rows),
        "metric_scores": {
            metric: {
                "rated": len(results[metric]),
                "mean": round(mean(results[metric]), 2) if results[metric] else None,
                "low_scores_1_or_2": sum(v <= 2 for v in results[metric]),
            }
            for metric in SCORES
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--chunk-dir", type=Path)
    mode.add_argument("--review-csv", type=Path)
    parser.add_argument("--document-dir", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--sample-size", type=int, default=15)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    if args.review_csv:
        summary = score_review(args.review_csv)
        output = args.review_csv.parent / "semantic_scores.json"
        with output.open("x", encoding="utf-8") as file:
            json.dump(summary, file, indent=2)
        print(json.dumps(summary, indent=2))
        return

    if args.sample_size < 1:
        parser.error("--sample-size must be at least 1")
    document_dir = args.document_dir or args.chunk_dir.parent.parent
    output_dir = args.output_dir or args.chunk_dir / "evaluation"
    report = evaluate(document_dir, args.chunk_dir, output_dir, args.sample_size, args.seed)
    print(f"Evaluation output: {output_dir.resolve()}")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if not report["structural_gate_passed"]:
        raise SystemExit("Structural checks failed. Inspect the report before embedding.")


if __name__ == "__main__":
    main()
