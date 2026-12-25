"""Host-side live HTTP smoke test. No new accounts or documents."""
import argparse
import getpass
import json
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler
from uuid import UUID

BASE = "http://127.0.0.1:8001"
PREFIX = "/api/v1"
QUERY = "What precautions should a student take when logging into a social media account on a public computer and before leaving it?"
ADMIN_PATHS = (
    "/admin/sources?limit=1",
    "/admin/documents?limit=1",
    "/admin/ingestion/jobs/summary",
    "/admin/evaluation/jobs/summary",
    "/admin/monitoring/requests?limit=1",
    "/admin/monitoring/overview",
)

class CheckFailed(RuntimeError):
    pass

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def request(path, token=None, data=None):
    headers = {"Accept":"application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request(BASE+path, headers=headers, data=None if data is None else json.dumps(data).encode())
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        try:
            response = opener.open(req, timeout=150)
        except HTTPError as exc:
            response = exc
        with response:
            raw = response.read(8*1024*1024+1)
            if len(raw)>8*1024*1024:
                raise CheckFailed("Oversized response")
            try: body = json.loads(raw) if raw else None
            except (ValueError, UnicodeError): body = None
            return response.status, body, response.headers
    except (URLError, OSError, TimeoutError):
        raise CheckFailed("Local HTTP connection failed: "+path) from None

def expect(path, code, token=None, data=None):
    status, body, headers = request(path, token, data)
    if status != code:
        raise CheckFailed(f"{path}: expected HTTP {code}, received {status}")
    print("PASS:", path, "HTTP", status, flush=True)
    return body, headers

def require(condition, label):
    if not condition:
        raise CheckFailed(label)

def login(role):
    email = input(f"Existing {role} email: ").strip()
    password = getpass.getpass(f"Existing {role} password: ")
    body, _ = expect(PREFIX+"/auth/login", 200, data={"email":email,"password":password})
    token = body["access_token"]
    try:
        require(body["user"]["role"] == role, f"Expected {role} role")
        me, _ = expect(PREFIX+"/auth/me", 200, token)
        require(me["id"] == body["user"]["id"] and me["role"] == role, "Identity mismatch")
        return token
    except BaseException:
        logout(token)
        raise

def logout(token):
    try:
        status, _, _ = request(PREFIX+"/auth/logout", token, data={})
        print("Test session logout:", status, flush=True)
        return status == 204
    except CheckFailed:
        print("Test session logout failed; revoke only this session if necessary.")
        return False

def run(allow_model_calls):
    tokens = []
    completed = False
    try:
        live, _ = expect("/health/live", 200)
        require(live["status"]=="alive", "Unexpected liveness")
        ready, _ = expect("/health/ready", 200)
        require(ready["status"]=="ready", "Backend is degraded or not ready")
        expect(PREFIX+"/auth/me", 401)
        expect(PREFIX+"/rag/ask", 401, data={"query":QUERY})
        user = login("user")
        tokens.append(user)
        admin = login("admin")
        tokens.append(admin)
        expect(PREFIX+"/auth/admin-check",403,user)
        expect(PREFIX+"/auth/admin-check",200,admin)
        for path in ADMIN_PATHS:
            expect(PREFIX+path,403,user)
            body, headers = expect(PREFIX+path,200,admin)
            require(isinstance(body,dict), "Unexpected admin response: "+path)
        expect(PREFIX+"/rag/ask",422,user,data={"query":""})
        if allow_model_calls:
            started = time.monotonic()
            body, headers = expect(PREFIX+"/rag/ask",200,user,data={"query":QUERY})
            require(body["status"]=="success" and bool(body["sources"]), "Expected grounded answer")
            require(bool(body["answer"].strip()), "Empty answer")
            rid = str(UUID(headers["X-Request-ID"]))
            print("Grounded answer received:", len(body["sources"]), "citations;",
                  round((time.monotonic()-started)*1000), "ms; HTTP request ID:", rid, flush=True)
            # Poll only the matching event, never print payloads or log bodies.
            path = PREFIX+"/admin/monitoring/requests/"+rid
            deadline = time.monotonic()+60
            while True:
                code,event,_ = request(path,admin)
                if code==200:
                    require(event["http_request_id"]==rid and event["rag"]["status"]=="success",
                            "Log event does not match successful request")
                    print("Loki event correlation: PASS")
                    break
                if code!=404 or time.monotonic()>=deadline:
                    raise CheckFailed(f"Log event not verified: HTTP {code}")
                time.sleep(3)
        else:
            print("Live RAG call skipped (no provider calls requested).")
        completed = True
    finally:
        cleanup_ok = True
        for token in reversed(tokens):
            if not logout(token):
                cleanup_ok = False
        if completed and not cleanup_ok:
            raise CheckFailed("Test session logout failed")

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--allow-model-calls",action="store_true")
    args = p.parse_args()
    try:
        run(args.allow_model_calls)
    except (CheckFailed, KeyError, TypeError, ValueError, AttributeError) as exc:
        p.exit(1, "HTTP SMOKE FAILED: "+(str(exc) if isinstance(exc,CheckFailed) else "Unexpected response contract")+"\n")
    print("CONTAINER HTTP SMOKE PASSED")

if __name__=="__main__":
    main()
