# Release acceptance and evaluation — planned, not yet verified

## Setup readiness gate (no product features)

- [x] Dedicated repository and development chat/workspace are actually created, with source-of-truth docs readable independently.
- [x] Initial planning-only change is present remotely and checked against local inventory; genuine actor and dated commit, no simulated history.
- [x] Repository read, write/branch/PR permissions and required review flow verified; public files contain no sensitive data.
- [x] Unattended executor can access the intended repository, read AGENTS.md, run necessary build/test commands, and report results. Test a read-only or explicitly setup-only action first; do not pretend a task definition proves execution.
- [x] Zero-cost provider/compute restrictions and fallback documented; no infrastructure is provisioned or paid service subscribed.
- [x] Explicit implementation authorization after readiness is verified.

Evidence: [setup verification](SETUP_STATUS.md). Owner authorization is conditional on the verified unlock PR merging. Release-critical tests below remain unchecked.

## Release-critical acceptance tests (target; all unchecked initially)

- [ ] Actual public URL works; open frontend/backend health route and exercise a bounded demo workflow in a fresh session. Report cold starts/limits honestly.
- [ ] Anonymous demo works with permission-cleared corpus, real retrieval, timestamps, version graph, and real comparison. Demo visitor recordings are isolated and temporary.
- [ ] Authenticated users create private workspace, upload/decode valid authorized recording, observe job outcome, and retrieve it.
- [ ] Invalid, excessive, or disallowed upload is rejected safely; duplicate and failed/retried jobs do not corrupt metadata.
- [ ] Text, recording/passage, and short humming/instrument queries return authorized real ranked results with timestamps and interpretable evidence; unrelated/uncertain match and unsupported input handled correctly. Free profile may have documented duration and feature limits.
- [ ] Branching version graph supports explicit and confirmed suggested relationships, non-destructive source handling, cycle prevention, and annotation revisions.
- [ ] Comparison aligns supported passages, records confidence, marks unmatched segments, and displays meaningful measured differences.
- [ ] Tenant isolation tests cover recording, storage URL, database/graph, vector search, cache, background job, assistant context, export; revoked grants denied; public links bounded and revoke. Permanent delete removes original, derived data, and links.
- [ ] No private audio or credentials in public repository, logs, exported examples or unauthorized models.
- [ ] Tests, reproducible setup, model/config manifest, genuine benchmarks, and real deployed URL documented.
- [ ] Public use within free provider/account quotas and $0 combined budget. No chargeable resource dependency for core functionality.

## Musical retrieval evaluation protocol

Create a provenance manifest: record ID, performer/group, idea label, audio authorization, allowed use (private analysis/evaluation/training/demo/sharing), date, transformation source, subset/split, distribution restrictions. Do not train with private recordings or use them in public examples without explicit permission. Use controlled retiming/transposition transformations of authorized materials; group source and derivatives in a common split. Hold out musical ideas/performers where feasible. Include unrelated, partial, poor-quality, and cross-performance queries. Validate manually annotated corresponding passages and record disagreement. Do not fetch protected music, generate missing recordings, or label model guesses as ground truth.

Measure and record actual dataset size, split strategy and model artifact/config:
- Recall@K, Precision@K, MRR, top-k latency with query/corpus size.
- Robustness by transposition, tempo alteration, instrument/timbre, and genuine alternate interpretation.
- Alignment error with manually annotated correspondences; confidence/abstention behavior and false positives.
- Cluster/graph coherence with manual review of suggested motifs and distractors; no claims of inferred creative influence.
- Processing latency, memory, model artifact size, cold start, device compatibility, throughput under bounded workloads.
- If optional assistant implemented: grounding and tool selection, references/timestamps, unsupported-claim rate, permission denial, no unauthorized edits.

Benchmark baseline handcrafted features, pretrained embeddings (only permitted models), hybrid retrieval, and optionally custom adaptation. Report raw results, failure cases and resource measurements, not predetermined improvement targets or imaginary scores. LLM unavailability must not break core. Any resume claims must refer to actually measured experiments and accurately attribute AI-assisted implementation.

## Test and evidence record

Use pytest, Vitest, Playwright, Testcontainers as supported, authorized fixtures, ML regression suite, performance measurements, and dependency/container checks (Trivy). For each completed release gate cite actual commands, exit status, date, and PR/commit or artifact; distinguish PASS / FAIL / NOT RUN / NOT APPLICABLE and why. Keep private data out of logs. Deployment and automation gates require real observed outcomes, not inferred readiness from documentation alone.
