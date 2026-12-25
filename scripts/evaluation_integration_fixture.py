"""Synthetic data for cross-phase tests only. Never import this in application code."""
from copy import deepcopy
from app.services.evaluation.dataset_candidates import sha256
from app.services.evaluation.target_evaluation import METRICS, summarize
from app.services.evaluation.regression_contract import summarize_pairs

class SyntheticEvaluation:
    def __init__(self, version_id, baseline_id):
        self.version_id = str(version_id)
        self.baseline_id = str(baseline_id)

    def prepare(self, lease, options):
        assert str(lease.version_id) == self.version_id
        self.options = options
        self.scope = dict(version_id=self.version_id, source_sha256="a"*64,
                          chunk_count=1, embedding_model="synthetic-embedding", input_format="qa-v1")
        baseline = {self.baseline_id: ["b"*64, 1]}
        scopes = {"baseline": baseline, "candidate": {**baseline, self.version_id: ["a"*64, 1]}}
        self.dataset = {"synthetic_fixture": True, "count": options.target_count}
        self.frozen = "c"*64
        self.pin = dict(profile="continuous-v1", target=self.scope, scopes=scopes,
                        frozen_dataset_sha256=self.frozen, settings=options.evaluation_config(),
                        regression_question_ids=[f"synthetic_{i}" for i in range(options.regression_count)],
                        policy={"rewrite":dict(mode="conditional",model="synthetic-rewrite",timeout_seconds=5,
                                                max_output_tokens=512,prompt_version="rewrite-v1"),
                                "judge_prompt_version":"rag-judge-v1"})
        self.config = dict(judge_model=options.judge_model, judge_prompt_version="rag-judge-v1",
                           rewrite=self.pin["policy"]["rewrite"], reranking_enabled=True,
                           retrieval_timeout_seconds=20, rerank_timeout_seconds=10,
                           guardrails_required=True, caches_enabled=False, delay_seconds=options.delay)
        return self.scope, deepcopy(self.pin)

    def generate(self, source, options):
        return deepcopy(self.dataset), dict(dataset_sha256=sha256(self.dataset), model=options.generator_model,
            latency_ms=30.5, usage=dict(input_tokens=100,output_tokens=20,total_tokens=120))

    def case(self, *, answerable=True, quality=1.0):
        if not answerable:
            return dict(actual_status="abstained", evaluation_status="not_applicable", retrieval=None,
                        pipeline_ms=400.75, provider="synthetic", model="synthetic-generation")
        return dict(actual_status="success", evaluation_status="evaluated",
            retrieval=dict(returned_chunks=5,gold_pages=1,matched_gold_pages=1,page_recall=1.0,hit=True,reciprocal_rank=1.0),
            pipeline_ms=1010.125,provider="synthetic",model="synthetic-generation",
            metrics={m:quality if m=="faithfulness" else 1.0 for m in METRICS},
            judge_latency_ms=300.25,judge_usage=dict(prompt_token_count=50,candidates_token_count=10,total_token_count=60))

    def target(self, source, dataset, options, check):
        check()
        rows=[dict(question_id=f"candidate_{i}",retrieval_strategy="dense_reranked",**self.case())
              for i in range(options.target_count)]
        return dict(report_version="target-evaluation-v1",status="needs_review",scope_mode="target_only",
            scope=source,scope_sha256=sha256(source),dataset_sha256=sha256(dataset),review_status="provisional",
            semantic_labels_verified=False,results=rows,summary=summarize(rows),configuration=self.config)

    def regression(self, source, pin, options, check):
        check()
        pairs=[dict(question_id=q,expected_answerable=i!=2,
                    baseline=self.case(answerable=i!=2,quality=.75),candidate=self.case(answerable=i!=2))
               for i,q in enumerate(pin["regression_question_ids"])]
        return dict(report_version="continuous-regression-v1",status="needs_review",dataset_sha256=self.frozen,
            dataset_review_status="frozen",candidate_answerability_verified=False,
            selection=dict(profile="paired-stratified-v1",selected=len(pairs),total_test_questions=6,full_test_split=len(pairs)==6),
            scopes={k:dict(versions=v,sha256=sha256(v)) for k,v in pin["scopes"].items()},
            pairs=pairs,summary=summarize_pairs(pairs),configuration=self.config)
