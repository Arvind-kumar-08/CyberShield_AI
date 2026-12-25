"""Explicitly authorized target-only diagnostic; no persistent raw data or job writes."""
import argparse
import asyncio
import json
import logging
from uuid import UUID
from dotenv import load_dotenv

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--version-id", type=UUID, required=True)
    p.add_argument("--count", type=int, choices=range(1,6), default=3)
    p.add_argument("--generator-model", default="gemini-3.5-flash-lite")
    p.add_argument("--judge-model", default="gemini-3.5-flash-lite")
    p.add_argument("--delay", type=int, choices=range(0,301), default=30)
    p.add_argument("--allow-model-calls", action="store_true")
    args=p.parse_args()
    if not args.allow_model_calls:
        p.exit(2,"Model calls require --allow-model-calls. Use preview_evaluation_dataset for local validation.\n")
    load_dotenv(dotenv_path=".env", override=False)
    # CLI only: suppress provider/library debug logging of raw document material.
    logging.disable(logging.CRITICAL)
    from app.db.database import engine
    from app.services.evaluation.candidate_source import load_candidate_source
    from app.services.evaluation.candidate_generator import generate_candidates
    from app.services.evaluation.target_runtime import run_target_diagnostic
    from app.services.evaluation.dataset_candidates import CandidateError
    from app.services.evaluation.target_evaluation import ScopeIntegrityError
    try:
        source=load_candidate_source(engine,args.version_id)
        dataset,diagnostics=generate_candidates(source,count=args.count,model=args.generator_model)
        report=asyncio.run(run_target_diagnostic(engine,source,dataset,judge_model=args.judge_model,delay=args.delay))
        report["dataset_generation"]=diagnostics
        print(json.dumps(report,indent=2,allow_nan=False))
        if report["status"]=="incomplete":
            p.exit(1,"Diagnostic incomplete; inspect operational errors.\n")
    except (CandidateError,ScopeIntegrityError) as exc:
        p.exit(1,"Target diagnostic stopped: "+str(exc)+"\n")
    except Exception as exc:
        p.exit(1,"Target diagnostic stopped: "+type(exc).__name__+"\n")
    finally:
        engine.dispose()

if __name__=="__main__": main()
