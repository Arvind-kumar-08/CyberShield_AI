"""Bind target evaluation to the installed RAG service and existing Gemini judge."""
import asyncio
from functools import partial

from app.services.evaluation.candidate_source import load_candidate_source
from app.services.evaluation.target_evaluation import CaseRejected, ScopeIntegrityError, evaluate_target

async def run_target_diagnostic(engine, source, dataset, *, judge_model, delay=30, check_active=None):
    from app.services.rag.rag_service import RAGServiceOptions, open_rag_service
    from app.services.rag.rag_schemas import RAGRequest
    from app.services.guardrails.integration import GuardrailRejected
    from app.services.retrieval.snapshot_corpus import verify_scope
    from app.services.evaluation.gemini_judge import GeminiJudge
    from app.services.evaluation.metrics import MetricCalculator
    from app.services.evaluation.judge_prompt import JUDGE_PROMPT_VERSION
    from app.services.query_rewriting.query_rewriter import RewriteSettings
    from scripts.rewrite_benchmark_contract import config_for_mode, page_evidence
    from scripts.run_rag_benchmark import validate_trace

    scope = {source.version_id: (source.source_sha256, source.chunk_count)}
    fingerprint = source.fingerprint()
    rewrite_config = config_for_mode(RewriteSettings().mode)
    options = RAGServiceOptions(published=False, no_rerank=False, retrieval_timeout=20,
                                rerank_timeout=10, cache_embeddings=False,
                                cache_retrieval=False, cache_answers=False)

    async def check_source():
        if check_active is not None:
            await asyncio.to_thread(check_active)
        try:
            current = await asyncio.to_thread(load_candidate_source, engine, source.version_id)
            if current.fingerprint() != fingerprint:
                raise ScopeIntegrityError("source_changed")
        except Exception:
            raise ScopeIntegrityError("source_changed_or_unavailable") from None

    async def run_trace(question):
        try:
            # Fresh request-scoped service; no live snapshot mutation, no cache.
            async with open_rag_service(options, load_scope=lambda: dict(scope),
                                        verify_scope=verify_scope) as service:
                if service.corpus.scope != scope:
                    raise ScopeIntegrityError("service_scope_mismatch")
                trace = await service.run_with_trace(RAGRequest(query=question["question"]))
                return trace.model_dump(mode="json")
        except GuardrailRejected as exc:
            raise CaseRejected(exc.code) from None

    def score_sync(question, trace):
        judge = GeminiJudge(model=judge_model)
        try:
            result = judge.evaluate(question=question["question"], answer=trace["response"]["answer"],
                                    reference_facts=question["reference_facts"], passages=trace["context"]["passages"])
            return {"metrics": MetricCalculator.calculate(result.result).model_dump(mode="json"),
                    "latency_ms": result.latency_ms, "usage": result.usage}
        finally:
            judge.close()

    async def score(question, trace):
        return await asyncio.to_thread(score_sync, question, trace)

    report = await evaluate_target(source, dataset, check_source=check_source, run_trace=run_trace,
                                   validate_trace=partial(validate_trace, rewrite_config=rewrite_config),
                                   page_evidence=page_evidence, score=score, delay=delay)
    report["configuration"] = {"judge_model": judge_model, "judge_prompt_version": JUDGE_PROMPT_VERSION,
                               "rewrite": rewrite_config, "reranking_enabled": True,
                               "retrieval_timeout_seconds": 20, "rerank_timeout_seconds": 10,
                               "caches_enabled": False, "guardrails_required": True, "delay_seconds": delay}
    return report
