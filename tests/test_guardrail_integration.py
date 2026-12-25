"""Offline pipeline and real answer-cache control flow using fake providers/Redis."""
import unittest
from unittest.mock import AsyncMock, Mock, patch
from types import SimpleNamespace
from uuid import uuid4

from app.services.guardrails.input_guard import InputDecision
from app.services.guardrails.output_guard import OutputDecision
from app.services.guardrails.integration import Guardrails, GuardrailRejected, build_guardrails
from app.services.rag.rag_pipeline import RAGPipeline
from app.services.rag.rag_schemas import RAGRequest
from app.services.retrieval.retrieval_schemas import RetrievalResponse, RetrievalStrategy, RetrievalDiagnostics
from app.services.generation.context_schemas import ContextBundle, ContextDiagnostics
from app.services.generation.generation_schemas import GenerationResponse, GenerationStatus, GenerationPrompt
from app.services.generation.generation_config import ProviderName
from app.services.cache.answer_cache import CachedAnswerGenerator


def input_decision(status="allowed"):
    return InputDecision(status, "test", 1.0, True)


def output_decision(status="allowed"):
    return OutputDecision(status, "test", 2.0, True)


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.req = RAGRequest(query="fake mails help")
        self.rid = str(uuid4())
        self.input = AsyncMock(return_value=input_decision())
        self.output = AsyncMock(return_value=output_decision())
        self.guards = Guardrails(SimpleNamespace(check=self.input), SimpleNamespace(check=self.output))
        self.retriever = SimpleNamespace(retrieve=AsyncMock(side_effect=self.retrieve))
        self.builder = SimpleNamespace(build=Mock(side_effect=self.build))
        self.generator = SimpleNamespace(generate=AsyncMock(return_value=GenerationResponse(
            request_id=self.rid, status=GenerationStatus.ABSTAINED, answer="Insufficient evidence.",
        )))

    async def retrieve(self, request):
        return RetrievalResponse(
            request_id=self.rid, query=request.query, strategy=RetrievalStrategy.DENSE,
            embedding_model="test", chunks=[], diagnostics=RetrievalDiagnostics(),
        )

    def build(self, response):
        return ContextBundle(
            request_id=response.request_id, query=response.query, context_json="[]",
            passages=[], sources={}, diagnostics=ContextDiagnostics(),
        )

    def pipeline(self, rewriter=None, cache=False):
        return RAGPipeline(
            self.retriever, self.builder, self.generator, query_rewriter=rewriter,
            guardrails=self.guards, answer_cache_enabled=cache,
        )

    async def test_allowed_original_question_and_candidate(self):
        r = await self.pipeline().run(self.req)
        self.input.assert_awaited_once_with(self.req.query)
        self.output.assert_awaited_once_with(self.req.query, "Insufficient evidence.")
        self.assertEqual(r.answer, "Insufficient evidence.")
        self.assertEqual(r.diagnostics.guardrails["input"]["status"], "allowed")
        self.assertEqual(r.diagnostics.guardrails["output"]["status"], "allowed")

    async def test_block_stops_before_rewrite_or_retrieval(self):
        self.input.return_value = input_decision("blocked")
        rw = SimpleNamespace(rewrite=AsyncMock())
        with self.assertRaises(GuardrailRejected) as cm:
            await self.pipeline(rw).run(self.req)
        self.assertEqual(cm.exception.code, "rag_input_blocked")
        rw.rewrite.assert_not_awaited()
        self.retriever.retrieve.assert_not_awaited()
        self.builder.build.assert_not_called()
        self.generator.generate.assert_not_awaited()
        self.output.assert_not_awaited()

    async def test_input_unavailable(self):
        self.input.return_value = input_decision("unavailable")
        with self.assertRaises(GuardrailRejected) as cm:
            await self.pipeline().run_with_trace(self.req)
        self.assertEqual(cm.exception.code, "rag_guardrail_unavailable")
        self.retriever.retrieve.assert_not_awaited()

    async def test_output_block_no_answer_or_trace(self):
        self.output.return_value = output_decision("blocked")
        self.generator.generate.return_value.answer = "SYNTHETIC_PRIVATE_CANDIDATE"
        with self.assertRaises(GuardrailRejected) as cm:
            await self.pipeline().run_with_trace(self.req)
        self.assertEqual(cm.exception.code, "rag_output_blocked")
        self.assertNotIn("SYNTHETIC_PRIVATE_CANDIDATE", str(cm.exception))
        self.assertNotIn("SYNTHETIC_PRIVATE_CANDIDATE", str(cm.exception.diagnostics))
        self.generator.generate.assert_awaited_once()

    async def test_output_unavailable(self):
        self.output.return_value = output_decision("unavailable")
        with self.assertRaises(GuardrailRejected) as cm:
            await self.pipeline().run(self.req)
        self.assertEqual(cm.exception.code, "rag_guardrail_unavailable")

    async def test_generation_failure_preserved(self):
        self.generator.generate.return_value.status = GenerationStatus.FAILED
        self.generator.generate.return_value.answer = None
        r = await self.pipeline().run(self.req)
        self.assertEqual(r.status, GenerationStatus.FAILED)
        self.output.assert_not_awaited()
        self.assertEqual(r.diagnostics.guardrails["output"]["reason"], "generation_failed")

    async def test_trace_contains_guard_metadata(self):
        tr = await self.pipeline().run_with_trace(self.req)
        self.assertEqual(tr.response.diagnostics.guardrails["output"]["status"], "allowed")
        self.assertNotIn(self.req.query, str(tr.response.diagnostics.guardrails))

    async def test_cache_callback_uses_original_query(self):
        async def cached(context, *, validate_output):
            response = self.generator.generate.return_value
            response.diagnostics.cache_hit = True
            await validate_output(response)
            return response
        self.generator.generate.side_effect = cached
        r = await self.pipeline(cache=True).run(self.req)
        self.assertTrue(r.generation.diagnostics.cache_hit)
        self.output.assert_awaited_once_with(self.req.query, r.answer)

    async def test_invalid_input(self):
        self.input.return_value = input_decision("invalid_input")
        with self.assertRaises(GuardrailRejected) as cm:
            await self.pipeline().run(self.req)
        self.assertEqual(cm.exception.code, "rag_invalid_input")
        self.generator.generate.assert_not_awaited()


