"""Bind paired diagnostic to the existing frozen labels, real RAG service and judge."""
import asyncio
from functools import partial
from uuid import UUID
from sqlalchemy import text,bindparam
from app.services.evaluation.candidate_source import load_candidate_source
from app.services.evaluation.regression_contract import compare_regression, make_scopes, FROZEN_SHA256, serialized_scope
from app.services.evaluation.target_evaluation import CaseRejected,ScopeIntegrityError

def get_document_ids(engine,versions):
    with engine.begin() as conn:
        conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '4000ms'"))
        rows=conn.execute(text("SELECT id,document_id FROM document_versions WHERE id IN :ids")
                          .bindparams(bindparam("ids",expanding=True)),{"ids":list(versions)}).mappings().all()
        return {UUID(str(r["id"])):UUID(str(r["document_id"])) for r in rows}

async def run_regression(engine,target, dataset_path, *, count, judge_model, delay, check_active=None, expected_scopes=None):
    from scripts.run_rag_benchmark import load_dataset,validate_trace
    from scripts.rewrite_benchmark_contract import config_for_mode,page_evidence
    from app.services.retrieval.snapshot_corpus import load_scope,verify_scope,verify_snapshot
    from app.services.rag.rag_service import RAGServiceOptions,open_rag_service
    from app.services.rag.rag_schemas import RAGRequest
    from app.services.guardrails.integration import GuardrailRejected
    from app.services.evaluation.gemini_judge import GeminiJudge
    from app.services.evaluation.metrics import MetricCalculator
    from app.services.evaluation.judge_prompt import JUDGE_PROMPT_VERSION
    from app.services.query_rewriting.query_rewriter import RewriteSettings

    dataset,dataset_hash=load_dataset(dataset_path)
    if dataset_hash!=FROZEN_SHA256:
        raise ScopeIntegrityError("frozen_dataset_digest_mismatch")
    baseline=load_scope()
    ids=await asyncio.to_thread(get_document_ids,engine,[*baseline,target.version_id])
    scopes=make_scopes(baseline,target,dataset["sources"],ids)
    if expected_scopes is not None and {k:serialized_scope(v) for k,v in scopes.items()}!=expected_scopes:
        raise ScopeIntegrityError("pinned_regression_scope_mismatch")
    fingerprint=target.fingerprint()
    rewrite=config_for_mode(RewriteSettings().mode)
    options=RAGServiceOptions(published=False,no_rerank=False,retrieval_timeout=20,rerank_timeout=10,
                              cache_embeddings=False,cache_retrieval=False,cache_answers=False)
    async def check_scope(scope):
        if check_active is not None:
            await asyncio.to_thread(check_active)
        try:
            # Verify both arms throughout, even when executing baseline.
            await asyncio.to_thread(verify_snapshot,engine,scopes["candidate"])
            actual=await asyncio.to_thread(get_document_ids,engine,scopes["candidate"])
            now=await asyncio.to_thread(load_candidate_source,engine,target.version_id)
            if actual!=ids or now.fingerprint()!=fingerprint:
                raise ScopeIntegrityError("regression_scope_changed")
        except Exception:
            raise ScopeIntegrityError("regression_scope_changed_or_unavailable") from None
    async def run_trace(q,scope):
        try:
            async with open_rag_service(options,load_scope=lambda:dict(scope),verify_scope=verify_scope) as service:
                if service.corpus.scope!=scope: raise ScopeIntegrityError("service_scope_mismatch")
                trace=await service.run_with_trace(RAGRequest(query=q["question"]))
                return trace.model_dump(mode="json")
        except GuardrailRejected as exc:
            raise CaseRejected(exc.code) from None
    def score_sync(q,trace):
        judge=GeminiJudge(model=judge_model)
        try:
            result=judge.evaluate(question=q["question"],answer=trace["response"]["answer"],
                                  reference_facts=q["reference_facts"],passages=trace["context"]["passages"])
            return {"metrics":MetricCalculator.calculate(result.result).model_dump(mode="json"),
                    "latency_ms":result.latency_ms,"usage":result.usage}
        finally: judge.close()
    async def score(q,trace):
        return await asyncio.to_thread(score_sync,q,trace)
    report=await compare_regression(dataset,dataset_hash,count,scopes,check_scope=check_scope,
        run_trace=run_trace,validate_trace=partial(validate_trace,rewrite_config=rewrite),
        page_evidence=page_evidence,score=score,delay=delay)
    report["configuration"]={"judge_model":judge_model,"judge_prompt_version":JUDGE_PROMPT_VERSION,
                             "rewrite":rewrite,"reranking_enabled":True,"retrieval_timeout_seconds":20,
                             "rerank_timeout_seconds":10,"guardrails_required":True,"caches_enabled":False,
                             "delay_seconds":delay}
    return report
