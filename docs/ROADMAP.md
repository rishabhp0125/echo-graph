# Roadmap and task backlog — planning only

**Setup gate:** both scheduled preflights passed; development may start only after the verified unlock PR merges and evidence remains valid. See [setup verification](SETUP_STATUS.md). This four-week outline is proposed, not executed. Prioritized core release precedes advanced extensions. Issue IDs are stable planning labels, not claims of created GitHub issues.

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

## Four-week milestone targets (after feature gate unlock)

1. **Week 1:** EG-01–05. Verified auth, ingestion, processing, recording library, dataset manifest; initial automated tests.
2. **Week 2:** EG-06–08. Real searchable passages; comparison of DSP, embedding, hybrid baselines; robust partial search; held-out evaluation. EG-05 differentiates train/test by idea/performer where feasible.
3. **Week 3:** EG-09–13. Version histories, comparisons, graphs, annotations, relationship suggestions and measured alignment evidence.
4. **Week 4:** EG-14–22. Collaboration, bounded demo, deterministic assistant tools, analytics, public free hosting, security and release checks. Add EG-16/18/23 only if resources and test evidence permit.

## Priority policy

Mandatory public initial release: authorized ingestion and private workspace, real musical retrieval, version graph, comparison, bounded permission-cleared demo, reproducible local profile, measured evaluation, docs, software tests, and live verified public deployment without charges. Advanced targets: discovery, richer graph, collaboration, analytics, optional LLM, ONNX and custom model training. Explicitly report incomplete or local-only capability; do not silently conflate a UI placeholder with shipped functionality. If free infrastructure does not support a mandatory item, document the blocker and request decision; never upgrade a plan autonomously.