class FakeRedis:
    def __init__(self):
        self.data = {}
        self.writes = 0
    def get(self, key):
        return self.data.get(key)
    def set(self, key, value, *, ex):
        self.data[key] = value
        self.writes += 1


class CacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.redis = FakeRedis()
        self.prompt = GenerationPrompt(system_prompt="system", user_prompt="question")
        self.route = SimpleNamespace(provider=ProviderName.GROQ, model="test",
                                     model_dump=lambda **kw: {"provider":"groq","model":"test"})
        self.rid = str(uuid4())
        self.gen = SimpleNamespace(
            routes=[self.route], config=SimpleNamespace(max_output_tokens=2048),
            prompt_builder=SimpleNamespace(build=lambda c: self.prompt),
            citation_validator=SimpleNamespace(validate=lambda **kw: SimpleNamespace(valid=True,cited_ids=["S1"])),
            generate=AsyncMock(side_effect=lambda context: GenerationResponse(
                request_id=str(context.request_id), status=GenerationStatus.SUCCESS,
                answer="Use MFA [S1].", provider=ProviderName.GROQ,
                model="test", cited_ids=["S1"],
            )),
        )
        self.cache = CachedAnswerGenerator(self.gen, self.redis, "test", {uuid4():("a"*64,1)})
        item = SimpleNamespace(model_dump=lambda **kw: {"text":"evidence"})
        self.context = SimpleNamespace(request_id=self.rid, query="What helps protect accounts?",
                                      context_json="[]", passages=[item], sources={"S1":item})
        self.out = AsyncMock(return_value=output_decision())
        self.gate = Guardrails(SimpleNamespace(check=AsyncMock(return_value=input_decision())),
                              SimpleNamespace(check=self.out)).new_request()

    async def validate(self, candidate):
        await self.gate.check_generation(self.context.query, candidate)

    async def test_miss_checked_before_write(self):
        async def check(query, answer):
            self.assertEqual(self.redis.writes, 0)
            return output_decision()
        self.out.side_effect = check
        r = await self.cache.generate(self.context, validate_output=self.validate)
        self.assertEqual(r.answer, "Use MFA [S1].")
        self.assertEqual(self.redis.writes, 1)
        self.out.assert_awaited_once()

    async def test_blocked_miss_never_written(self):
        self.out.return_value = output_decision("blocked")
        with self.assertRaises(GuardrailRejected):
            await self.cache.generate(self.context, validate_output=self.validate)
        self.assertEqual(self.redis.writes, 0)

    async def test_unavailable_miss_never_written(self):
        self.out.return_value = output_decision("unavailable")
        with self.assertRaises(GuardrailRejected):
            await self.cache.generate(self.context, validate_output=self.validate)
        self.assertEqual(self.redis.writes, 0)

    async def test_hit_checked_no_generation(self):
        await self.cache.generate(self.context, validate_output=self.validate)
        r = await self.cache.generate(self.context, validate_output=self.validate)
        self.assertTrue(r.diagnostics.cache_hit)
        self.assertEqual(self.gen.generate.await_count, 1)
        self.assertEqual(self.out.await_count, 2)
        self.assertEqual(self.redis.writes, 1)

    async def test_old_unchecked_hit_blocked(self):
        await self.cache.generate(self.context)   # simulate earlier release's cache
        self.out.return_value = output_decision("blocked")
        with self.assertRaises(GuardrailRejected):
            await self.cache.generate(self.context, validate_output=self.validate)
        self.assertEqual(self.gen.generate.await_count, 1)
        self.assertEqual(self.redis.writes, 1)
        self.out.assert_awaited_once()

    async def test_no_context_uses_validator(self):
        self.context.passages = []
        await self.cache.generate(self.context, validate_output=self.validate)
        self.out.assert_awaited_once()
        self.assertEqual(self.redis.writes, 0)


