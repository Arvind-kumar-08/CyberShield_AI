"""Read-only paired diagnostic; explicit opt-in to external model calls."""
import argparse
import asyncio
import json
import logging
from pathlib import Path
from uuid import UUID
from dotenv import load_dotenv

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--version-id",type=UUID,required=True)
    p.add_argument("--dataset",type=Path,default=Path("data/evaluation/rag/datasets/rag_ground_truth_v2.json"))
    p.add_argument("--count",type=int,choices=range(1,7),default=3)
    p.add_argument("--judge-model",default="gemini-3.5-flash-lite")
    p.add_argument("--delay",type=int,choices=range(0,301),default=30)
    p.add_argument("--allow-model-calls",action="store_true")
    args=p.parse_args()
    if not args.allow_model_calls: p.exit(2,"Explicit --allow-model-calls required.\n")
    load_dotenv(dotenv_path=".env",override=False)
    logging.disable(logging.CRITICAL)
    from app.db.database import engine
    from app.services.evaluation.candidate_source import load_candidate_source
    from app.services.evaluation.regression_runtime import run_regression
    from app.services.evaluation.target_evaluation import ScopeIntegrityError
    from app.services.evaluation.dataset_candidates import CandidateError
    try:
        target=load_candidate_source(engine,args.version_id)
        report=asyncio.run(run_regression(engine,target,args.dataset,count=args.count,
                                          judge_model=args.judge_model,delay=args.delay))
        print(json.dumps(report,indent=2,allow_nan=False))
        if report["status"]=="incomplete": p.exit(1,"Regression incomplete; inspect operational errors.\n")
    except (CandidateError,ScopeIntegrityError) as exc:
        p.exit(1,"Regression stopped: "+str(exc)+"\n")
    except Exception as exc:
        p.exit(1,"Regression stopped: "+type(exc).__name__+"\n")
    finally: engine.dispose()

if __name__=="__main__": main()
