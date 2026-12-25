"""Read-only client for the local, loopback Loki service. No user-supplied LogQL."""
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
import json
from threading import BoundedSemaphore
from urllib.request import ProxyHandler, HTTPRedirectHandler, build_opener
from urllib.parse import urlencode
from uuid import UUID

from app.schemas.monitoring import RequestEvent, RequestPayload, RequestPage, RequestSummary

# Local development and the fixed Compose DNS service are the only destinations.
import os as _compose_os
LOKI_URL = _compose_os.environ.get("CYBERSHIELD_LOKI_URL", "http://127.0.0.1:3100")
if LOKI_URL not in {"http://127.0.0.1:3100", "http://loki:3100"}:
    raise ValueError("Invalid CYBERSHIELD_LOKI_URL")
MAX_REPLY_BYTES = 8 * 1024 * 1024
MAX_LINES = 101
MAX_LINE_BYTES = 48 * 1024
_SLOTS = BoundedSemaphore(4)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class MonitoringUnavailable(RuntimeError):
    pass


class MonitoringNotFound(LookupError):
    pass


class InvalidWindow(ValueError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def ns(value: datetime) -> int:
    delta = value - _EPOCH
    return ((delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds) * 1000


@dataclass(frozen=True)
class QueryWindow:
    start: datetime
    end: datetime

    @classmethod
    def resolve(cls, start=None, end=None, *, now=None, default_hours=1):
        now = now or datetime.now(timezone.utc)
        end = end if end is not None else now
        if end.tzinfo is None or end.utcoffset() is None:
            raise InvalidWindow("Timezone required")
        start = start if start is not None else end - timedelta(hours=default_hours)
        if start.tzinfo is None or start.utcoffset() is None:
            raise InvalidWindow("Timezone required")
        start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        if (start >= end or end > now or end - start > timedelta(days=7)
                or start < now - timedelta(days=29)):
            raise InvalidWindow("Invalid or excessive query range")
        return cls(start=start, end=end)


@dataclass(frozen=True)
class LogRow:
    timestamp_ns: int
    line: str


def _query(kind, *, request_id=None, user_id=None, http_status=None, rag_status=None):
    if kind not in ("event", "payload"):
        raise ValueError("Unknown stream")
    if request_id is not None and not isinstance(request_id, UUID):
        raise ValueError("Invalid request identifier")
    if user_id is not None and not isinstance(user_id, UUID):
        raise ValueError("Invalid user identifier")
    if http_status is not None and (type(http_status) is not int or not 100 <= http_status <= 599):
        raise ValueError("Invalid status")
    if rag_status is not None and rag_status not in ("success", "abstained", "failed"):
        raise ValueError("Invalid RAG status")
    if kind == "payload" and (request_id is None or any(v is not None for v in (user_id, http_status, rag_status))):
        raise ValueError("Payload queries require a single request identifier")
    query = '{service="cybershield-api",environment="local",log_type="' + kind + '"}'
    if request_id:
        query += ' |= ' + json.dumps(str(request_id))
    if user_id:
        query += ' |= ' + json.dumps(str(user_id))
    fields, checks = [], []
    for field, alias, value in (
        ("http_request_id", "f_request", request_id),
        ("user_id", "f_user", user_id),
        ("http_status", "f_status", http_status),
        ("rag.status", "f_rag", rag_status),
    ):
        if value is not None:
            fields.append(alias + "=" + json.dumps(field))
            checks.append(alias + "=" + json.dumps(str(value)))
    if fields:
        query += " | json " + ", ".join(fields) + ' | __error__="" | ' + " and ".join(checks)
    return query


class LokiClient:
    def __init__(self):
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    def _fetch(self, *, query: str, kind: str, start_ns: int, end_ns: int, limit: int):
        if not 1 <= limit <= MAX_LINES or start_ns >= end_ns:
            raise ValueError("Invalid query bounds")
        params = urlencode({"query": query, "start": str(start_ns), "end": str(end_ns),
                            "limit": limit, "direction": "backward"})
        if not _SLOTS.acquire(blocking=False):
            raise MonitoringUnavailable("Monitoring query busy")
        try:
            with self._opener.open(LOKI_URL + "/loki/api/v1/query_range?" + params, timeout=5) as response:
                raw = response.read(MAX_REPLY_BYTES + 1)
            if len(raw) > MAX_REPLY_BYTES:
                raise ValueError("Oversized response")
            data = json.loads(raw)
            if data["status"] != "success" or data["data"]["resultType"] != "streams":
                raise ValueError("Unexpected response")
            streams = data["data"]["result"]
            if type(streams) is not list:
                raise ValueError("Invalid streams")
            rows = []
            for stream in streams:
                labels = stream["stream"]
                if any(labels.get(key) != val for key, val in (
                    ("service", "cybershield-api"), ("environment", "local"), ("log_type", kind)
                )):
                    raise ValueError("Mismatched stream")
                for stamp, line in stream["values"]:
                    if not isinstance(stamp, str) or not stamp.isascii() or not stamp.isdigit() or len(stamp)>20:
                        raise ValueError("Invalid timestamp")
                    stamp = int(stamp)
                    if not start_ns <= stamp < end_ns or type(line) is not str or len(line.encode("utf-8")) > MAX_LINE_BYTES:
                        raise ValueError("Invalid log row")
                    rows.append(LogRow(stamp, line))
                    if len(rows) > limit:
                        raise ValueError("Oversized row count")
            return sorted(rows, key=lambda row: row.timestamp_ns, reverse=True)
        except Exception:
            # Never forward upstream content, URL, query or exception text.
            raise MonitoringUnavailable("Monitoring query failed") from None
        finally:
            _SLOTS.release()

    def _events(self, window, *, limit, before_ns=None, request_id=None, user_id=None,
                http_status=None, rag_status=None):
        rows = self._fetch(query=_query("event", request_id=request_id, user_id=user_id,
                                       http_status=http_status, rag_status=rag_status),
                           kind="event", start_ns=ns(window.start),
                           end_ns=before_ns if before_ns is not None else ns(window.end), limit=limit)
        result = []
        seen = set()
        for row in rows:
            try:
                event = RequestEvent.model_validate_json(row.line)
                if (event.http_request_id in seen
                        or (request_id is not None and event.http_request_id != request_id)
                        or (user_id is not None and event.user_id != user_id)
                        or (http_status is not None and event.http_status != http_status)
                        or (rag_status is not None and (event.rag is None or event.rag.status != rag_status))):
                    raise ValueError("Incorrect event")
                seen.add(event.http_request_id)
                result.append((row.timestamp_ns, event))
            except Exception:
                raise MonitoringUnavailable("Invalid monitoring event") from None
        return result

    def list_requests(self, window, *, limit=50, before_ns=None, user_id=None,
                      http_status=None, rag_status=None):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise InvalidWindow("Invalid limit")
        if before_ns is not None and not ns(window.start) < before_ns <= ns(window.end):
            raise InvalidWindow("Invalid cursor")
        rows = self._events(window, limit=limit + 1, before_ns=before_ns,
                            user_id=user_id, http_status=http_status, rag_status=rag_status)
        more = len(rows) > limit
        page = rows[:limit]
        cursor, blocked = None, False
        if more:
            edge = page[-1][0]
            if rows[limit][0] == edge:
                # Loki's end is exclusive; defer the whole split timestamp.
                page = [r for r in page if r[0] > edge]
                if page:
                    cursor = str(edge + 1)
                else:
                    blocked = True
            else:
                cursor = str(edge)
        return RequestPage(start=window.start, end=window.end, has_more=more,
                           next_before_ns=cursor, pagination_blocked=blocked,
                           items=[RequestSummary.from_event(event) for _, event in page])

    def get_request(self, window, request_id):
        rows = self._events(window, limit=2, request_id=request_id)
        if not rows:
            raise MonitoringNotFound("Event not found")
        if len(rows) != 1:
            raise MonitoringUnavailable("Ambiguous event")
        return rows[0][1]

    def get_payload(self, window, request_id):
        event = self.get_request(window, request_id)
        if event.http_status != 200 or event.rag is None or event.rag.status not in ("success", "abstained"):
            raise MonitoringNotFound("Payload not available")
        rows = self._fetch(query=_query("payload", request_id=request_id), kind="payload",
                           start_ns=ns(window.start), end_ns=ns(window.end), limit=2)
        if not rows:
            raise MonitoringNotFound("Payload not found")
        if len(rows) != 1:
            raise MonitoringUnavailable("Ambiguous payload")
        try:
            payload = RequestPayload.model_validate_json(rows[0].line)
            if payload.http_request_id != request_id or payload.rag_request_id != event.rag.rag_request_id:
                raise ValueError("Payload correlation mismatch")
        except Exception:
            raise MonitoringUnavailable("Invalid monitoring payload") from None
        return payload
