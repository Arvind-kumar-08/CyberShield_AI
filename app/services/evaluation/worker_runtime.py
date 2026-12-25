"""Use the existing live diagnostic modules; pin the frozen baseline and settings."""
import asyncio
from pathlib import Path
from hashlib import sha256 as hash_bytes
from app.services.evaluation.dataset_candidates import sha256
from app.services.evaluation.regression_contract import FROZEN_SHA256, make_scopes, serialized_scope, select_questions
from app.services.evaluation.target_evaluation import ScopeIntegrityError

class LiveEvaluation:
    def __init__(self,engine,root):
        self.engine=engine
        self.root=Path(root)
        self.dataset_path=self.root/"data/evaluation/rag/datasets/rag_ground_truth_v2.json"

    def policy(self):
        from app.services.generation.generation_config import GenerationConfig
        from app.services.query_rewriting.query_rewriter import RewriteSettings
        from scripts.rewrite_benchmark_contract import config_for_mode
        from app.services.evaluation.judge_prompt import JUDGE_PROMPT_VERSION
        # Persist only policy/config digests, not file contents or environment values.
        files={}
        for stage in ("input","output"):
            for filename in ("config.yml","prompts.yml"):
                path=self.root/f"app/services/guardrails/{stage}_config/{filename}"
                files[f"{stage}/{filename}"]=hash_bytes(path.read_bytes()).hexdigest()
        return {"rewrite":config_for_mode(RewriteSettings().mode),
                "generation_config_sha256":sha256(GenerationConfig().model_dump(mode="json")),
                "guardrail_config_sha256":sha256(files),"judge_prompt_version":JUDGE_PROMPT_VERSION}

    def prepare(self,lease,options):
        from scripts.run_rag_benchmark import load_dataset
        from app.services.retrieval.snapshot_corpus import load_scope,verify_snapshot
        from app.services.evaluation.candidate_source import load_candidate_source
        from app.services.evaluation.regression_runtime import get_document_ids
        dataset,dataset_hash=load_dataset(self.dataset_path)
        if dataset_hash!=FROZEN_SHA256:
            raise ScopeIntegrityError("frozen_dataset_digest_mismatch")
        source=load_candidate_source(self.engine,lease.version_id)
        baseline=load_scope()
        ids=get_document_ids(self.engine,[*baseline,source.version_id])
        scopes=make_scopes(baseline,source,dataset["sources"],ids)
        verify_snapshot(self.engine,scopes["candidate"])
        questions,_=select_questions(dataset,options.regression_count)
        pin={"profile":"continuous-v1","target":source.scope(),"sample_sha256":source.fingerprint(),
             "frozen_dataset_sha256":dataset_hash,"scopes":{k:serialized_scope(v) for k,v in scopes.items()},
             "regression_question_ids":[q["id"] for q in questions],
             "settings":options.evaluation_config(),"policy":self.policy()}
        return source,pin

    def generate(self,source,options):
        from app.services.evaluation.candidate_generator import generate_candidates
        return generate_candidates(source,count=options.target_count,model=options.generator_model)

    def target(self,source,dataset,options,check):
        from app.services.evaluation.target_runtime import run_target_diagnostic
        return asyncio.run(run_target_diagnostic(self.engine,source,dataset,judge_model=options.judge_model,
                                                delay=options.delay,check_active=check))

    def regression(self,source,pin,options,check):
        from app.services.evaluation.regression_runtime import run_regression
        return asyncio.run(run_regression(self.engine,source,self.dataset_path,count=options.regression_count,
                    judge_model=options.judge_model,delay=options.delay,check_active=check,
                    expected_scopes=pin["scopes"]))
