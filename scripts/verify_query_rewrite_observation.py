"""Read a recent current-request rewrite metric from local Loki, not payloads."""
import argparse
import json
import time
from urllib.error import URLError
from uuid import UUID

from app.schemas.monitoring import RequestEvent
from scripts.verify_rag_observation import records

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--request-id",type=UUID,required=True,help="HTTP X-Request-ID, not RAG ID")
    p.add_argument("--expect-status",choices=("disabled","skipped","kept","rewritten","fallback"))
    p.add_argument("--timeout",type=int,default=60)
    a=p.parse_args()
    if not 5<=a.timeout<=300:
        p.error("--timeout must be between 5 and 300 seconds")
    start=time.time_ns()-30*60*1_000_000_000
    deadline=time.monotonic()+a.timeout
    while time.monotonic()<deadline:
        try:
            matches=[e for e in records(a.request_id,"event",start)
                     if e.get("event")=="rag_http_completed"]
        except (URLError,OSError,ValueError,KeyError,TypeError):
            time.sleep(2)
            continue
        if len(matches)>1:
            p.exit(1,"Duplicate HTTP events found. Inspect Alloy ingestion.\n")
        if matches:
            try:
                event=RequestEvent.model_validate(matches[0])
            except ValueError:
                p.exit(1,"Invalid stored event.\n")
            metric=event.rag.query_rewriting if event.rag else None
            if metric is None:
                p.exit(1,"Event exists but has no rewrite metric. Check API version and whether the pipeline returned.\n")
            print(json.dumps({"http_request_id":str(event.http_request_id),
                "rag_request_id":str(event.rag.rag_request_id),
                "rag_status":event.rag.status,
                "query_rewriting":metric.model_dump(mode="json")},indent=2))
            if a.expect_status and metric.status!=a.expect_status:
                p.exit(1,"Rewrite status differs from expected.\n")
            print("QUERY REWRITE LOKI DELIVERY VERIFIED")
            return
        time.sleep(2)
    p.exit(1,"Observation not found. Check HTTP request ID, flags and Alloy.\n")

if __name__=="__main__":
    main()
