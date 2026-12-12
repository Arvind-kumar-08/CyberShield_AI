"""Apply source-reviewed decisions to a frozen retrieval-preparation run."""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(
        encoding="utf-8-sig").splitlines() if line.strip()]


def file_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def record_sha(row):
    canonical = json.dumps(row, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def write_jsonl(path, rows):
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def item_index(document):
    return {
        item["self_ref"]: item
        for collection in document.values() if isinstance(collection, list)
        for item in collection if isinstance(item, dict) and "self_ref" in item
    }


def make_record(rows, content, pages, title, refs, count_tokens, budget,
                review_reason=None, visual=False):
    """Build a canonical embedding record; keep original files unchanged."""
    if not content.strip() or not pages:
        raise ValueError("Empty content or missing source pages")
    pages = sorted(set(pages))
    count = count_tokens(content)
    if not 0 < count <= budget:
        raise ValueError(f"Token budget exceeded for chunk {rows[0]['chunk_index']}: {count}")
    meta = rows[0]["metadata"]
    return {
        "chunk_index": min(r["chunk_index"] for r in rows),
        "content": content,
        "section_title": title,
        "page_start": pages[0],
        "page_end": pages[-1],
        "token_count": count,
        "pipeline_version": "hybrid-v1+retrieval-v1+review-v1",
        "metadata": {
            "source_file": meta["source_file"],
            "source_sha256": meta["source_sha256"],
            "extraction_pipeline": meta["extraction_pipeline"],
            "page_numbers": pages,
            "doc_item_refs": sorted(set(refs)),
            "origin_chunk_indices": sorted(r["chunk_index"] for r in rows),
            "origin_doc_item_refs": sorted({
                ref for r in rows for ref in r["metadata"]["doc_item_refs"]
            }),
            "tokenizer": meta["tokenizer"],
            "max_tokens": budget,
            "review_status": "source_reviewed" if review_reason else "structural_candidate",
            "review_reason": review_reason,
            "page_visual_review": visual,
            "preparation_changes": [
                change for r in rows for change in r["retrieval"]["changes"]
            ],
            "visual_annotation": rows[0]["retrieval"].get("visual_annotation"),
        },
    }


def finalize(candidates, review, non_answer, document, decisions, count_tokens, budget):
    items = item_index(document)
    review_by_id = {r["chunk_index"]: r for r in review}
    used = set()
    output = []
    excluded = [
        {"input_indices": [r["chunk_index"]], "reason": ", ".join(
            r["retrieval"]["review_reasons"]), "source_records": [r]}
        for r in non_answer
    ]

    for row in candidates:
        output.append(make_record(
            [row], row["retrieval"]["text"], row["metadata"]["page_numbers"],
            row["section_title"], row["metadata"]["doc_item_refs"],
            count_tokens, budget,
        ))

    for decision in decisions:
        ids = decision["input_indices"]
        if not ids or len(set(ids)) != len(ids) or used.intersection(ids):
            raise ValueError(f"Invalid or repeated review decisions for {ids}")
        rows = [review_by_id[i] for i in ids]
        for row in rows:
            if record_sha(row) != decision["expected_record_sha256"][str(row["chunk_index"])]:
                raise ValueError(f"Review decision no longer matches chunk {row['chunk_index']}")
        used.update(ids)

        if decision["action"] == "exclude":
            excluded.append({
                "input_indices": ids, "reason": decision["reason"],
                "source_records": rows,
            })
            continue
        if decision["action"] != "keep":
            raise ValueError("Unknown review action")

        pages = set(decision["pages"])
        original_pages = {
            p for r in rows for p in r["metadata"]["page_numbers"]
        }
        if not pages or not pages <= original_pages:
            raise ValueError(f"Invalid reviewed pages: {ids}")

        # Keep only original references from the retained source pages, not
        # OCR items spanning removed pages. The visual statement is supported
        # by the reviewed source page, not by a fabricated Docling item.
        refs = []
        if decision["reference_mode"] == "retained_items":
            for row in rows:
                for ref in row["metadata"]["doc_item_refs"]:
                    item = items[ref]
                    ref_pages = {p["page_no"] for p in item.get("prov", [])}
                    if not ref_pages or not ref_pages <= pages:
                        continue
                    if item.get("text", "").strip() in decision["excluded_item_texts"]:
                        continue
                    refs.append(ref)
            if not refs:
                raise ValueError(f"No retained parsed item references for {ids}")
        elif decision["reference_mode"] != "page_only" or not decision["visual_evidence"]:
            raise ValueError(f"Invalid source-reference mode: {ids}")

        output.append(make_record(
            rows, decision["content"], pages, decision["section_title"], refs,
            count_tokens, budget, review_reason=decision["reason"],
            visual=decision["visual_evidence"],
        ))

    if used != set(review_by_id):
        raise ValueError(f"Unresolved review items: {sorted(set(review_by_id) - used)}")
    output.sort(key=lambda r: r["chunk_index"])
    return output, excluded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chunk-dir", required=True, type=Path)
    parser.add_argument("--decisions", type=Path, default=Path(
        "data/evaluation/chunking/review_decisions.json"))
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()

    chunk_dir = args.chunk_dir.resolve()
    prepared = chunk_dir / "retrieval-v1"
    output_dir = args.output_dir or chunk_dir / "embedding-ready-v1"
    if output_dir.exists():
        raise FileExistsError(f"Output already exists: {output_dir}")

    report = read_json(prepared / "retrieval_preparation_report.json")
    chunk_report = read_json(chunk_dir / "chunking_report.json")
    decisions_file = read_json(args.decisions)
    sha = report["source_sha256"]
    plan = decisions_file["documents"][sha]

    if (
        report["source_file"] != plan["source_file"]
        or report["policy_version"] != "retrieval-v1"
        or report["baseline_pipeline"] != "hybrid-v1"
        or report["input_chunks_sha256"] != plan["input_chunks_sha256"]
        or report["policy_sha256"] != plan["policy_sha256"]
        or file_sha(chunk_dir / "chunks.jsonl") != plan["input_chunks_sha256"]
        or chunk_report["source_sha256"] != sha
        or not chunk_report["quality_gate_passed"]
        or chunk_report["max_tokens"] != report["token_budget"]
        or chunk_report["tokenizer"] != report["tokenizer"]
    ):
        raise ValueError("Frozen source/run/policy mismatch")

    document_path = chunk_dir.parent.parent / "document.json"
    if file_sha(document_path) != chunk_report["extraction_json_sha256"]:
        raise ValueError("Docling extraction JSON changed")

    baseline_rows = read_jsonl(chunk_dir / "chunks.jsonl")
    baseline = {r["chunk_index"]: r for r in baseline_rows}
    groups = {
        "candidate": read_jsonl(prepared / "retrieval_candidates.jsonl"),
        "review": read_jsonl(prepared / "review_required.jsonl"),
        "non_answer": read_jsonl(prepared / "non_answer_chunks.jsonl"),
    }
    if (
        len(baseline) != len(baseline_rows)
        or len(baseline) != report["input_chunks"]
        or len(groups["candidate"]) != report["candidate_chunks"]
        or len(groups["review"]) != report["review_required_chunks"]
        or len(groups["review"]) != plan["expected_review_count"]
        or len(groups["non_answer"]) != report["non_answer_chunks"]
    ):
        raise ValueError("Input count mismatch")

    seen = set()
    for status, rows in groups.items():
        for row in rows:
            idx = row["chunk_index"]
            base = {k: v for k, v in row.items() if k != "retrieval"}
            if idx in seen or baseline.get(idx) != base or row["retrieval"]["status"] != status:
                raise ValueError(f"Prepared record differs from baseline or status: {idx}")
            seen.add(idx)
    if seen != set(baseline):
        raise ValueError("Not all baseline records accounted for")

    from transformers import AutoTokenizer
    tokenizer = AutoTokenizer.from_pretrained(report["tokenizer"], trust_remote_code=False)
    def count_tokens(text):
        return len(tokenizer.encode(text, add_special_tokens=True, truncation=False))

    output, excluded = finalize(
        groups["candidate"], groups["review"], groups["non_answer"],
        read_json(document_path), plan["decisions"], count_tokens, report["token_budget"],
    )
    origins = [i for row in output for i in row["metadata"]["origin_chunk_indices"]]
    excluded_ids = [i for row in excluded for i in row["input_indices"]]
    if Counter(origins + excluded_ids) != Counter(baseline.keys()):
        raise ValueError("Final lineage accounting failed")

    summary = {
        "source_file": plan["source_file"],
        "source_sha256": sha,
        "input_chunks_sha256": plan["input_chunks_sha256"],
        "review_decisions_sha256": file_sha(args.decisions),
        "input_chunks": len(baseline),
        "flagged_chunks_resolved": len(groups["review"]),
        "remaining_flagged_chunks": 0,
        "retained_original_chunks": len(origins),
        "excluded_original_chunks": len(excluded_ids),
        "consolidated_fragments": len(origins) - len(output),
        "embedding_candidates": len(output),
        "token_budget": report["token_budget"],
        "max_local_tokens": max(r["token_count"] for r in output),
        "publication_status": "not_published",
        "semantic_quality": "diagnostic_review_only",
    }

    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output_dir.parent) as tmp:
        staging = Path(tmp) / "output"
        staging.mkdir()
        write_jsonl(staging / "embedding_candidates.jsonl", output)
        write_jsonl(staging / "excluded_chunks.jsonl", excluded)
        (staging / "finalization_report.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        staging.rename(output_dir)
    print(f"Output: {output_dir.resolve()}")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
