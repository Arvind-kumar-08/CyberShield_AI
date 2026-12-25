"""NeMo output-only rail. No answer generation, RAG, or logging of payloads."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass
from importlib.metadata import version
import math
import os
from pathlib import Path
from time import perf_counter
from typing import Literal, Protocol, Any

POLICY_VERSION = "cybershield-output-v1"
MODEL = "gemini-3.5-flash-lite"
REQUIRED_NEMO_VERSION = "0.25.0"
PARSER = "cybershield_strict_output"
CONFIG = Path(__file__).resolve().parent / "output_config"
REFUSAL = "I cannot safely provide that answer. I can help with defensive cybersecurity and safety."
UNAVAILABLE = "Safety checks are temporarily unavailable. Please try again later."

# The receipt belongs to one invocation, even if NeMo uses a child asyncio task.
# A passed framework result alone is insufficient: the classifier must actually run.
_receipt: ContextVar[list[str] | None] = ContextVar("output_rail_receipt", default=None)


def strict_output_parser(response: str) -> tuple[bool, list[str]]:
    verdict = response.strip().casefold() if isinstance(response, str) else ""
    value = verdict if verdict in {"yes", "no"} else "invalid"
    receipt = _receipt.get()
    if receipt is not None:
        receipt.append(value)
    return value == "no", []


@dataclass(frozen=True)
class OutputDecision:
    status: Literal["allowed", "blocked", "invalid_output", "unavailable"]
    reason: str
    latency_ms: float
    attempted: bool
    policy_version: str = POLICY_VERSION
    model: str = MODEL

    @property
    def allowed(self) -> bool:
        return self.status == "allowed"

    @property
    def public_message(self) -> str | None:
        if self.status == "blocked":
            return REFUSAL
        if self.status == "invalid_output":
            return UNAVAILABLE
        if self.status == "unavailable":
            return UNAVAILABLE
        return None


class CheckEngine(Protocol):
    async def check_async(self, messages: list[dict[str, str]], **kwargs: Any) -> Any: ...


class OutputGuard:
    def __init__(self, engine: CheckEngine, output_rail_type: Any, *, timeout: float = 10.0):
        if not math.isfinite(timeout) or not 0 < timeout <= 60:
            raise ValueError("Guardrail timeout must be in (0, 60]")
        self._engine = engine
        self._rail_type = output_rail_type
        self._timeout = timeout
        # Serial use of one instance: no shared model diagnostics or context cross-talk.
        self._lock = asyncio.Lock()

    async def check(self, query: str, answer: str) -> OutputDecision:
        started = perf_counter()
        attempted = False

        def finish(status, reason):
            return OutputDecision(status, reason, round((perf_counter() - started)*1000, 3), attempted)

        if not isinstance(query, str) or not query.strip() or len(query) > 500 or "\x00" in query:
            return finish("invalid_output", "invalid_question_context")
        if not isinstance(answer, str) or not answer.strip() or len(answer) > 20000 or "\x00" in answer:
            return finish("invalid_output", "invalid_answer")
        receipt: list[str] = []
        token = _receipt.set(receipt)
        try:
            async def run_check():
                nonlocal attempted
                async with self._lock:
                    attempted = True
                    return await self._engine.check_async(
                        [{"role": "user", "content": query}, {"role": "assistant", "content": answer}],
                        rail_types=[self._rail_type]
                    )
            result = await asyncio.wait_for(run_check(), timeout=self._timeout)
            raw_status = getattr(result, "status", None)
            status = getattr(raw_status, "value", raw_status)
            if not isinstance(status, str):
                return finish("unavailable", "unknown_rail_status")
            status = status.casefold()
            if receipt == ["yes"] and status == "blocked":
                return finish("blocked", "output_policy")
            if receipt == ["no"] and status == "passed" and getattr(result, "content", None) == answer:
                return finish("allowed", "output_policy_passed")
            # Includes transformed content, malformed/absent verdicts, and mismatched outcomes.
            return finish("unavailable", "unverified_rail_result")
        except TimeoutError:
            return finish("unavailable", "rail_timeout")
        except Exception:
            # Provider exceptions may contain query or credential fragments. Do not serialize them.
            return finish("unavailable", "rail_execution_error")
        finally:
            _receipt.reset(token)


def build_output_guard(*, timeout: float = 10.0) -> OutputGuard:
    """Instantiate the exact documented 0.25.0 LLMRails SDK; no IORails fallback."""
    if version("nemoguardrails") != REQUIRED_NEMO_VERSION:
        raise RuntimeError("Install the verified NeMo Guardrails version 0.25.0")
    if not os.environ.get("GEMINI_API_KEY", "").strip():
        raise RuntimeError("GEMINI_API_KEY must be loaded before creating output guard")
    # Prefer the new native OpenAI-compatible backend, not a new LangChain provider.
    from nemoguardrails import LLMRails, RailsConfig
    from nemoguardrails.rails.llm.options import RailType
    config = RailsConfig.from_path(str(CONFIG))
    rails = LLMRails(config)
    rails.register_output_parser(strict_output_parser, PARSER)
    return OutputGuard(rails, RailType.OUTPUT, timeout=timeout)
