import logging
import time

from app.services.retrieval.retrieval_schemas import (
    RetrievalRequest,
)

from app.services.retrieval.retrieval_orchestrator import (
    RetrievalOrchestrator,
)

from app.services.generation.context_builder import (
    ContextBuilder,
)

from app.services.generation.llm_orchestrator import (
    LLMOrchestrator,
)

from app.services.generation.generation_schemas import (
    GenerationStatus,
)

from app.services.rag.rag_schemas import (
    RAGRequest,
    RAGResponse,
    RAGDiagnostics,
)

from app.services.rag.evaluation_schemas import (
    RAGEvaluationTrace,
)


logger = logging.getLogger(__name__)


class RAGPipeline:

    def __init__(
        self,
        retrieval_orchestrator: RetrievalOrchestrator,
        context_builder: ContextBuilder,
        llm_orchestrator: LLMOrchestrator,
        query_rewriter=None,
        guardrails=None,
        answer_cache_enabled=False,
    ):

        self.retrieval_orchestrator = (
            retrieval_orchestrator
        )

        self.context_builder = context_builder

        self.llm_orchestrator = llm_orchestrator
        self.query_rewriter = query_rewriter
        self.guardrails = guardrails
        self.answer_cache_enabled = answer_cache_enabled

    @staticmethod
    def elapsed_ms(started: float) -> float:

        return round(
            (time.perf_counter() - started) * 1000,
            3,
        )

    # -------------------------------------------------
    # Public method: Normal RAG execution
    # -------------------------------------------------

    async def run(
        self,
        request: RAGRequest,
    ) -> RAGResponse:

        response, _ = await self._execute(
            request=request,
            capture_trace=False,
        )

        return response

    # -------------------------------------------------
    # Public method: Evaluation execution
    # -------------------------------------------------

    async def run_with_trace(
        self,
        request: RAGRequest,
    ) -> RAGEvaluationTrace:

        _, trace = await self._execute(
            request=request,
            capture_trace=True,
        )

        if trace is None:

            raise RuntimeError(
                "Evaluation trace was not generated"
            )

        return trace

    # -------------------------------------------------
    # Internal shared RAG execution
    # -------------------------------------------------

    async def _execute(
        self,
        request: RAGRequest,
        capture_trace: bool,
    ) -> tuple[
        RAGResponse,
        RAGEvaluationTrace | None,
    ]:

        pipeline_started = time.perf_counter()
        guard_run = self.guardrails.new_request() if self.guardrails is not None else None
        if guard_run is not None:
            await guard_run.check_input(request.query)

        request_snapshot = (
            request.model_copy(deep=True)
            if capture_trace
            else None
        )

        # -------------------------------------------------
        # Stage 0: Optional query rewriting (retrieval only)
        # -------------------------------------------------

        effective_query = request.query
        rewrite_diagnostics = {
            "status": "disabled", "reason": "mode_off",
            "attempted": False, "latency_ms": 0.0,
            "model": None, "prompt_version": None,
            "usage": {"input_tokens": None, "output_tokens": None, "total_tokens": None},
        }
        if self.query_rewriter is not None:
            rewrite = await self.query_rewriter.rewrite(request.query)
            effective_query = rewrite.retrieval_query
            rewrite_diagnostics = rewrite.model_dump(
                mode="json", exclude={"original_query", "retrieval_query"}
            )

        # -------------------------------------------------
        # Stage 1: Retrieval
        # -------------------------------------------------

        retrieval_started = time.perf_counter()

        retrieval_request = RetrievalRequest(
            query=effective_query,

            enable_reranking=(
                request.enable_reranking
            ),
        )

        retrieval_response = (
            await self.retrieval_orchestrator.retrieve(
                retrieval_request
            )
        )

        retrieval_latency = self.elapsed_ms(
            retrieval_started
        )

        # Capture original retrieval result.
        # Only executed during evaluation.

        retrieval_snapshot = (
            retrieval_response.model_dump(mode="json")
            if capture_trace
            else None
        )

        # -------------------------------------------------
        # Stage 2: Context Assembly
        # -------------------------------------------------

        context_started = time.perf_counter()

        # Preserve raw retrieval response for the trace and cache. Generation
        # receives the original question plus exactly the retrieved evidence.
        generation_input = retrieval_response
        if retrieval_response.query != request.query:
            generation_input = retrieval_response.model_copy(
                update={"query": request.query}
            )
        context = self.context_builder.build(generation_input)

        context_latency = self.elapsed_ms(
            context_started
        )

        # Capture the exact ContextBundle before
        # passing it to answer generation.

        context_snapshot = (
            context.model_copy(deep=True)
            if capture_trace
            else None
        )

        # -------------------------------------------------
        # Stage 3: Answer Generation
        # -------------------------------------------------

        generation_started = time.perf_counter()

        if guard_run is not None and self.answer_cache_enabled:
            async def validate_output(candidate):
                await guard_run.check_generation(request.query, candidate)
            generation_response = await self.llm_orchestrator.generate(
                context, validate_output=validate_output
            )
        else:
            generation_response = await self.llm_orchestrator.generate(context)
            if guard_run is not None:
                await guard_run.check_generation(request.query, generation_response)

        generation_latency = self.elapsed_ms(
            generation_started
        )

        # -------------------------------------------------
        # Stage 4: Source resolution
        # -------------------------------------------------

        sources = []

        if (
            generation_response.status
            == GenerationStatus.SUCCESS
        ):

            for citation_id in dict.fromkeys(
                generation_response.cited_ids
            ):

                if citation_id not in context.sources:

                    raise RuntimeError(
                        "Validated citation is missing "
                        "from context source mapping"
                    )

                sources.append(
                    context.sources[citation_id]
                )

        # -------------------------------------------------
        # Stage 5: Diagnostics
        # -------------------------------------------------

        diagnostics = RAGDiagnostics(

            query_rewriting=rewrite_diagnostics,
            guardrails=guard_run.diagnostics() if guard_run is not None else {},

            retrieval_latency_ms=retrieval_latency,

            context_latency_ms=context_latency,

            generation_latency_ms=generation_latency,

            total_latency_ms=self.elapsed_ms(
                pipeline_started
            ),

            retrieved_chunk_count=len(
                retrieval_response.chunks
            ),

            context_passage_count=len(
                context.passages
            ),

            cited_source_count=len(sources),

            retrieval_strategy=(
                retrieval_response.strategy.value
            ),

            retrieval_diagnostics=(
                retrieval_response.diagnostics.model_dump(
                    mode="json"
                )
            ),

            context_diagnostics=(
                context.diagnostics.model_dump(
                    mode="json"
                )
            ),
        )

        # -------------------------------------------------
        # Stage 6: Final response
        # -------------------------------------------------

        response = RAGResponse(

            request_id=str(
                retrieval_response.request_id
            ),

            query=request.query,

            status=generation_response.status,

            answer=generation_response.answer,

            sources=sources,

            generation=generation_response,

            diagnostics=diagnostics,
        )

        response.diagnostics.total_latency_ms = (
            self.elapsed_ms(
                pipeline_started
            )
        )

        # -------------------------------------------------
        # Stage 7: Optional evaluation trace
        # -------------------------------------------------

        trace = None

        if capture_trace:

            if (
                request_snapshot is None
                or retrieval_snapshot is None
                or context_snapshot is None
            ):

                raise RuntimeError(
                    "Incomplete evaluation trace"
                )

            trace = RAGEvaluationTrace(

                request=request_snapshot,

                retrieval=retrieval_snapshot,

                context=context_snapshot,

                response=response.model_copy(
                    deep=True
                ),
            )

        # -------------------------------------------------
        # Stage 8: Structured logging
        # -------------------------------------------------

        logger.info(
            "query_rewrite_completed request_id=%s status=%s attempted=%s latency_ms=%s input_tokens=%s output_tokens=%s",
            response.request_id, rewrite_diagnostics["status"], rewrite_diagnostics["attempted"],
            rewrite_diagnostics["latency_ms"], rewrite_diagnostics["usage"]["input_tokens"],
            rewrite_diagnostics["usage"]["output_tokens"],
        )

        logger.info(

            "rag_pipeline_completed",

            extra={

                "request_id": response.request_id,

                "status": response.status.value,

                "retrieval_latency_ms": (
                    diagnostics.retrieval_latency_ms
                ),

                "context_latency_ms": (
                    diagnostics.context_latency_ms
                ),

                "generation_latency_ms": (
                    diagnostics.generation_latency_ms
                ),

                "total_latency_ms": (
                    diagnostics.total_latency_ms
                ),

                "retrieved_chunks": (
                    diagnostics.retrieved_chunk_count
                ),

                "cited_sources": (
                    diagnostics.cited_source_count
                ),

                "trace_captured": capture_trace,
            },
        )

        return response, trace
