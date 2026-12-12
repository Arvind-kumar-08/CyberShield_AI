"""Prepare retrieval candidates without modifying baseline chunking artifacts."""
import argparse
import csv
import hashlib
import html
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory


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
    text = re.sub(r"\\([*_\x60#\[\]{}()|\\])", r"\1", text)
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def remove_verified_suffix(text, suffix):
    """Remove only an explicitly reviewed, standalone trailing OCR line."""
    lines = text.rstrip().splitlines()

    if lines and lines[-1].strip() == suffix:
        return "\n".join(lines[:-1]).rstrip(), True

    return text, False


def matches(record, pages, anchor):
    return (
        set(record["metadata"]["page_numbers"]) == set(pages)
        and normalize(anchor) in normalize(record["content"])
    )


def prepare(records, policy, count_tokens, budget):
    """Return source-preserving records, each with its retrieval decision."""
    excluded_pages = {
        int(page): role for page, role in policy["non_answer_pages"].items()
    }

    # Require a unique match so an annotation is never added to unrelated chunks.
    annotations = {}
    for rule in policy["visual_annotations"]:
        found = [
            row for row in records
            if matches(row, [rule["page"]], rule["anchor"])
        ]
        if len(found) != 1:
            raise ValueError(
                f"Visual annotation on page {rule['page']} matched "
                f"{len(found)} chunks; check the policy against this run"
            )
        index = found[0]["chunk_index"]
        if index in annotations:
            raise ValueError(f"Multiple annotations for chunk {index}")
        annotations[index] = rule

    manual_reviews = {}
    for rule in policy["manual_review"]:
        found = [
            row for row in records
            if matches(row, rule["pages"], rule["anchor"])
        ]
        if len(found) != 1:
            raise ValueError(
                f"Manual-review rule matched {len(found)} chunks: "
                f"{rule['anchor']}"
            )
        manual_reviews[found[0]["chunk_index"]] = rule["reason"]

    prepared = []
    seen = set()

    for row in records:
        index = row["chunk_index"]
        pages = set(row["metadata"]["page_numbers"])
        non_answer = pages & excluded_pages.keys()
        reasons = []
        changes = []
        text = row["content"]
        status = "candidate"

        # Exclude only chunks wholly on reviewed non-answer pages.
        if pages and pages <= excluded_pages.keys():
            status = "non_answer"
            reasons.extend(sorted({excluded_pages[p] for p in pages}))
        elif non_answer:
            status = "review"
            reasons.append("mixed_answer_and_non_answer_pages")

        # Short content may still be important. Never discard by length.
        if status != "non_answer" and row["token_count"] < 32:
            status = "review"
            reasons.append("short_chunk")

        # Keep contextual text AND source provenance in the fingerprint.
        fingerprint = (
            normalize(text),
            tuple(sorted(pages)),
            tuple(sorted(row["metadata"]["doc_item_refs"])),
        )
        if status != "non_answer" and fingerprint in seen:
            status = "review"
            reasons.append("exact_context_and_provenance_duplicate")
        seen.add(fingerprint)

        if index in manual_reviews:
            status = "review"
            reasons.append(manual_reviews[index])

        applied_annotation = None

        if index in annotations:
            rule = annotations[index]
            suffix = rule["verified_ocr_suffix"]
            # Confirm the reviewed suffix in both original representations.
            cleaned, removed = remove_verified_suffix(text, suffix)
            _, raw_removed = remove_verified_suffix(row["raw_text"], suffix)

            if removed and raw_removed:
                text = cleaned
                changes.append("removed_reviewed_ocr_suffix")
            else:
                status = "review"
                reasons.append("reviewed_ocr_suffix_not_found_in_both_texts")

            text = f"{text}\n\nVisual evidence (verified from PDF): {rule['annotation']}"
            changes.append("added_reviewed_visual_annotation")
            applied_annotation = {
                "page": rule["page"],
                "text": rule["annotation"],
                "method": "human_or_assistant_source_pdf_review",
            }

        token_count = count_tokens(text)

        if not 0 < token_count <= budget:
            if status != "non_answer":
                status = "review"
                reasons.append("retrieval_token_budget_exceeded_or_empty")

        # Do not overwrite content, raw_text, token_count, or original metadata.
        prepared.append({
            **row,
            "retrieval": {
                "status": status,
                "text": text,
                "token_count": token_count,
                "review_reasons": reasons,
                "changes": changes,
                "visual_annotation": applied_annotation,
            },
        })

    return prepared


