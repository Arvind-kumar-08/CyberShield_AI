"""Load completed embedding runs into PostgreSQL; never publish versions."""

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from scripts.generate_embeddings import (
    RUN_NAME, file_sha, load_candidates, load_checkpoint, read_json, write_json,
)


def hash_pdf(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_inputs(root: Path, catalog: Path) -> list[dict]:
    """All artifact, identity and source checks occur before opening a DB session."""
    entries = read_json(catalog)["documents"]
    if not entries:
        raise ValueError("Source catalog is empty")
    by_hash = {}
    for entry in entries:
        sha = entry["source_sha256"]
        if sha in by_hash:
            raise ValueError(f"Duplicate source catalog hash: {sha}")
        by_hash[sha] = entry

    found = {}
    for path in sorted(root.rglob("finalization_report.json")):
        if path.parent.name != "embedding-ready-v1":
            continue
        sha = read_json(path)["source_sha256"]
        if sha not in by_hash:
            continue
        if sha in found:
            raise ValueError(f"Ambiguous finalized directories for source: {sha}")
        found[sha] = path.parent
    if set(found) != set(by_hash):
        raise ValueError(f"Missing finalized runs: {sorted(set(by_hash) - set(found))}")

    items = []
    for source in entries:
        ready = found[source["source_sha256"]]
        candidates, identity = load_candidates(ready)
        out = ready / "embeddings" / RUN_NAME
        report = read_json(out / "embedding_report.json")
        vector_path = out / "embeddings.jsonl"
        if (
            read_json(out / "embedding_manifest.json") != identity
            or any(report.get(k) != v for k, v in identity.items())
            or report["status"] != "complete"
            or report["publication_status"] != "not_published"
            or report["generated_vectors"] != len(candidates)
            or report["invalid_vectors"] != 0
            or report["embeddings_sha256"] != file_sha(vector_path)
            or source["source_file"] != identity["source_file"]
            or source["expected_chunks"] != len(candidates)
        ):
            raise ValueError(f"Completed embedding run mismatch: {ready}")

        rows = load_checkpoint(vector_path, candidates)
        if len(rows) != len(candidates):
            raise ValueError(f"Incomplete embedding run: {out}")

        # Only full-document extraction results are eligible for database staging.
        extraction_manifest = read_json(ready.parent.parent.parent / "manifest.json")
        if (
            not extraction_manifest["full_document"]
            or extraction_manifest["status"] != "success"
            or extraction_manifest["source_sha256"] != source["source_sha256"]
            or extraction_manifest["source_file"] != source["source_file"]
            or extraction_manifest["source_page_count"] != source["page_count"]
            or extraction_manifest["processed_pages"] != list(range(1, source["page_count"] + 1))
        ):
            raise ValueError(f"Not the expected full extraction: {ready}")

        raw = Path(source["storage_key"])
        if raw.is_absolute() or ".." in raw.parts or raw.name != source["source_file"]:
            raise ValueError(f"Invalid local storage key: {raw}")
        if hash_pdf(raw) != source["source_sha256"]:
            raise ValueError(f"Raw PDF SHA-256 mismatch: {raw}")

        for row in rows:
            if not 1 <= row["page_start"] <= row["page_end"] <= source["page_count"]:
                raise ValueError(f"Invalid source page range: {row['chunk_index']}")
            if any(type(p) is not int or not 1 <= p <= source["page_count"]
                   for p in row["metadata"]["page_numbers"]):
                raise ValueError(f"Invalid provenance pages: {row['chunk_index']}")

        items.append({
            "source": source,
            "rows": rows,
            "file_size_bytes": raw.stat().st_size,
            "embedding_report": report,
        })
    return items


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("data/processed/docling"))
    parser.add_argument("--catalog", type=Path,
                        default=Path("data/evaluation/ingestion/source_catalog.json"))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="Validate files only (default)")
    group.add_argument("--apply", action="store_true", help="Commit staged database records")
    group.add_argument("--verify-only", action="store_true", help="Verify stored data without inserting")
    args = parser.parse_args()

    items = load_inputs(args.root.resolve(), args.catalog.resolve())
    for item in items:
        print(f"{item['source']['source_file']}: {len(item['rows'])} validated vectors")
    print(f"Total: {sum(len(item['rows']) for item in items)}", flush=True)
    if not (args.apply or args.verify_only):
        print("Dry run complete. No database changes or API calls.")
        return

    from app.core.config import settings
    from app.db.database import engine
    from app.services.embeddings.gemini_embedder import DIMENSION
    from app.services.ingestion.vector_store import ingest_all

    if settings.EMBEDDING_DIMENSION != DIMENSION:
        raise RuntimeError("Settings EMBEDDING_DIMENSION does not match the embedding run")
    if settings.APP_ENV == "production":
        raise RuntimeError("This local staging CLI must not run in production")

    try:
        report = ingest_all(engine, items, apply=args.apply)
    finally:
        engine.dispose()
    report["completed_at"] = datetime.now(timezone.utc).isoformat()
    name = "ingestion_report.json" if args.apply else "ingestion_verification_report.json"
    path = Path("data/evaluation/ingestion") / name
    write_json(path, report)
    print(f"Output: {path.resolve()}")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
