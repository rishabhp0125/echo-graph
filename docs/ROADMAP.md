# 15-day release roadmap and task backlog — EchoGraph (December 24–January 7)

**Setup gate:** both scheduled preflights passed; development may start only after the verified unlock PR merges and evidence remains valid. See [setup verification](SETUP_STATUS.md). This accelerated 15-day outline is planned, not a claim of completion. Prioritized core release precedes advanced extensions. Issue IDs are stable planning labels, not claims of created GitHub issues.

| ID | Milestone/task | Scope owner | Dependencies and proof |
|---|---|---|---|
| EG-01 | Repository / auth and workspace foundation | Backend / QA | After setup unlock; migration and isolation tests |
| EG-02 | Uploads, private storage, retention, metadata | Backend | EG-01; bounded file validation and deletion tests |
| EG-03 | Audio pipeline baseline, segmentation, pitch/tonic | Audio ML | EG-02; permission-cleared fixture, reproducible analysis |
| EG-04 | Library and recording UI | Frontend | EG-01/02 contracts; private read/write e2e |
| EG-05 | Evaluation manifest and split | Audio ML / QA | Rights documented; held-out idea/performer groups |
| EG-06 | Embeddings, index and vector retrieval | Audio ML / Backend | EG-03/05; scoped index tests, baseline retrieval |
| EG-07 | Humming/instrument/audio partial queries and re-ranking | Audio ML | EG-06; measurable Recall@K, MRR and robustness |
| EG-08 | Text and metadata search, configurable weights | Backend / Frontend | EG-06/07; filters and fallback for missing features |
| EG-09 | Project, idea, version DAG, milestones and annotations | Backend | EG-01/02; cycle prevention, no original overwrite |
| EG-10 | Version graph UI and suggested relationships | Frontend / ML | EG-06/09; confirm/reject and audit attribution |
| EG-11 | Temporal alignment, section diff, confidence | Audio ML | EG-03/05/07; annotated alignment and false-match checks |
| EG-12 | Comparison workspace and visualization | Frontend | EG-11 contract; matched/unmatched and limitations |
| EG-13 | Motif clustering and typed knowledge graph | Audio ML / Backend | EG-06/09; manually reviewed relationships and provenance |
| EG-14 | Collaboration and revocable sharing | Backend / QA | EG-01/09; cross-role/granted/revoked access tests |
| EG-15 | Assistant tool registry and deterministic reports | Backend / AI | EG-06/09/11; authorized references, no LLM dependency |
| EG-16 | Optional free LLM integration | AI | EG-15; authorized access proven; grounded and unsupported-claim checks |
| EG-17 | Creative analytics and exports | Frontend / Backend | EG-09/11/13; export respects sharing, measured analyses |
| EG-18 | Browser-compatible inference / efficiency | Audio ML | EG-03/07; validated ONNX ops, size, latency, memory; fallback |
| EG-19 | Bounded public demo | Frontend / QA | EG-02/07/09/11; genuine query and diff, permission-cleared samples |
| EG-20 | Tests, security checks, model and deployment evaluation | QA / Infrastructure | Required core issues; frontend/backend tests, cross-tenant protections, measured results |
| EG-21 | Free deployment and smoke test | Infrastructure | EG-19/20; aggregate quota, actual public URL, smoke test |
| EG-22 | Release docs and verified resume evidence | Lead / QA | EG-20/21; actual shipped functionality, genuine AI attribution |
| EG-23 | Optional expanded ML, specialized annotations and model experiments | Audio ML | Approved separate budget-free scope, authorized data, improved validated benchmark; no fabricated metric |

## Fifteen-day milestone targets (EST)

Owner approved a compressed 15-day schedule and a fully functional live $0 release target on December 24, 2026. EG-01a workspace authorization policy is already merged; resume actual checkpoints rather than redoing it. Preserve every approved product decision and acceptance test. Prioritize product and security critical path, parallelize independent scoped tasks with one integrator per shared contract/migration, and run targeted tests every day. Dates are targets, never automatic completion claims.

