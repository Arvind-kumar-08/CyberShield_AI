# Phase 41.5 — Paired changed-corpus regression diagnostic

The Phase 41.4 target-only run checks a newly indexed document in isolation. This
phase detects interference from adding it to the frozen benchmark corpus.
It runs identical questions in pairs (baseline first, candidate second).
Default selection: first two answerable and first unanswerable reviewed test items
by ID. Up to six questions, deterministic stratified ordering, subset is labeled
as a diagnostic, not the full held-out benchmark. No new labels are generated.
The exact previously observed frozen v2 SHA-256 is pinned. The existing snapshot
loader must have exactly the frozen source hash set. Candidate adds the requested
staged version, rejects duplicate logical documents or hashes; replacing a
logical document is deliberately not implemented here. Both scopes are checked
throughout and the target sample fingerprint is rechecked. In-place content
changes outside the sampled chunks are not independently attested.

Existing RAG service, retrieval scope verification, guardrails, rewrite validation,
GeminiJudge, MetricCalculator and page evidence computation are reused unchanged.
Caches are disabled and both arms share settings. Compared semantic metrics
require non-null paired scores and matching actual generation routes; retrieval
page-overlap metrics require both arms to report a measurement. Null means no
comparable observations; failures do not turn into zero. Status changes and
route changes are reported separately. Unanswerable questions receiving an answer
in either arm are flagged for answerability review; a new document may supply
previously absent evidence, so this is not automatically treated as hallucination.
Answerable labels still refer to the original evidence; a candidate answer using
other evidence needs interpretation. No automatic pass/fail quality threshold.
The comparison is an estimate subject to LLM nondeterminism, provider variation
and a small sample. Do not tune against this frozen test set.

The CLI keeps raw questions/answers/traces and judge output in memory; only
content-free pair metrics, configuration and digests are printed. No files or
DB rows are changed, no live scope mutation/publication, no migration or new
dependencies, no second evaluation framework. Model calls explicitly opted in.
Automatic execution, report persistence, reviewed label lifecycle and deletion
coordination are later phases. Use count 1 for smoke, count 3 for default paired
diagnostic, count 6 for complete test split if quotas permit. All scopes are
staged-ready only, as required by current retriever.
