"""Find an actual RAG request in local Loki without printing payload text."""
import argparse
import json
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener
from uuid import UUID

OPENER = build_opener(ProxyHandler({}))
LOKI = "http://127.0.0.1:3100"


def records(request_id, log_type, start):
    query = '{service="cybershield-api",log_type="' + log_type + '"} |= "' + str(request_id) + '"'
    params = urlencode({"query": query, "start": start, "end": time.time_ns(),
                        "limit": 100, "direction": "backward"})
    with OPENER.open(f"{LOKI}/loki/api/v1/query_range?{params}", timeout=5) as response:
        data = json.load(response)
    if data.get("status") != "success":
        raise ValueError("Loki query unsuccessful")
    matches = []
    for stream in data["data"]["result"]:
        for _, line in stream["values"]:
            record = json.loads(line)
            if record.get("http_request_id") == str(request_id):
                matches.append(record)
    return matches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request-id", type=UUID, required=True)
    parser.add_argument("--expect-payload", action="store_true")
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()
    if not 5 <= args.timeout <= 300:
        parser.error("--timeout must be 5-300 seconds")
    start = time.time_ns() - 30 * 60 * 1_000_000_000
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        try:
            events = [r for r in records(args.request_id, "event", start)
                      if r.get("event") == "rag_http_completed"]
            if len(events) > 1:
                parser.exit(1, "Multiple matching events; inspect ingestion for duplicates.\n")
            if events:
                event = events[0]
                rag = event.get("rag") or {}
                payload_count = None
                if args.expect_payload:
                    payload_count = sum(
                        p.get("event") == "rag_payload" and
                        p.get("rag_request_id") == rag.get("rag_request_id")
                        and bool(rag.get("rag_request_id"))
                        for p in records(args.request_id, "payload", start)
                    )
                    if payload_count != 1:
                        time.sleep(2)
                        continue
                print(json.dumps({
                    "event_found": True,
                    "http_request_id": str(args.request_id),
                    "http_status": event.get("http_status"),
                    "pipeline_state": event.get("pipeline_state"),
                    "duration_ms": event.get("duration_ms"),
                    "rag_request_id": rag.get("rag_request_id"),
                    "rag_status": rag.get("status"),
                    "pipeline_ms": rag.get("pipeline_ms"),
                    "generation_usage": event.get("generation_usage"),
                    "cache_states": {key: (rag.get(key) or {}).get("state")
                                     for key in ("embedding_cache", "retrieval_cache", "answer_cache")},
                    "matching_payloads": payload_count,
                }, indent=2))
                print("LOKI DELIVERY VERIFIED")
                return
        except (URLError, OSError, TimeoutError, ValueError, KeyError, TypeError):
            pass
        time.sleep(2)
    parser.exit(1, "Matching observation not found in Loki. Check flags, local logs and Alloy.\n")


if __name__ == "__main__":
    main()
