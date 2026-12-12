"""Generate resumable, validated Gemini vectors from finalized chunks."""

import argparse
import hashlib
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from app.services.embeddings.gemini_embedder import (
    DIMENSION, FORMAT_VERSION, MODEL, GeminiEmbedder,
    document_input, validate_vector,
)

RUN_NAME = f"{MODEL}-{DIMENSION}-{FORMAT_VERSION}"


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_jsonl(path: Path):
    return [json.loads(line) for line in path.read_text(
        encoding="utf-8-sig").splitlines() if line.strip()]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha(path: Path) -> str:
    return sha256(path.read_bytes())


def atomic_write(path: Path, data: str) -> None:
    # Same-directory temporary file + rename prevents partial JSON on interruption.
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            f.write(data)
            f.flush()
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def write_json(path: Path, obj) -> None:
    atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def write_jsonl(path: Path, rows: list[dict]) -> None:
    atomic_write(path, "".join(
        json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in rows
    ))


def load_candidates(ready_dir: Path):
    report_path = ready_dir / "finalization_report.json"
    input_path = ready_dir / "embedding_candidates.jsonl"
    report = read_json(report_path)
    rows = read_jsonl(input_path)
    if (
        report["remaining_flagged_chunks"] != 0
        or report["publication_status"] != "not_published"
        or not rows
        or len(rows) != report["embedding_candidates"]
    ):
        raise ValueError(f"Finalization gate failed: {ready_dir}")

    seen = set()
    for row in rows:
        idx = row["chunk_index"]
        meta = row["metadata"]
        pages = meta["page_numbers"]
        if (
            type(idx) is not int or idx < 0 or idx in seen
            or meta["source_sha256"] != report["source_sha256"]
            or meta["source_file"] != report["source_file"]
            or not 0 < row["token_count"] <= report["token_budget"]
            or not row["content"].strip()
            or not pages or min(pages) != row["page_start"]
            or max(pages) != row["page_end"]
            or row["pipeline_version"] != "hybrid-v1+retrieval-v1+review-v1"
            or "embedding" in row or "embedding_model" in row
            or "embedding" in meta
        ):
            raise ValueError(f"Invalid finalized chunk: {idx}")
        seen.add(idx)

    identity = {
        "source_file": report["source_file"],
        "source_sha256": report["source_sha256"],
        "candidates_sha256": file_sha(input_path),
        "finalization_report_sha256": file_sha(report_path),
        "candidate_count": len(rows),
        "embedding_model": MODEL,
        "embedding_dimension": DIMENSION,
        "input_format": FORMAT_VERSION,
        "local_tokenizer_is_not_gemini_tokenizer": True,
    }
    return rows, identity


def make_embedded_row(row: dict, vector: list[float]) -> dict:
    return {
        **row,
        "embedding": validate_vector(vector),
        "embedding_model": MODEL,
        "metadata": {
            **row["metadata"],
            "embedding": {
                "dimension": DIMENSION,
                "input_format": FORMAT_VERSION,
                "input_sha256": sha256(document_input(
                    row["content"], row.get("section_title")
                ).encode("utf-8")),
            },
        },
    }


def load_checkpoint(path: Path, candidates: list[dict]) -> list[dict]:
    if not path.exists():
        return []
    rows = read_jsonl(path)
    if len(rows) > len(candidates):
        raise ValueError(f"Too many checkpoint records: {path}")
    for original, saved in zip(candidates, rows):
        expected = make_embedded_row(original, saved["embedding"])
        if saved != expected:
            raise ValueError(f"Checkpoint mismatch at chunk {original['chunk_index']}")
    return rows


def generate(ready_dir: Path, embedder, batch_size: int) -> dict:
    start = time.perf_counter()
    candidates, identity = load_candidates(ready_dir)
    out = ready_dir / "embeddings" / RUN_NAME
    manifest_path = out / "embedding_manifest.json"
    vector_path = out / "embeddings.jsonl"
    report_path = out / "embedding_report.json"
    if manifest_path.exists():
        if read_json(manifest_path) != identity:
            raise ValueError(f"Input or configuration changed; preserve prior run: {out}")
    else:
        if vector_path.exists() or report_path.exists():
            raise ValueError(f"Missing manifest for previous output: {out}")
        write_json(manifest_path, identity)

    rows = load_checkpoint(vector_path, candidates)
    resumed = len(rows)
    if report_path.exists():
        previous = read_json(report_path)
        if (
            len(rows) != len(candidates)
            or previous["status"] != "complete"
            or previous["embeddings_sha256"] != file_sha(vector_path)
            or any(previous.get(k) != v for k, v in identity.items())
        ):
            raise ValueError(f"Completed embedding report does not match artifacts: {out}")
        print(f"Already complete: {out}", flush=True)
        return previous

    print(f"{identity['source_file']}: {resumed}/{len(candidates)} already embedded",
          flush=True)

    for offset in range(resumed, len(candidates), batch_size):
        batch = candidates[offset:offset + batch_size]
        vectors = embedder.embed_documents(batch)
        if len(vectors) != len(batch):
            raise ValueError("Embedding response count does not match input count")
        rows.extend(make_embedded_row(row, vector)
                    for row, vector in zip(batch, vectors))
        write_jsonl(vector_path, rows)
        print(f"  {len(rows)}/{len(candidates)} vectors saved", flush=True)

    norms = [math.hypot(*row["embedding"]) for row in rows]
    report = {
        **identity,
        "status": "complete",
        "generated_vectors": len(rows),
        "new_vectors_this_run": len(rows) - resumed,
        "resumed_vectors": resumed,
        "min_l2_norm": min(norms),
        "max_l2_norm": max(norms),
        "invalid_vectors": 0,
        "embeddings_sha256": file_sha(vector_path),
        "elapsed_seconds_this_run": round(time.perf_counter() - start, 2),
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "publication_status": "not_published",
        "retrieval_quality_status": "not_evaluated",
    }
    write_json(report_path, report)
    print(f"Output: {out}", flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ready-dir", type=Path, help="One embedding-ready-v1 directory")
    group.add_argument("--root", type=Path, help="Root to search for finalized chunks")
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--rpm", type=int, default=15)
    parser.add_argument("--dry-run", action="store_true", help="Validate inputs without API calls")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 32 or args.rpm < 1:
        parser.error("batch size must be 1–32; rpm must be positive")

    root = (args.root or Path("data/processed/docling")).resolve()
    dirs = ([args.ready_dir.resolve()] if args.ready_dir else
            sorted(p.parent for p in root.rglob("finalization_report.json")
                   if p.parent.name == "embedding-ready-v1"))
    if not dirs:
        raise FileNotFoundError(f"No finalized chunks found under {root}")

    # Validate all sources before sending any chunks to the API.
    total = 0
    for ready_dir in dirs:
        rows, identity = load_candidates(ready_dir)
        total += len(rows)
        print(f"{identity['source_file']}: {len(rows)} valid candidates")
    print(f"Total: {total} | Model: {MODEL} | Dimensions: {DIMENSION}", flush=True)
    if args.dry_run:
        return

    from dotenv import load_dotenv
    load_dotenv(Path(".env"), override=False)

    embedder = GeminiEmbedder(rpm=args.rpm)
    try:
        for ready_dir in dirs:
            report = generate(ready_dir, embedder, args.batch_size)
            print(json.dumps(report, indent=2), flush=True)
    finally:
        embedder.close()


if __name__ == "__main__":
    main()
