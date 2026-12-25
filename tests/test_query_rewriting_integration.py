"""Pipeline-facing tests; no model, database or Redis calls."""
import unittest
from unittest.mock import AsyncMock
from types import SimpleNamespace
from uuid import uuid4

from app.services.rag.rag_pipeline import RAGPipeline
from app.services.rag.rag_schemas import RAGRequest
from app.services.retrieval.retrieval_schemas import (
    RetrievalResponse, RetrievalStrategy, RetrievalDiagnostics,
)
from app.services.generation.context_schemas import ContextBundle, ContextDiagnostics
from app.services.generation.generation_schemas import GenerationResponse, GenerationStatus
from app.services.query_rewriting.query_rewriter import QueryRewriter, RewriteSettings


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.request_id = str(uuid4())
        self.retrieved = []
        self.context_inputs = []

        async def retrieve(req):
            result = RetrievalResponse(
                request_id=self.request_id, query=req.query, strategy=RetrievalStrategy.DENSE,
                embedding_model="test", chunks=[], diagnostics=RetrievalDiagnostics(),
            )
            self.retrieved.append(result)
            return result

        def build(result):
            self.context_inputs.append(result)
            return ContextBundle(
                request_id=result.request_id, query=result.query, context_json="[]",
                passages=[], sources={}, diagnostics=ContextDiagnostics(),
            )

        self.retriever = SimpleNamespace(retrieve=AsyncMock(side_effect=retrieve))
        self.builder = SimpleNamespace(build=build)
        self.generator = SimpleNamespace(generate=AsyncMock(return_value=GenerationResponse(
            request_id=self.request_id, status=GenerationStatus.ABSTAINED,
            answer="Insufficient evidence.",
        )))

    def pipeline(self, rewriter=None):
        return RAGPipeline(self.retriever, self.builder, self.generator, query_rewriter=rewriter)

    def rewriter(self, text, mode="always"):
        chain = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(
            content=text, usage_metadata={"input_tokens": 12, "output_tokens": 4, "total_tokens": 16}
        )))
        return QueryRewriter(RewriteSettings(mode=mode), chain), chain

    async def test_disabled_preserves_original(self):
        r = await self.pipeline().run(RAGRequest(query="What is phishing?"))
        self.assertEqual(self.retrieved[0].query, r.query)
        self.assertIs(self.context_inputs[0], self.retrieved[0])
        self.assertEqual(r.diagnostics.query_rewriting["status"], "disabled")

    async def test_rewritten_retrieval_original_generation(self):
        rewriter, chain = self.rewriter('{"action":"rewrite","query":"How to identify fake emails?"}')
        r = await self.pipeline(rewriter).run(RAGRequest(query="fake mails help", enable_reranking=False))
        self.assertEqual(self.retriever.retrieve.call_args.args[0].enable_reranking, False)
        self.assertEqual(self.retrieved[0].query, "How to identify fake emails?")
        self.assertEqual(self.context_inputs[0].query, "fake mails help")
        self.assertEqual(self.generator.generate.call_args.args[0].query, "fake mails help")
        self.assertEqual(r.query, "fake mails help")
        chain.ainvoke.assert_awaited_once()
        diag = r.diagnostics.query_rewriting
        self.assertEqual(diag["usage"]["total_tokens"], 16)
        self.assertEqual(diag["status"], "rewritten")
        self.assertNotIn("original_query", diag)
        self.assertNotIn("retrieval_query", diag)

    async def test_trace_preserves_both_questions(self):
        rewriter, chain = self.rewriter('{"action":"rewrite","query":"How to identify fake emails?"}')
        trace = await self.pipeline(rewriter).run_with_trace(RAGRequest(query="fake mails help"))
        self.assertEqual(trace.request.query, "fake mails help")
        self.assertEqual(trace.context.query, "fake mails help")
        self.assertEqual(trace.response.query, "fake mails help")
        dumped = trace.model_dump(mode="json")
        self.assertEqual(dumped["retrieval"]["query"], "How to identify fake emails?")
        self.assertEqual(dumped["response"]["diagnostics"]["query_rewriting"]["status"], "rewritten")
        chain.ainvoke.assert_awaited_once()
        self.retriever.retrieve.assert_awaited_once()
        self.generator.generate.assert_awaited_once()

    async def test_bad_output_fallback(self):
        rewriter, _ = self.rewriter("not json")
        r = await self.pipeline(rewriter).run(RAGRequest(query="fake mails help"))
        self.assertEqual(self.retrieved[0].query, r.query)
        self.assertEqual(r.diagnostics.query_rewriting["status"], "fallback")

    async def test_conditional_skip(self):
        rewriter, chain = self.rewriter("not called", mode="conditional")
        r = await self.pipeline(rewriter).run(RAGRequest(query="What is phishing?"))
        self.assertEqual(r.diagnostics.query_rewriting["status"], "skipped")
        chain.ainvoke.assert_not_awaited()
        self.retriever.retrieve.assert_awaited_once()

    async def test_fallback_without_chain(self):
        rewriter = QueryRewriter(RewriteSettings(mode="always"))
        r = await self.pipeline(rewriter).run(RAGRequest(query="fake mails help"))
        self.assertEqual(r.diagnostics.query_rewriting["reason"], "chain_unavailable")
        self.assertEqual(self.retrieved[0].query, r.query)


if __name__ == "__main__":
    unittest.main()