| Day | Date | Critical outcome |
|---|---|---|
| 1 | Dec 24 | EG-01b persistent membership/auth/API foundations and begin hosting entitlement/access audit (EG-21). |
| 2 | Dec 25 | EG-02 private ingestion/file validation/storage/retention and migrations, EG-04 library shell; permission-cleared evaluation manifest EG-05. |
| 3 | Dec 26 | EG-03 real decoding, segmentation, pitch/tonic and feature baseline; private upload and library integration; job failure/retry tests. |
| 4 | Dec 27 | EG-06 authorized features/embeddings and scoped vector retrieval; held-out split; numerical evidence. |
| 5 | Dec 28 | EG-07 partial audio/humming/instrument retrieval and re-ranking; EG-08 text/metadata/filter interface; deployment route and user-action decision. |
| 6 | Dec 29 | Real search UI and measured baseline/robustness; EG-09 version DAG, milestones and annotations. |
| 7 | Dec 30 | EG-10 version graph UI and evidence-backed relationship suggestions; EG-14 sharing roles/revocation and private file tests. |
| 8 | Dec 31 | EG-11 temporal alignment and comparison engine, measured error and unsupported/uncertain behavior. |
| 9 | Jan 1 | EG-12 comparison UI, matched/unmatched evidence; EG-13 motifs/typed graph and provenance; verify graph isolation. |
| 10 | Jan 2 | EG-15 deterministic assistant tools/reports; EG-17 analytics and exports; test revocation/assistant context and exports. Optional EG-16/18 if eligible. |
| 11 | Jan 3 | EG-19 bounded demo with licensed materials, real query/version/compare; end-to-end checks; first release-candidate deployment if verified eligible. |
| 12 | Jan 4 | Fill approved collaboration, discovery, analytics, specialized Indian music analysis/evidence gaps; verify consent/privacy; benchmark plan actual results. |
| 13 | Jan 5 | EG-21 public frontend/API URLs targeted; fresh-session demo upload/query/compare and budget smoke; fix core blockers. |
| 14 | Jan 6 | EG-20 quality freeze: pytest, Vitest, Playwright, integration/security, dependency scans and real ML measures; fix regressions. |
| 15 | Jan 7 | EG-22 release gate, actual public URL smoke, reproducible local setup, rights manifest, quota evidence, demo walkthrough and accurate resume evidence. |

Optional EG-16, EG-18 and EG-23 (LLM, browser optimization/ONNX and expanded ML experimentation) remain approved conditional extensions, attempted only with a viable free and rights-cleared route after core requirements are stable.


## Priority policy

Mandatory public initial release: authorized ingestion and private workspace, real musical retrieval, version graph, comparison, bounded permission-cleared demo, reproducible local profile, measured evaluation, docs, software tests, and live verified public deployment without charges. Advanced targets: discovery, richer graph, collaboration, analytics, optional LLM, ONNX and custom model training. Explicitly report incomplete or local-only capability; do not silently conflate a UI placeholder with shipped functionality. If free infrastructure does not support a mandatory item, document the blocker and request decision; never upgrade a plan autonomously.

## Delivery controls and $0 deployment

- Start deployment readiness immediately; verify active free-only accounts, route and permissions by Day 3, decide by Day 5, target live candidate Day 11 and real public URLs Day 13. Do not wait until release day to discover missing provider access or audio rights. Notify the owner early if an account, authorized dataset or approval is missing.
- Candidates: Cloudflare Pages, Render free consolidated API/worker, Supabase free private storage/pgvector or Neon free PostgreSQL; retain full local Compose with RabbitMQ/Redis and documented bounded job fallback. Sources: https://render.com/docs/free, https://developers.cloudflare.com/pages/platform/limits/, https://supabase.com/pricing, https://neon.com/docs/introduction/plans. Render's free instance hours are shared per workspace and outbound transfer can incur charges with payment details. Verify actual combined account limits, quotas, no-charge configuration and eligibility before deployment; cap workload, duration, ephemeral storage, jobs and concurrency. Do not add paid services or keys, card-backed trials, upgrade, quota overages, enroll Azure, or use keep-alive tricks. $0 is a hard combined constraint.
- Live means a real public frontend/backend, bounded permission-cleared demonstration with real retrieval, version graph and comparison, not static screenshots or fake responses. Protect user uploads by private access and retention/deletion requirements, verify DB/vector/storage/graph/assistant permissions, and include actual measured retrieval/alignment results. Use only authorized existing recordings and properly documented rights, including rights for public distribution; no protected music fetching, reconstruction, direct music composition, unapproved model training, or fabricated results. If material is unavailable, request permission-cleared examples rather than synthesize or mislabel audio.
- Keep [ACCEPTANCE.md](ACCEPTANCE.md) unchanged. Record today’s actual PRs, commits, CI, benchmark evidence/omissions, forecast against January 7 and next steps at each checkpoint. If a core item remains unfinished, report it accurately and ask before changing approved scope; never declare full completion or deployment without actual observed results. Verify owner-authorized free deployment/access and enforceable zero spend; if unavailable, report the blocker rather than bypass guardrails.
