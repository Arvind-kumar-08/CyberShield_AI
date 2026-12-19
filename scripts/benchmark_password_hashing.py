"""Local sequential microbenchmark, using synthetic input only."""
import argparse
import json
import secrets
import statistics
import time

from app.core.passwords import (
    ARGON2_MEMORY_COST, ARGON2_PARALLELISM, ARGON2_TIME_COST,
    hash_password, verify_password,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--iterations", type=int, default=5, choices=range(1, 31),
                        metavar="1..30")
    args = parser.parse_args()
    password = secrets.token_urlsafe(32)
    digest = hash_password(password)
    assert verify_password(password, digest)

    hashes, verifies = [], []
    for _ in range(args.iterations):
        start = time.perf_counter()
        digest = hash_password(password)
        hashes.append((time.perf_counter() - start) * 1000)
        start = time.perf_counter()
        if not verify_password(password, digest):
            raise RuntimeError("Unexpected verification failure")
        verifies.append((time.perf_counter() - start) * 1000)

    def summarize(values):
        return {"mean_ms": round(statistics.mean(values), 2),
                "median_ms": round(statistics.median(values), 2),
                "max_ms": round(max(values), 2)}

    print(json.dumps({
        "iterations": args.iterations,
        "memory_cost_kib": ARGON2_MEMORY_COST,
        "time_cost": ARGON2_TIME_COST,
        "parallelism": ARGON2_PARALLELISM,
        "hash": summarize(hashes),
        "verify": summarize(verifies),
        "note": "Sequential local benchmark; not a concurrent load test.",
    }, indent=2))


if __name__ == "__main__":
    main()