def write_jsonl(path, rows):
    with path.open("w", encoding="utf-8") as file:
        for row in rows:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chunk-dir", required=True, type=Path)
    parser.add_argument("--policy", type=Path,
                        default=Path("data/evaluation/chunking/retrieval_policy.json"))
    parser.add_argument("--evaluation-dir", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()

    chunk_dir = args.chunk_dir
    evaluation_dir = args.evaluation_dir or chunk_dir / "evaluation-v2"
    output_dir = args.output_dir or chunk_dir / "retrieval-v1"

    if output_dir.exists():
        raise FileExistsError(f"Output already exists: {output_dir}")

    report = load_json(chunk_dir / "chunking_report.json")
    evaluation = load_json(evaluation_dir / "chunk_quality_report.json")
    manifest = load_json(chunk_dir.parent.parent / "manifest.json")
    chunk_path = chunk_dir / "chunks.jsonl"
    chunks = load_jsonl(chunk_path)
    policy_file = load_json(args.policy)
    sha = report["source_sha256"]
    policy = policy_file["documents"].get(sha)

    if policy is None:
        raise ValueError("No reviewed policy for this source SHA-256.")
    if (
        manifest["source_sha256"] != sha
        or not manifest["full_document"]
        or manifest["status"] != "success"
        or manifest["source_file"] != policy["source_file"]
        or manifest["source_page_count"] != policy["page_count"]
        or not report["quality_gate_passed"]
        or not evaluation["structural_gate_passed"]
        or evaluation["source_sha256"] != sha
        or evaluation["chunking_pipeline"] != report["pipeline_version"]
        or evaluation["tokenizer"] != report["tokenizer"]
        or evaluation["token_budget"] != report["max_tokens"]
        or evaluation["valid_chunks"] != len(chunks)
        or report["accepted_chunks"] != len(chunks)
        or report["rejected_chunks"] != 0
    ):
        raise ValueError("Source, chunking or evaluation integrity check failed")

    document_path = chunk_dir.parent.parent / "document.json"
    if hashlib.sha256(document_path.read_bytes()).hexdigest() != report["extraction_json_sha256"]:
        raise ValueError("Docling extraction JSON has changed")

    seen_indices = set()
    valid_pages = set(range(1, policy["page_count"] + 1))
    for row in chunks:
        meta = row["metadata"]
        pages = set(meta["page_numbers"])
        if (
            row["chunk_index"] in seen_indices
            or meta["source_sha256"] != sha
            or meta["source_file"] != policy["source_file"]
            or row["pipeline_version"] != report["pipeline_version"]
            or meta["tokenizer"] != report["tokenizer"]
            or meta["max_tokens"] != report["max_tokens"]
            or not pages
            or not pages <= valid_pages
            or row["page_start"] != min(pages)
            or row["page_end"] != max(pages)
            or not meta["doc_item_refs"]
            or not row["content"].strip()
            or not 0 < row["token_count"] <= report["max_tokens"]
        ):
            raise ValueError(f"Invalid baseline chunk: {row['chunk_index']}")
        seen_indices.add(row["chunk_index"])

    # Reuse the exact local estimator used for baseline chunking.
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(
        report["tokenizer"], trust_remote_code=False
    )

    def count_tokens(text):
        return len(tokenizer.encode(
            text, add_special_tokens=True, truncation=False
        ))

    prepared = prepare(chunks, policy, count_tokens, report["max_tokens"])
    groups = {
        status: [r for r in prepared if r["retrieval"]["status"] == status]
        for status in ("candidate", "review", "non_answer")
    }
    reason_counts = Counter(
        reason
        for row in groups["review"]
        for reason in row["retrieval"]["review_reasons"]
    )

    summary = {
        "source_file": policy["source_file"],
        "source_sha256": sha,
        "input_chunks_sha256": hashlib.sha256(chunk_path.read_bytes()).hexdigest(),
        "policy_sha256": hashlib.sha256(args.policy.read_bytes()).hexdigest(),
        "policy_version": policy_file["policy_version"],
        "baseline_pipeline": report["pipeline_version"],
        "tokenizer": report["tokenizer"],
        "token_budget": report["max_tokens"],
        "input_chunks": len(chunks),
        "candidate_chunks": len(groups["candidate"]),
        "review_required_chunks": len(groups["review"]),
        "non_answer_chunks": len(groups["non_answer"]),
        "visual_annotations_applied": sum(
            r["retrieval"]["visual_annotation"] is not None for r in prepared
        ),
        "review_reason_counts": dict(reason_counts),
        "publication_status": "not_published",
        "semantic_quality": "requires_review",
    }

    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output_dir.parent) as temp:
        staging = Path(temp) / "output"
        staging.mkdir()
        for status, filename in (
            ("candidate", "retrieval_candidates.jsonl"),
            ("review", "review_required.jsonl"),
            ("non_answer", "non_answer_chunks.jsonl"),
        ):
            write_jsonl(staging / filename, groups[status])
        with (staging / "review_queue.csv").open(
            "w", encoding="utf-8-sig", newline=""
        ) as f:
            writer = csv.writer(f)
            writer.writerow(["chunk_index", "pages", "reason"])
            for row in groups["review"]:
                writer.writerow([
                    row["chunk_index"],
                    ",".join(map(str, row["metadata"]["page_numbers"])),
                    "; ".join(row["retrieval"]["review_reasons"]),
                ])
        (staging / "retrieval_preparation_report.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        staging.rename(output_dir)

    print(f"Output: {output_dir.resolve()}")
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
