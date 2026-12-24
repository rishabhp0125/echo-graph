# EchoGraph — finalized product specification

Status: approved design, **implementation authorized after verified setup unlock merges**. All 41 owner decisions are recorded below; implementation coverage must not be presumed. This is the unified EchoArchive + TakeGraph concept.

## Product and audience

EchoGraph lets individual musicians and collaborating groups discover, search, compare, organize, and version their own authorized recordings. It is universal in musical style, with tonic-relative tools and optional Indian music analysis. It connects recordings and ideas rather than generating replacement performances. Public demo and private workspaces are distinct; visitors' short query audio does not enter the public collection.

## Approved decisions (1–41)

| # | Topic | Approved selection |
|---:|---|---|
| 1 | Target audience | C — Individual and collaborative workspaces |
| 2 | Musical specialization | C — Universal with Indian music specialization |
| 3 | Primary functionality | C — Unified musical intelligence workspace (archive + version control) |
| 4 | Search capabilities | C — Multimodal search engine (text, audio, humming, playing, existing passages, filters) |
| 5 | Live website | C — Public demo and private workspaces |
| 6 | Recording ingestion | C — Unified upload, bulk upload, browser recording, metadata, validation, duplicate detection |
| 7 | Audio processing | C — Multi-level acoustic, musical, and semantic analysis |
| 8 | Segmentation | C — Hybrid whole-recording, overlapping-window, detected-phrase, annotated-section indexes |
| 9 | Musical representation | C — Hybrid musical features and learned embeddings |
| 10 | Search architecture | C — Multi-stage hybrid retrieval and detailed re-ranking |
| 11 | Search modes | C — Configurable melody, rhythm, timbre and transposition/tempo preferences |
| 12 | Musical discovery | C — Unsupervised motif discovery and suggested recording relationships |
| 13 | Indian music analysis | C — Extended tonic/Sa-relative analysis, pitch transitions, raag and taal annotations/candidates |
| 14 | Project hierarchy | C — Multi-level musical workspace and cross-project relationships |
| 15 | Version creation | C — Intelligent version suggestions with human confirmation |
| 16 | Version history | C — Non-linear musical version graph with branches and related ideas |
| 17 | Performance alignment | C — Musically adaptive temporal alignment (partial and imperfect matches supported) |
| 18 | Musical difference engine | C — Multi-dimensional musical diff |
| 19 | Knowledge graph | C — Unified musical knowledge graph, relationship provenance and confirmation |
| 20 | Milestones and annotations | C — Time-aligned creative annotations, named milestones, preferred takes |
| 21 | History and restoration | C — Non-destructive musical history and limited recovery, except requested permanent deletion |
| 22 | AI assistant architecture | C — Agentic, evidence-grounded RAG musical intelligence assistant |
| 23 | AI assistant capabilities | C — Interactive workspace assistant with proposed organizational changes and approvals |
| 24 | Collaboration | C — Role-based collaborative workspaces (owner, editor, contributor, viewer) |
| 25 | Privacy and sharing | C — Private default, workspace, selected users, revocable links, authorized public showcase |
| 26 | Public demonstration | C — Complete interactive demonstration of real audio retrieval, graph, comparison, optional assistant |
| 27 | Application layout | C — Unified musical workspace |
| 28 | Visual design | C — Professional creative intelligence workspace, dark and light themes |
| 29 | Analytics and reporting | C — Creative history analytics and export of authorized results |
| 30 | Technology stack | C — Hybrid production AI architecture |
| 31 | ML strategy | C — Hybrid model development and comparison of simple/pretrained/custom representations |
| 32 | Dataset strategy | C — Multi-source authorized collection, controlled transformations, train/eval separation |
| 33 | Inference deployment | C — Hybrid inference (browser, bounded backend, full local processing) |
| 34 | Storage architecture | C — Tiered private audio, indexed features and database metadata |
| 35 | AI infrastructure | C — Tool-based RAG; core query/analysis independent of paid LLM |
| 36 | Hosting | C — Sustainable hybrid free-tier deployment; combined $0 with ChronicleGate |
| 37 | Model evaluation | C — Comprehensive musical retrieval evaluation and resource measurements |
| 38 | Infrastructure | C — Reproducible ML engineering infrastructure, Docker, MLflow, versioned configurations, optional Azure |
| 39 | Testing | C — Comprehensive software and ML testing, including workspace isolation |
| 40 | Repository | B — Unified monorepo |
| 41 | Implementation priorities | B — Functional core with advanced ML extensions |

## Core flows

1. **Ingest:** A musician creates a personal or shared workspace. Upload or record authorized audio; validate media, detect hash duplicates, preserve original; store metadata and asynchronous status. Report processing failures and allow retry.
2. **Index and search:** Extract pitch, tonic candidates, tempo/rhythmic/temporal and spectral features; segment and store representations; use approximate vector retrieval and workspace-filtered metadata; re-rank comparable passages with musical feature comparison and temporal alignment. Return ranked recording references, timestamps, and measured evidence, not fictional match scores.
3. **Version:** Create a musical idea, propose/confirm a related version, add branches, milestones and time-aligned notes. Store links with provenance; never overwrite originals and never automatically merge or manufacture musical content.
4. **Compare:** Match comparable passages with confidence; display pitch/tonic or duration/tempo differences, phrase and structural additions/removals, and supported acoustic/rhythmic/expressive changes. Reject unsupported or weak alignment rather than force comparisons.
5. **Discover:** Cluster or find related authorized segments; classify edges as manual, suggested, confirmed, rejected or superseded. Similarity never establishes artistic influence.
6. **Assist:** Retrieve permitted references and structured evidence, call only allowed tools, generate evidence-grounded answers if an authorized free LLM is available or show deterministic summaries/search otherwise. Proposed edits require approval; no audio generation or replacement.
7. **Share:** Role- and resource-authorized private/workspace/selected-person/revocable-link/public-showcase access. Owner authorizes publication explicitly. Deletion removes the targeted original and derived artifacts/links as required; history cannot defeat deletion.
8. **Recruiter demo:** Permission-cleared sample library with no-account bounded query, real search and comparison, version graph and motif evidence. Visitor queries temporary and never silently retained into the public collection.

## Main screens

Home, Library, Search, Projects, Ideas, Version Graph, Compare, Discover, AI Assistant, Analytics, Settings. Provide dark/light modes and responsive layouts. Use clear labels, waveform/feature views, version branching, accessible interactions, and accurate status/errors. No mock metrics presented as measured results.

## Capability and data boundaries

- EchoGraph analyzes only user-uploaded/authorized audio and permission-cleared examples. Do not fetch protected music externally, reconstruct missing music, or generate a replacement recording; no automatic audio merging. Do not use user recordings for ML training without explicit permission, and keep training/evaluation splits grouped by musical idea/performer wherever feasible.
- Tonic, phrase boundaries, raag, taal, ornamentation, and timbre similarity may be uncertain; surface confidence and evidence, allow correction. Do not claim musical understanding beyond measured features.
- Prefer authorized self-recordings and controlled changes to existing authorized material for retrieval evaluation. Respect original material, privacy, and rights; immutable storage history is limited by explicit deletion.
- Combined ChronicleGate/EchoGraph infrastructure budget: $0. Public demo may be smaller than local architecture; never promise always-on uptime or paid model capabilities. Optional advanced training, ONNX inference, cloud services, or LLM integration depend on measured feasibility and permissions.

See [architecture](ARCHITECTURE.md), [roadmap](ROADMAP.md), and [acceptance](ACCEPTANCE.md).
