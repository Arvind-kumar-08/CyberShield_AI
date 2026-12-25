"""Request-local decisions using application-owned, verified NeMo engines."""
from dataclasses import asdict, dataclass
import logging
from typing import Any

from app.services.guardrails.input_guard import build_input_guard
from app.services.guardrails.output_guard import build_output_guard
from app.services.generation.generation_schemas import GenerationStatus

logger = logging.getLogger(__name__)

ERRORS = {
    "rag_input_blocked": (403, "This request cannot be processed under the cybersecurity safety policy."),
    "rag_output_blocked": (403, "The generated answer cannot safely be provided. Please ask a defensive cybersecurity question."),
    "rag_guardrail_unavailable": (503, "Safety checks are temporarily unavailable. Please try again later."),
    "rag_invalid_input": (422, "Submit a valid non-empty question of at most 500 characters."),
}

class GuardrailRejected(RuntimeError):
    """Safe to transport as an error code; never includes candidate text."""
    def __init__(self, code: str, stage: str, diagnostics: dict):
        self.code = code
        self.stage = stage
        self.diagnostics = diagnostics
        super().__init__(ERRORS[code][1])


@dataclass(frozen=True)
class Guardrails:
    input: Any
    output: Any

    def new_request(self):
        return GuardrailRun(self)


def _quiet_nemo():
    # Keep NeMo's verbose prompts and provider errors out of app logging.
    # New descendants inherit this level, existing ones are also restricted.
    logging.getLogger("nemoguardrails").setLevel(logging.CRITICAL + 1)
    for name in tuple(logging.root.manager.loggerDict):
        if name.startswith("nemoguardrails."):
            logging.getLogger(name).setLevel(logging.CRITICAL + 1)


def build_guardrails():
    """Build once per RAG resource owner, fail startup rather than bypass."""
    _quiet_nemo()
    try:
        return Guardrails(
            input=build_input_guard(timeout=15.0),
            output=build_output_guard(timeout=15.0),
        )
    except Exception:
        raise RuntimeError("CyberShield guardrails initialization failed; check NeMo and Groq configuration") from None
    finally:
        _quiet_nemo()


class GuardrailRun:
    def __init__(self, guards: Guardrails):
        self.guards = guards
        self._input = {"status": "not_run"}
        self._output = {"status": "not_run"}

    def diagnostics(self):
        return {"input": dict(self._input), "output": dict(self._output)}

    def _record(self, stage, decision):
        record = asdict(decision)
        if stage == "input":
            self._input = record
        else:
            self._output = record
        logger.info(
            "guardrail_checked stage=%s status=%s reason=%s latency_ms=%s attempted=%s policy=%s",
            stage, decision.status, decision.reason, decision.latency_ms,
            decision.attempted, decision.policy_version,
        )
        if decision.status == "allowed":
            return
        if decision.status == "blocked":
            code = "rag_input_blocked" if stage == "input" else "rag_output_blocked"
        elif stage == "input" and decision.status == "invalid_input":
            code = "rag_invalid_input"
        else:
            code = "rag_guardrail_unavailable"
        raise GuardrailRejected(code, stage, self.diagnostics())

    async def check_input(self, query):
        decision = await self.guards.input.check(query)
        self._record("input", decision)

    async def check_generation(self, query, response):
        # A provider failure is already an operational error; never present it
        # as an answer or send raw provider diagnostics to a second model.
        if response.status == GenerationStatus.FAILED:
            self._output = {"status": "not_run", "reason": "generation_failed"}
            return
        if response.status not in (GenerationStatus.SUCCESS, GenerationStatus.ABSTAINED):
            raise GuardrailRejected("rag_guardrail_unavailable", "output", self.diagnostics())
        decision = await self.guards.output.check(query, response.answer)
        self._record("output", decision)
