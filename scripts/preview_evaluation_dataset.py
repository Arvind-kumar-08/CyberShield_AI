"""Read-only smoke test. Never prints/persists document text or generated labels."""
import argparse
import json
from uuid import UUID
from dotenv import load_dotenv
from app.services.evaluation.dataset_candidates import CandidateError
from app.services.evaluation.candidate_generator import generate_candidates, DEFAULT_MODEL

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--version-id", required=True, type=UUID)
    p.add_argument("--count", type=int, choices=range(1,6), default=3)
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--timeout", type=int, choices=range(1,121), default=60)
    p.add_argument("--allow-model-calls", action="store_true")
    args = p.parse_args()
    load_dotenv(dotenv_path=".env", override=False)
    from app.db.database import engine
    from app.services.evaluation.candidate_source import load_candidate_source
    try:
        source = load_candidate_source(engine, args.version_id)
        report = {"scope": source.scope(), "sampled_chunks": len(source.passages),
                  "sample_sha256": source.fingerprint(), "requested_candidates": args.count}
        if not args.allow_model_calls:
            print(json.dumps({"status": "source_validated", **report}, indent=2))
            return
        dataset, diagnostics = generate_candidates(source, count=args.count, model=args.model, timeout=args.timeout)
        if load_candidate_source(engine, args.version_id).fingerprint() != source.fingerprint():
            raise CandidateError("source_changed_during_generation")
        print(json.dumps({"status": "provisional_candidates_validated", **report,
                          "generated_candidates": len(dataset["questions"]),
                          "review_status": dataset["review_status"],
                          "semantic_labels_verified": False, "diagnostics": diagnostics,
                          "evidence_page_ranges": [[q["evidence"][0]["page_start"], q["evidence"][0]["page_end"]]
                                                   for q in dataset["questions"]]}, indent=2))
    except CandidateError as exc:
        p.exit(1, f"Candidate preview stopped: {exc}\n")
    finally:
        engine.dispose()

if __name__ == "__main__":
    main()
