"""Typed JSON-lines sink for the existing Alloy file targets.

No root logger interception, HTTP body interception, network calls, or raw
exception output. Single-process owner; Phase 36.4 will wire lifecycle and I/O.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
from threading import RLock
from uuid import UUID

from app.services.observability.logging_config import ObservabilityLoggingConfig
from app.services.observability.payload_sanitizer import sanitize_text
from app.services.observability.telemetry_schemas import HTTPRequestMetric


@dataclass(frozen=True)
class LogStats:
    event_writes: int = 0
    payload_writes: int = 0
    dropped: int = 0
    disabled: int = 0


class _QuietRotatingHandler(RotatingFileHandler):
    """Default logging.handleError would print the offending message to stderr."""
    failed = False

    def handleError(self, record):
        self.failed = True  # Never emit record, exception, or path to root logging.


class ObservabilityLogger:
    def __init__(self, config: ObservabilityLoggingConfig):
        self.config = config
        self._lock = RLock()
        self._handlers: dict[str, _QuietRotatingHandler] = {}
        self._counts = {"event_writes": 0, "payload_writes": 0, "dropped": 0, "disabled": 0}
        self._closed = False

    @property
    def stats(self):
        with self._lock:
            return LogStats(**self._counts)

    def _handler(self, stream: str):
        if stream not in self._handlers:
            self.config.log_dir.mkdir(parents=True, exist_ok=True)
            filename, size = (
                ("events.jsonl", self.config.event_max_bytes) if stream == "event"
                else ("payloads.jsonl", self.config.payload_max_bytes)
            )
            handler = _QuietRotatingHandler(
                self.config.log_dir / filename,
                maxBytes=size,
                backupCount=self.config.backup_count,
                encoding="ascii", delay=True,
            )
            handler.setFormatter(logging.Formatter("%(message)s"))
            self._handlers[stream] = handler
        return self._handlers[stream]

    def _write(self, stream: str, data: dict) -> bool:
        # Called only under owner lock. ASCII escapes preserve one-line framing,
        # and ensure the length test is byte-accurate even with Unicode input.
        line = json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        if len(line) + 2 > self.config.max_line_bytes:
            raise ValueError("Log line exceeds bound")
        handler = self._handler(stream)
        handler.failed = False
        record = logging.LogRecord("cybershield.observability", logging.INFO, "", 0, line, (), None)
        handler.handle(record)
        if handler.failed:
            self._counts["dropped"] += 1
            return False
        self._counts[f"{stream}_writes"] += 1
        return True

    @staticmethod
    def _timestamp():
        return datetime.now(timezone.utc).isoformat()

    def write_http_metric(self, metric: HTTPRequestMetric) -> bool:
        with self._lock:
            if not self.config.enabled:
                self._counts["disabled"] += 1
                return False
            try:
                if self._closed or type(metric) is not HTTPRequestMetric:
                    raise ValueError("Invalid or closed event writer")
                # Serialize only the Phase 36.1 typed contract, not raw responses.
                # Revalidate to catch constructed or mutated models.
                validated = HTTPRequestMetric.model_validate(metric.model_dump(mode="python"))
                data = validated.model_dump(mode="json")
                data.update(timestamp=self._timestamp(), event="rag_http_completed")
                if validated.rag is not None:
                    data["generation_usage"] = validated.rag.generation_usage().model_dump(mode="json")
                return self._write("event", data)
            except Exception:
                self._counts["dropped"] += 1
                return False

    def write_rag_payload(self, *, http_request_id: UUID, rag_request_id: UUID,
                          query: str, answer: str | None) -> bool:
        # No generic dictionary/headers/body entry point. Caller only supplies
        # validated AskRequest.query and public response.answer for authenticated RAG.
        with self._lock:
            if not self.config.enabled or not self.config.payload_enabled:
                self._counts["disabled"] += 1
                return False
            try:
                if self._closed or not isinstance(http_request_id, UUID) or not isinstance(rag_request_id, UUID):
                    raise ValueError("Invalid or closed payload writer")
                if not isinstance(query, str):
                    raise TypeError("Expected query string")
                q = sanitize_text(query, max_chars=self.config.max_payload_chars)
                a = sanitize_text(answer, max_chars=self.config.max_payload_chars)
                return self._write("payload", {
                    "schema_version": 1,
                    "timestamp": self._timestamp(),
                    "event": "rag_payload",
                    "http_request_id": str(http_request_id),
                    "rag_request_id": str(rag_request_id),
                    "query": q.text,
                    "answer": a.text,
                    "query_redacted": q.redacted,
                    "answer_redacted": a.redacted,
                    "query_truncated": q.truncated,
                    "answer_truncated": a.truncated,
                })
            except Exception:
                self._counts["dropped"] += 1
                return False

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for handler in self._handlers.values():
                try:
                    handler.close()
                except Exception:
                    self._counts["dropped"] += 1
            self._handlers.clear()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
