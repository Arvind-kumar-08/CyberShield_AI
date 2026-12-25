"""Compare three completed, explicit-mode RAG experiments. No model calls."""
import argparse
import json
from pathlib import Path
from statistics import mean

from scripts.rewrite_benchmark_contract import file_sha, verify_manifest_trace, rewrite_summary, p95, MODES, page_evidence
from scripts.run_rag_benchmark import load_dataset, validate_trace

METRICS=("faithfulness","answer_relevance","answer_completeness","citation_correctness",
         "citation_coverage","context_relevance")


def read(p):
    return json.loads(p.read_text(encoding="utf-8"))


def load_run(run_dir, mode, judge_model, prompt_version):
    run_dir=run_dir.resolve()
    path=run_dir/"manifest.json"
    m=read(path)
    if m["status"] not in {"complete","complete_with_errors"}:
        raise ValueError("Benchmark not finished")
    cfg=m["configuration"]
    if cfg["query_rewriting"]["mode"]!=mode or any(cfg.get(k) is not False for k in
            ("cache_embeddings","cache_retrieval","cache_answers")):
        raise ValueError("Incorrect mode or caches not explicitly disabled")
    dataset, digest=load_dataset(Path(m["dataset_path"]).resolve())
    if digest!=m["dataset_sha256"] or dataset["dataset_version"]!=m["dataset_version"] or dataset["review_status"]!=m["dataset_review_status"]:
        raise ValueError("Dataset identity mismatch")
    if m["split"] not in {"dev","test"}:
        raise ValueError("Invalid split")
    selected={q["id"]:q for q in dataset["questions"] if q["split"]==m["split"]}
    if m["split"]=="test" and (dataset["review_status"]!="frozen" or m["draft_run"] is not False or any(q.get("reviewed") is not True for q in selected.values())):
        raise ValueError("Held-out dataset must be frozen and reviewed")
    rows=m["results"]
    if len(rows)!=len(selected) or m["planned_questions"]!=len(selected) or {r["question_id"] for r in rows}!=set(selected):
        raise ValueError("Comparison requires the full selected split without duplicates")
    if not m["corpus_scope"]:
        raise ValueError("No validated corpus scope")
    expected_hashes={s["sha256"] for s in dataset["sources"].values()}
    seen=set()
    evidence=[]
    for row in rows:
        q=selected[row["question_id"]]
        if row["question"]!=q["question"] or row["split"]!=m["split"]:
            raise ValueError("Question mismatch")
        if row["actual_status"]=="execution_error":
            continue
        trace=Path(row["trace_file"]).resolve()
        if not trace.is_relative_to(run_dir/"traces"):
            raise ValueError("Trace outside run")
        data=read(trace)
        validate_trace(data,q,expected_hashes,m["corpus_scope"],cfg["query_rewriting"])
        verify_manifest_trace(data,row,q["question"].strip(),cfg["query_rewriting"],trace)
        if data["response"]["request_id"]!=row["request_id"] or data["response"]["status"]!=row["actual_status"] or row["request_id"] in seen:
            raise ValueError("Trace response mismatch or duplicate request")
        seen.add(row["request_id"])
        pages=page_evidence(data,q,dataset["sources"])
        if row.get("retrieval_page_evidence")!=pages:
            raise ValueError("Retrieval evidence projection mismatch")
        if pages is not None:
            evidence.append(pages)
        if row["status_matches_expectation"]!=(row["actual_status"]==("success" if q["answerable"] else "abstained")):
            raise ValueError("Expected status mismatch")
    output=run_dir/"semantic_evaluation"/f"{judge_model}-{prompt_version}"
    report=read(output/"evaluation_report.json")
    conf=read(output/"configuration.json")
    if report["status"]!="complete" or report["configuration"]!=conf or report["benchmark_run_id"]!=m["run_id"] or report["pipeline_configuration"]!=cfg or conf["benchmark_manifest_sha256"]!=file_sha(path) or conf["dataset_sha256"]!=digest or conf["judge_model"]!=judge_model or conf["judge_prompt_version"]!=prompt_version:
        raise ValueError("Incomplete or incompatible semantic report")
    assessments={}
    for row in rows:
        qid=row["question_id"]
        a=read(output/"assessments"/f"{qid}.json")
        if a["question_id"]!=qid or a["question"]!=row["question"] or a["actual_status"]!=row["actual_status"] or a["expected_answerable"]!=selected[qid]["answerable"]:
            raise ValueError("Assessment mismatch")
        if row["actual_status"] in {"success","abstained"} and a["trace_sha256"]!=row["trace_sha256"]:
            raise ValueError("Assessment trace digest mismatch")
        expected="evaluated" if row["actual_status"]=="success" else "not_applicable"
        if a["evaluation_status"]!=expected:
            raise ValueError("Assessment not finished")
        if expected=="evaluated":
            assessments[qid]=a["metrics"]
    returned=[r for r in rows if r["actual_status"] in {"success","abstained"}]
    lat=[r["total_latency_ms"] for r in returned]
    rewrite=rewrite_summary(rows)
    operational=dict(question_count=len(rows),successes=sum(r["actual_status"]=="success" for r in rows),
                     abstentions=sum(r["actual_status"]=="abstained" for r in rows),
                     failed=sum(r["actual_status"]=="failed" for r in rows),
                     execution_errors=sum(r["actual_status"]=="execution_error" for r in rows),
                     status_match_rate=sum(r["status_matches_expectation"] for r in rows)/len(rows),
                     mean_pipeline_ms=round(mean(lat),3) if lat else None,p95_pipeline_ms=p95(lat),
                     rewrite=rewrite,
                     retrieval_page_evidence={"evaluated_questions":len(evidence),
                         "answerable_questions":sum(q["answerable"] for q in selected.values()),
                         "hit_rate":mean(r["hit"] for r in evidence) if evidence else None,
                         "mean_page_recall":mean(r["page_recall"] for r in evidence) if evidence else None,
                         "mean_reciprocal_rank":mean(r["reciprocal_rank"] for r in evidence) if evidence else None},
                     known_generation_input_tokens=sum(r.get("known_generation_input_tokens",0) or 0 for r in rows),
                     known_generation_output_tokens=sum(r.get("known_generation_output_tokens",0) or 0 for r in rows),
                     generation_attempts_with_unknown_usage=sum(r.get("generation_attempts_with_unknown_usage",0) or 0 for r in rows),
                     reported_reranker_input_tokens=sum(r.get("reranker_input_tokens",0) or 0 for r in rows),
                     reported_reranker_output_tokens=sum(r.get("reranker_output_tokens",0) or 0 for r in rows),
                     actual_generator_models=sorted({r["model"] for r in returned if r.get("model")}))
    comparable={k:v for k,v in cfg.items() if k!="query_rewriting"}
    comparable["query_rewriting"]={k:v for k,v in cfg["query_rewriting"].items() if k!="mode"}
    fingerprint=dict(dataset_sha256=digest,split=m["split"],corpus_scope=m["corpus_scope"],
                     pipeline_config=comparable,judge_config={k:v for k,v in conf.items() if k!="benchmark_manifest_sha256"})
    return fingerprint,operational,assessments,report["summary"]


