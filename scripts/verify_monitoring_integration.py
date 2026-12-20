"""Read-only live Phase 36 monitoring smoke test. Paste tokens at hidden prompts."""
import argparse
from datetime import datetime, timezone, timedelta
import getpass
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, HTTPRedirectHandler, build_opener, Request
from uuid import UUID

BASE="http://127.0.0.1:8000/api/v1/admin/monitoring"
ANALYTICS=("overview","latency","token-usage","cache","errors")
MAX_BYTES=8*1024*1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def read(path,params,token=None):
    headers={"Accept":"application/json"}
    if token:
        headers["Authorization"]="Bearer "+token
    req=Request(BASE+"/"+path+"?"+urlencode(params),headers=headers)
    opener=build_opener(ProxyHandler({}),NoRedirect())
    try:
        with opener.open(req,timeout=60) as r:
            data=r.read(MAX_BYTES+1)
            if len(data)>MAX_BYTES: raise ValueError("Response too large")
            return r.status,json.loads(data),r.headers.get("Cache-Control","")
    except HTTPError as exc:
        with exc:
            return exc.code,None,""
    except (URLError,OSError,TimeoutError,ValueError):
        raise RuntimeError("Local monitoring request failed") from None


def check(condition,label):
    if not condition:
        raise RuntimeError(label)
    print("PASS:",label)


def verify(admin,user,request_id,minutes,expect_payload):
    end=datetime.now(timezone.utc)
    params={"start":(end-timedelta(minutes=minutes)).isoformat(),"end":end.isoformat()}
    detail="requests/"+str(request_id)
    payload=detail+"/payload"
    paths=("requests",*ANALYTICS,detail,payload)
    for path in paths:
        check(read(path,params)[0]==401,"No token rejected: "+path)
        check(read(path,params,user)[0]==403,"Normal user rejected: "+path)
    outputs={}
    for path in ("requests",*ANALYTICS,detail):
        status,data,cache=read(path,params,admin)
        check(status==200,"Admin HTTP 200: "+path)
        check("no-store" in cache.lower(),"No-store: "+path)
        outputs[path]=data
    event=outputs[detail]
    check(event["http_request_id"]==str(request_id),"HTTP request ID matches")
    check(event["http_status"]==200 and event["rag"] is not None
          and event["rag"]["status"]=="success","Synthetic successful RAG event found")
    counts=[outputs[s]["coverage"]["observed_request_count"] for s in ANALYTICS]
    check(len(set(counts))==1 and counts[0]>0,"Analytics observed counts agree (fixed window)")
    overview=outputs["overview"]
    check(overview["http"]["total"]==counts[0],"Overview totals match coverage")
    check(outputs["cache"]["returned_requests"]==overview["rag"]["returned"]==
          outputs["token-usage"]["returned_requests"],"Returned pipeline totals agree")
    check(outputs["errors"]["counts"]["observed_requests"]==counts[0],"Error coverage agrees")
    code,data,cache=read(payload,params,admin)
    if expect_payload:
        check(code==200,"Opt-in payload available")
        check("no-store" in cache.lower(),"Payload no-store")
        check(data["http_request_id"]==str(request_id) and
              data["rag_request_id"]==event["rag"]["rag_request_id"],"Payload IDs correlate")
    else:
        check(code==403,"Payload inspection disabled")
    print("LIVE MONITORING CHECK PASSED. No token or payload text printed.")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--request-id",type=UUID,required=True,help="Recent successful synthetic HTTP X-Request-ID")
    p.add_argument("--minutes",type=int,default=60)
    p.add_argument("--expect-payload",action="store_true",help="Only if both local payload flags were explicitly enabled")
    args=p.parse_args()
    if not 1<=args.minutes<=1440: p.error("--minutes must be 1–1440")
    admin=getpass.getpass("Existing admin access token (without Bearer): ").strip()
    user=getpass.getpass("Existing ordinary user access token (without Bearer): ").strip()
    if not admin or not user or admin==user: p.error("Two distinct access tokens required")
    try:
        verify(admin,user,args.request_id,args.minutes,args.expect_payload)
    except (RuntimeError,KeyError,TypeError,ValueError) as exc:
        p.exit(1,"Live check failed. Check server/roles/token expiry, selected window and completed log ingestion. "
               + (str(exc) if isinstance(exc,RuntimeError) else "Unexpected response schema.")+"\n")


if __name__=="__main__":
    main()
