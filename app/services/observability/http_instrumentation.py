"""Observe the protected RAG endpoint without reading HTTP bodies or headers."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from time import perf_counter
from uuid import UUID

from app.services.observability.logging_config import ObservabilityLoggingConfig
from app.services.observability.metrics import capture_rag_metrics
from app.services.observability.structured_logger import ObservabilityLogger
from app.services.observability.telemetry_schemas import HTTPRequestMetric, RAGMetrics, GuardrailMetric
from app.services.observability.guardrail_metrics import capture_guardrails, project_guardrails
from app.services.guardrails.integration import GuardrailRejected

logger = logging.getLogger(__name__)
_STATE = "_cybershield_rag_observation"
_ROUTE = "/api/v1/rag/ask"


@dataclass
class _RequestObservation:
    payload_enabled: bool
    user_id: UUID | None = None
    pipeline_state: str = "not_started"
    rag: RAGMetrics | None = None
    guardrails: GuardrailMetric | None = None
    payload: tuple[str, str] | None = None


@dataclass(frozen=True)
class _PendingEvent:
    metric: HTTPRequestMetric
    payload: tuple[str, str] | None = None


class ObservationRuntime:
    """One bounded queue and one writer per server process.

    Enqueue is nonblocking. A full queue drops the entire record. Disk I/O
    runs off the event loop; shutdown drains accepted items. Not durable.
    """
    def __init__(self, config: ObservabilityLoggingConfig, *, capacity=128):
        if not 1 <= capacity <= 1024:
            raise ValueError("Invalid observation queue capacity")
        self.config = config
        self.sink = ObservabilityLogger(config)
        self.queue = asyncio.Queue(maxsize=capacity)
        self.accepting = False
        self.queue_dropped = 0
        self.worker_errors = 0
        self.capture_errors = 0
        self._task = None

    async def start(self):
        if self._task is not None or not self.config.enabled:
            return
        self.accepting = True
        self._task = asyncio.create_task(self._worker())

    def submit(self, metric, payload=None):
        if not self.accepting or self._task is None or self._task.done():
            self.queue_dropped += 1
            return False
        try:
            self.queue.put_nowait(_PendingEvent(metric, payload))
            return True
        except asyncio.QueueFull:
            self.queue_dropped += 1
            return False

    def _write(self, item):
        written = self.sink.write_http_metric(item.metric)
        if written and item.payload is not None and item.metric.rag is not None:
            query, answer = item.payload
            self.sink.write_rag_payload(
                http_request_id=item.metric.http_request_id,
                rag_request_id=item.metric.rag.rag_request_id,
                query=query, answer=answer,
            )

    async def _worker(self):
        while True:
            item = await self.queue.get()
            try:
                if item is None:
                    return
                try:
                    await asyncio.to_thread(self._write, item)
                except Exception:
                    self.worker_errors += 1
            finally:
                self.queue.task_done()

    async def close(self):
        self.accepting = False
        if self._task is not None:
            # Sentinel follows already queued items. Never abandon a live
            # file-write thread and close its handler concurrently.
            if not self._task.done():
                await self.queue.put(None)
            await self._task
            self._task = None
        await asyncio.to_thread(self.sink.close)
        stats = self.sink.stats
        logger.info("observability_stopped events=%d payloads=%d sink_drops=%d queue_drops=%d worker_errors=%d capture_errors=%d",
                    stats.event_writes, stats.payload_writes, stats.dropped,
                    self.queue_dropped, self.worker_errors, self.capture_errors)


def observed_lifespan(original, *, app_env):
    """Wrap existing application lifespan without altering resource ownership."""
    @asynccontextmanager
    async def lifespan(app):
        async with original(app):
            runtime = None
            app.state.observation_runtime = None
            try:
                config = ObservabilityLoggingConfig.from_env(app_env=str(getattr(app_env, "value", app_env)))
                if config.enabled:
                    runtime = ObservationRuntime(config)
                    await runtime.start()
                    app.state.observation_runtime = runtime
                    logger.info("observability_started payload_enabled=%s", config.payload_enabled)
            except Exception:
                logger.warning("observability_configuration_unavailable")
                if runtime is not None:
                    await runtime.close()
                    runtime = None
            try:
                yield
            finally:
                app.state.observation_runtime = None
                if runtime is not None:
                    try:
                        await runtime.close()
                    except Exception:
                        logger.warning("observability_shutdown_incomplete")
    return lifespan


class RAGObservationMiddleware:
    """Register after configure_http so this wraps existing correlation middleware."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (scope["type"] != "http" or scope.get("method") != "POST"
                or scope.get("path") != _ROUTE):
            await self.app(scope, receive, send)
            return
        app = scope.get("app")
        runtime = getattr(getattr(app, "state", None), "observation_runtime", None)
        if runtime is None or not runtime.accepting:
            await self.app(scope, receive, send)
            return

        obs = _RequestObservation(payload_enabled=runtime.config.payload_enabled)
        state = scope.setdefault("state", {})
        state[_STATE] = obs
        started_at = datetime.now(timezone.utc)
        started = perf_counter()
        status = None
        complete = False

        async def observed_send(message):
            nonlocal status, complete
            await send(message)
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                complete = True

        try:
            await self.app(scope, receive, observed_send)
        finally:
            try:
                metric = HTTPRequestMetric(
                    http_request_id=UUID(state["http_request_id"]),
                    started_at=started_at, user_id=obs.user_id, http_status=status,
                    duration_ms=(perf_counter() - started) * 1000,
                    pipeline_state=obs.pipeline_state, rag=obs.rag, guardrails=obs.guardrails,
                )
                payload = obs.payload if complete and status == 200 else None
                runtime.submit(metric, payload)
            except Exception:
                runtime.capture_errors += 1
            finally:
                # Never retain request content in scope after completion.
                state.pop(_STATE, None)


