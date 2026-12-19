"""Controlled sequential benchmark of CyberShield's local RAG caches.

Run from the project root with the same virtual environment as run_rag:
    python -m scripts.benchmark_rag_cache --limit 2 --delay 45

No Redis keys are deleted. A fresh epoch isolates retrieval and answer
entries; the embedding cache is shared and may already contain a vector.
The prime run is excluded from baseline-vs-warm comparisons.
"""

import argparse
import csv
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


QUESTIONS = [
    ("privacy", "How can students protect their privacy on social media?"),
    ("bullying", "What should a student do if someone repeatedly sends bullying messages online?"),
]

# Mode flags: embedding, retrieval, answer. Run the fully warm request
# immediately after priming so it is less likely to outlive the answer TTL.
MODES = [
    ("baseline", (False, False, False)),
    ("prime", (True, True, True)),
    ("warm_all", (True, True, True)),
    ("warm_retrieval", (True, True, False)),
    ("warm_embedding", (True, False, False)),
]
LAYERS = ("embedding", "retrieval", "answer")
STAT_FIELDS = ("hits", "misses", "read_errors", "write_errors",
               "invalid_entries", "writes", "skipped_writes")


def fingerprint(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def read_cache_stats(stdout, layer, enabled):
    if not enabled:
        return {field: None for field in STAT_FIELDS}
    # The CLI emits counters in a dedicated section. Use the JSON trace
    # for everything else; embedding cache counters are not in that trace.
    pattern = rf"(?m)^{layer.upper()} CACHE\s*\n((?:[^\n]+\n?)+)"
    matches = re.findall(pattern, stdout)
    if not matches:
        raise ValueError(f"Missing {layer} cache section")
    block = matches[-1]
    result = {}
    for field in STAT_FIELDS:
        label = field.replace("_", " ").capitalize()
        match = re.search(rf"(?m)^{re.escape(label)}: (\d+)\s*$", block)
        result[field] = int(match.group(1)) if match else None
    required = STAT_FIELDS[:5] if layer == "embedding" else STAT_FIELDS
    if any(result[field] is None for field in required):
        raise ValueError(f"Missing {layer} cache counters")
    return result


def parse_trace(trace, question):
    if trace["schema_version"] != "rag-trace-v1":
        raise ValueError("Unsupported evaluation trace")
    retrieval = trace["retrieval"]
    context = trace["context"]
    response = trace["response"]
    generation = response["generation"]
    if any(part["query"] != question for part in
           (trace["request"], retrieval, context, response)):
        raise ValueError("Query mismatch")
    ids = [part["request_id"] for part in
           (retrieval, context, response, generation)]
    if len(set(ids)) != 1:
        raise ValueError("Request ID mismatch")
    if not trace["corpus_scope"]:
        raise ValueError("Missing corpus scope")
    rd = retrieval["diagnostics"]
    gd = generation["diagnostics"]
    diag = response["diagnostics"]
    attempts = [a for a in gd["attempts"] if a["status"] != "skipped"]
    usages = [a.get("usage") or {} for a in attempts]
    # Do not treat unknown provider usage as zero.
    def tokens(field):
        values = [u.get(field) for u in usages]
        return sum(values) if all(v is not None for v in values) else None
    gen_input = tokens("input_tokens")
    gen_output = tokens("output_tokens")
    rerank_input = rd.get("input_tokens")
    rerank_output = rd.get("output_tokens")
    parts = [gen_input, gen_output, rerank_input, rerank_output]
    return {
        "request_id": response["request_id"],
        "answer_status": response["status"],
        "provider": generation.get("provider"),
        "model": generation.get("model"),
        "retrieval_strategy": retrieval["strategy"],
        "generation_fallback": gd["fallback_used"],
        "retrieval_fallback": rd.get("fallback_reason"),
        "pipeline_ms": diag["total_latency_ms"],
        "retrieval_ms": diag["retrieval_latency_ms"],
        "context_ms": diag["context_latency_ms"],
        "generation_ms": diag["generation_latency_ms"],
        "retrieval_cache_hit": rd.get("cache_hit", False),
        "answer_cache_hit": gd.get("cache_hit", False),
        "dense_search_steps": int(not rd.get("cache_hit", False)),
        "reranker_attempts": int(rd["reranking_attempted"]),
        "generation_attempts": len(attempts),
        "reranker_input_tokens": rerank_input,
        "reranker_output_tokens": rerank_output,
        "generation_input_tokens": gen_input,
        "generation_output_tokens": gen_output,
        "reported_text_tokens": (
            sum(parts) if all(v is not None for v in parts) else None
        ),
        "cited_source_count": len(response["sources"]),
        "answer_sha256": fingerprint(response["answer"]),
        "citations_sha256": fingerprint(response["sources"]),
        "context_sha256": fingerprint({
            "passages": context["passages"],
            "sources": context["sources"],
            "context_json": context["context_json"],
        }),
        "corpus_sha256": fingerprint(trace["corpus_scope"]),
    }


def run_mode(root, run_dir, question_id, question, mode, flags, epoch,
             timeout, retrieval_timeout):
    stem = f"{question_id}_{mode}"
    trace_path = run_dir / "traces" / f"{stem}.json"
    log_path = run_dir / "logs" / f"{stem}.log"
    cmd = [sys.executable, "-m", "scripts.run_rag", "--query", question,
           "--trace-output", str(trace_path), "--cache-epoch", epoch,
           "--retrieval-timeout", str(retrieval_timeout)]
    for enabled, flag in zip(flags,
        ("--cache-embeddings", "--cache-retrieval", "--cache-answers")):
        if enabled:
            cmd.append(flag)
    row = {"question_id": question_id, "question": question, "mode": mode,
           "valid": False, "error": None, "trace_file": str(trace_path),
           "log_file": str(log_path)}
    start = time.perf_counter()
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        result = subprocess.run(cmd, cwd=root, env=env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace",
                                timeout=timeout, check=False)
        row["wall_ms"] = round((time.perf_counter() - start) * 1000, 3)
        row["exit_code"] = result.returncode
        log_path.write_text("STDOUT:\n" + result.stdout +
                            "\nSTDERR:\n" + result.stderr, encoding="utf-8")
        if result.returncode != 0:
            raise RuntimeError(f"Pipeline exit code {result.returncode}")
        trace = json.loads(trace_path.read_text(encoding="utf-8"))
        row.update(parse_trace(trace, question))
        for layer, enabled in zip(LAYERS, flags):
            stats = read_cache_stats(result.stdout, layer, enabled)
            for field, value in stats.items():
                row[f"{layer}_{field}"] = value
            if enabled and any(stats[f] for f in
                               ("read_errors", "write_errors", "invalid_entries")):
                raise ValueError(f"{layer} cache reported an error")
        row["embedding_provider_steps"] = (
            int(row["embedding_misses"] > 0) if flags[0]
            else int(not row["retrieval_cache_hit"])
        )
        if row["answer_status"] != "success" or not row["cited_source_count"]:
            raise ValueError("Expected a successful cited answer")
        if (row["generation_fallback"] or row["retrieval_fallback"]
                or row["retrieval_strategy"] != "dense_reranked"):
            raise ValueError("Degraded strategy or fallback; not comparable")
        # Verify that the requested warm path actually occurred.
        expected_retrieval = mode in ("warm_retrieval", "warm_all")
        expected_answer = mode == "warm_all"
        if row["retrieval_cache_hit"] != expected_retrieval:
            raise ValueError("Unexpected retrieval cache state")
        if row["answer_cache_hit"] != expected_answer:
            raise ValueError("Unexpected answer cache state")
        if flags[0]:
            expected = (0, 0) if expected_retrieval else (1, 0)
            observed = (row["embedding_hits"], row["embedding_misses"])
            # A unique epoch does not isolate the embedding cache.
            if mode == "prime":
                if observed not in ((0, 1), (1, 0)):
                    raise ValueError("Unexpected embedding prime state")
            elif observed != expected:
                raise ValueError("Unexpected embedding cache state")
        for layer, expect_hit in (("retrieval", expected_retrieval),
                                  ("answer", expected_answer)):
            if flags[LAYERS.index(layer)]:
                if row[f"{layer}_hits"] != int(expect_hit) or (
                    row[f"{layer}_misses"] != int(not expect_hit)
                ):
                    raise ValueError(f"Unexpected {layer} counters")
                if row[f"{layer}_writes"] != int(not expect_hit):
                    raise ValueError(f"Unexpected {layer} write count")
        if expected_answer and (row["generation_attempts"] != 0 or
                                row["reported_text_tokens"] != 0):
            raise ValueError("Cached answer must have zero model attempts/tokens")
        if expected_retrieval and (row["reranker_attempts"] != 0 or
                                   row["embedding_provider_steps"] != 0):
            raise ValueError("Cached retrieval must bypass reranking/embedding")
        row["valid"] = True
    except (OSError, ValueError, KeyError, TypeError, RuntimeError,
            subprocess.TimeoutExpired) as exc:
        row["wall_ms"] = round((time.perf_counter() - start) * 1000, 3)
        row["error"] = f"{type(exc).__name__}: {exc}"
        if not log_path.exists():
            log_path.write_text(row["error"], encoding="utf-8")
    return row


def build_summary(rows):
    groups = {}
    for mode, _ in MODES:
        group = [r for r in rows if r["mode"] == mode]
        valid = [r for r in group if r["valid"]]
        latencies = [r["pipeline_ms"] for r in valid]
        stats = {
            "attempted": len(group), "valid": len(valid),
            "mean_pipeline_ms": round(statistics.mean(latencies), 3)
                if latencies else None,
            "median_pipeline_ms": round(statistics.median(latencies), 3)
                if latencies else None,
            "mean_wall_ms": round(statistics.mean(r["wall_ms"] for r in valid), 3)
                if valid else None,
        }
        for layer in LAYERS:
            hits = sum(r.get(f"{layer}_hits") or 0 for r in valid)
            misses = sum(r.get(f"{layer}_misses") or 0 for r in valid)
            stats[f"{layer}_hits"] = hits
            stats[f"{layer}_misses"] = misses
            stats[f"{layer}_hit_ratio"] = (
                round(hits / (hits + misses), 4) if hits + misses else None
            )
        for field in ("embedding_provider_steps", "dense_search_steps",
                      "reranker_attempts", "generation_attempts",
                      "reported_text_tokens"):
            values = [r.get(field) for r in valid]
            stats[field] = sum(values) if values and all(
                v is not None for v in values) else None
        groups[mode] = stats

    # Compare matched questions only; never average unrelated samples.
    baselines = {r["question_id"]: r for r in rows
                 if r["mode"] == "baseline" and r["valid"]}
    pairs = []
    for r in rows:
        base = baselines.get(r["question_id"])
        if not base or not r["valid"] or r["mode"] in ("baseline", "prime"):
            continue
        if r["pipeline_ms"] <= 0 or base["pipeline_ms"] <= 0:
            continue
        pairs.append({
            "question_id": r["question_id"], "mode": r["mode"],
            "baseline_ms": base["pipeline_ms"], "warm_ms": r["pipeline_ms"],
            "speedup": round(base["pipeline_ms"] / r["pipeline_ms"], 4),
            "latency_reduction_pct": round(
                100 * (1 - r["pipeline_ms"] / base["pipeline_ms"]), 4),
            "reported_text_tokens_saved": (
                base["reported_text_tokens"] - r["reported_text_tokens"]
                if base["reported_text_tokens"] is not None and
                   r["reported_text_tokens"] is not None else None
            ),
        })
    return {"by_mode": groups, "paired_comparisons": pairs}


def save_results(run_dir, rows, config):
    fields = list(dict.fromkeys(k for row in rows for k in row))
    if fields:
        with (run_dir / "results.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    report = {"configuration": config, "summary": build_summary(rows),
              "results": rows}
    (run_dir / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=len(QUESTIONS),
                        choices=range(1, len(QUESTIONS) + 1))
    parser.add_argument("--delay", type=float, default=45,
                        help="Seconds between runs, except prime to warm-all")
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--retrieval-timeout", type=float, default=20,
                        help="Dense retrieval deadline in seconds for every mode")
    args = parser.parse_args()
    if not 0 <= args.delay < 240 or args.timeout <= 0:
        parser.error("Require 0 <= delay < 240 and timeout > 0")
    if not 0 < args.retrieval_timeout <= 120:
        parser.error("Require 0 < retrieval-timeout <= 120")
    root = Path(__file__).resolve().parent.parent
    if not (root / "scripts" / "run_rag.py").is_file():
        parser.error("Install this file inside the project's scripts folder")
    epoch = "bench-" + uuid4().hex
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S") + "-" + epoch[-8:]
    run_dir = root / "data" / "evaluation" / "cache" / "benchmark_runs" / run_id
    for folder in ("logs", "traces"):
        (run_dir / folder).mkdir(parents=True, exist_ok=False)
    config = {"run_id": run_id, "epoch": epoch, "delay_seconds": args.delay,
              "questions": args.limit,
              "retrieval_timeout_seconds": args.retrieval_timeout,
              "subprocess_timeout_seconds": args.timeout,
              "notes": [
                  "Sequential requests against the same snapshot; not a load test.",
                  "Prime is excluded from paired comparisons; embedding may already be cached.",
                  "Logical provider steps/attempts exclude SDK retries; text tokens are only reported reranker/generator usage.",
                  "Pipeline latency excludes interpreter startup; wall time includes it.",
                  "Cache hits are not an independent answer-quality evaluation.",
              ]}
    rows = []
    corpus_hash = None
    seen_ids = set()
    previous_mode = None
    for qid, question in QUESTIONS[:args.limit]:
        prime = None
        baseline = None
        for mode, flags in MODES:
            # Avoid a gratuitous delay on the fully warm request.
            if rows and not (previous_mode == "prime" and mode == "warm_all"):
                time.sleep(args.delay)
            print(f"\n[{qid}] {mode} ...", flush=True)
            row = run_mode(root, run_dir, qid, question, mode, flags, epoch,
                           args.timeout, args.retrieval_timeout)
            if row["valid"]:
                if corpus_hash is None:
                    corpus_hash = row["corpus_sha256"]
                if row["corpus_sha256"] != corpus_hash:
                    row.update(valid=False, error="Corpus changed during benchmark")
                if row["request_id"] in seen_ids:
                    row.update(valid=False, error="Reused request ID")
                seen_ids.add(row["request_id"])
                if baseline and (row["provider"], row["model"]) != (
                    baseline["provider"], baseline["model"]
                ):
                    row.update(valid=False, error="Generation model changed")
                if prime and mode in ("warm_all", "warm_retrieval"):
                    if row["context_sha256"] != prime["context_sha256"]:
                        row.update(valid=False, error="Cached retrieval context changed")
                if prime and mode == "warm_all":
                    if (row["answer_sha256"] != prime["answer_sha256"] or
                        row["citations_sha256"] != prime["citations_sha256"]):
                        row.update(valid=False, error="Cached answer/citations changed")
            rows.append(row)
            previous_mode = mode
            save_results(run_dir, rows, config)
            if row["valid"]:
                print(f"PASS | {row['pipeline_ms']:.2f} ms | "
                      f"reported tokens: {row['reported_text_tokens']}", flush=True)
            else:
                print(f"INVALID | {row['error']}", flush=True)
            if mode == "baseline":
                baseline = row
            if mode == "prime":
                prime = row
            if not row["valid"] and mode in ("baseline", "prime"):
                print("Skipping remaining modes for this question.", flush=True)
                break
    print("\nResults saved:", run_dir)
    print(json.dumps(build_summary(rows), indent=2))
    return 0 if len(rows) == args.limit * len(MODES) and all(
        r["valid"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