def compare(dirs, judge_model, prompt_version):
    results={mode:load_run(dirs[mode],mode,judge_model,prompt_version) for mode in MODES}
    identity=results["off"][0]
    if any(r[0]!=identity for r in results.values()):
        raise ValueError("Dataset, corpus, settings or judge differ across runs")
    common=set.intersection(*(set(r[2]) for r in results.values()))
    paired={}
    for name in METRICS:
        ids=sorted(q for q in common if all(results[m][2][q].get(name) is not None for m in MODES))
        means={m:round(mean(results[m][2][q][name] for q in ids),4) if ids else None for m in MODES}
        paired[name]={"n":len(ids),"means":means,
                      "delta_vs_off":{m:round(means[m]-means["off"],4) if ids else None for m in MODES[1:]}}
    return {"identity":identity,"modes":{m:{"operational":r[1],"semantic_summary":r[3]} for m,r in results.items()},
            "paired_successful_answers":paired,
            "limitations":["Paired semantic metrics use only questions scored in all three modes; inspect failures and abstentions separately.",
                           "Generator/provider settings not fully fingerprinted by legacy trace; keep .env and code unchanged across runs.",
                           "Reported reranker zeros may conceal missing usage. No fabricated full billing totals; embedding usage unavailable.",
                           "Same questions and settings do not eliminate provider stochasticity or time-of-run effects."]}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for mode in MODES:
        p.add_argument("--"+mode,type=Path,required=True)
    p.add_argument("--judge-model",default="gemini-3.5-flash-lite")
    p.add_argument("--judge-prompt-version",default="rag-judge-v1")
    p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    result=compare({m:getattr(a,m) for m in MODES},a.judge_model,a.judge_prompt_version)
    a.output.parent.mkdir(parents=True,exist_ok=True)
    # Never overwrite a saved comparison accidentally.
    with a.output.open("x",encoding="utf-8") as f:
        json.dump(result,f,indent=2,ensure_ascii=False,allow_nan=False)
    print(json.dumps(result,indent=2,ensure_ascii=False,allow_nan=False))


if __name__=="__main__":
    main()