def _observation(request):
    return getattr(request.state, _STATE, None)


async def observe_rag_run(request, user, service, rag_request):
    """Called by existing authenticated route; project while lease is held."""
    obs = _observation(request)
    if obs is not None:
        try:
            if not isinstance(user.id, UUID):
                raise TypeError("Expected validated UUID")
            obs.user_id = user.id
            obs.pipeline_state = "failed_without_result"
        except Exception:
            obs.pipeline_state = "unknown"
    try:
        result = await service.run(rag_request)
    except GuardrailRejected as exc:
        if obs is not None and obs.user_id is not None:
            try:
                obs.guardrails = project_guardrails(exc.diagnostics, exc.code, exc.stage)
            except Exception:
                pass  # Telemetry must not change the safety decision.
        raise
    if obs is not None and obs.user_id is not None:
        try:
            obs.guardrails = capture_guardrails(result)
        except Exception:
            pass  # Preserve the original RAG result.
    if obs is not None and obs.user_id is not None:
        try:
            obs.rag = capture_rag_metrics(result, service)
            obs.pipeline_state = "returned"
        except Exception:
            obs.rag = None
            obs.pipeline_state = "unknown"
    return result


def observe_public_answer(request, query, public_response):
    """Only a mapped public answer, never the raw provider response."""
    obs = _observation(request)
    if obs is None or not obs.payload_enabled or obs.rag is None:
        return
    try:
        if (obs.rag.status not in {"success", "abstained"}
                or public_response.status != obs.rag.status
                or UUID(public_response.request_id) != obs.rag.rag_request_id
                or type(query) is not str or type(public_response.answer) is not str):
            return
        # Do not enqueue unbounded inputs; the sink sanitizes the whole field
        # before truncation. Omit excessively large responses entirely.
        if len(query) <= 500 and len(public_response.answer) <= 24000:
            obs.payload = (query, public_response.answer)
    except Exception:
        return