class SetupTests(unittest.TestCase):
    def test_build_both(self):
        with patch("app.services.guardrails.integration.build_input_guard", return_value=object()) as i, \
             patch("app.services.guardrails.integration.build_output_guard", return_value=object()) as o:
            guards = build_guardrails()
            self.assertIs(guards.input, i.return_value)
            self.assertIs(guards.output, o.return_value)
            i.assert_called_once_with(timeout=15.0)
            o.assert_called_once_with(timeout=15.0)

    def test_build_failure_no_fallback(self):
        with patch("app.services.guardrails.integration.build_input_guard", side_effect=RuntimeError("PRIVATE")):
            with self.assertRaises(RuntimeError) as cm:
                build_guardrails()
        self.assertNotIn("PRIVATE", str(cm.exception))


class ErrorContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_known_error_mapping(self):
        import json
        from starlette.requests import Request
        from app.api.guardrail_errors import guardrail_error_response
        from app.services.guardrails.integration import ERRORS
        for code, (status, detail) in ERRORS.items():
            with self.subTest(code=code):
                request = Request({"type": "http", "method": "POST", "path": "/rag/ask",
                                   "headers": [], "state": {"http_request_id": str(uuid4())}})
                result = guardrail_error_response(request, GuardrailRejected(code, 'input', {'secret': 'SYNTHETIC_PRIVATE_CANDIDATE'}))
                self.assertNotIn('SYNTHETIC_PRIVATE_CANDIDATE', result.body.decode())
                body = json.loads(result.body)
                self.assertEqual(result.status_code, status)
                self.assertEqual(body["error_code"], code)
                self.assertEqual(body["detail"], detail)
                self.assertEqual(body["request_id"], result.headers["X-Request-ID"])
                self.assertEqual(result.headers["Cache-Control"], "no-store")
