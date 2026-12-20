"""Local smoke test: file -> Alloy -> Loki -> query. No real user data."""
import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "infrastructure" / "observability" / "runtime" / "logs" / "smoke.jsonl"
LOKI = "http://127.0.0.1:3100"
ALLOY = "http://127.0.0.1:12345"
OPENER = build_opener(ProxyHandler({}))

def get(url):
    with OPENER.open(url, timeout=5) as response:
        return response.read()

def wait_ready(url, deadline):
    while time.monotonic() < deadline:
        try:
            get(url)
            return
        except (URLError, TimeoutError, OSError):
            time.sleep(2)
    raise RuntimeError(f"Not ready: {url}")

def run(timeout):
    deadline = time.monotonic() + timeout
    wait_ready(f"{LOKI}/ready", deadline)
    print("Loki: ready", flush=True)
    wait_ready(f"{ALLOY}/-/ready", deadline)
    print("Alloy: ready", flush=True)
    marker = str(uuid4())
    start = time.time_ns() - 5_000_000_000
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": "observability_smoke_test",
        "level": "INFO",
        "request_id": marker,
        "synthetic": True,
    }
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(record, separators=(",", ":")) + "\n")
    print(f"Synthetic request ID: {marker}", flush=True)
    query = '{service="cybershield-api",log_type="smoke"} |= "' + marker + '"'
    while time.monotonic() < deadline:
        params = urlencode({"query": query, "start": start, "end": time.time_ns(),
                            "limit": 20, "direction": "backward"})
        try:
            data = json.loads(get(f"{LOKI}/loki/api/v1/query_range?{params}"))
            if data.get("status") == "success":
                for stream in data["data"]["result"]:
                    for _, line in stream["values"]:
                        if json.loads(line) == record:
                            print("File -> Alloy -> Loki -> query: PASS")
                            print("TEST PASSED")
                            return
        except (URLError, TimeoutError, OSError, ValueError, KeyError):
            pass
        time.sleep(2)
    raise RuntimeError("Synthetic event not found before timeout. Inspect both container logs.")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=90)
    args = parser.parse_args()
    if not 15 <= args.timeout <= 300:
        parser.error("--timeout must be 15-300 seconds")
    try:
        run(args.timeout)
    except RuntimeError as exc:
        parser.exit(1, f"TEST FAILED: {exc}\n")

if __name__ == "__main__":
    main()
