# Architecture and deployment — planning only

No infrastructure or product code has been deployed. This document defines intended interfaces and resource profiles.

## Service boundaries and proposed stack

- **Frontend:** React + TypeScript, WaveSurfer.js for inspection/playback of authorized recordings, Cytoscape.js for graph views. Browser recording, audio feature extraction and small compatible ONNX Runtime Web inference where supported.
- **API:** Python + FastAPI, SQLAlchemy models and migrations. Authenticated ingestion, metadata, memberships, permissions, search, version/graph queries, job status, comparisons and assistant. Validate request shape, permissions, file size/type/duration and actual decoding; apply rate limits and workspace quotas.
- **Audio worker:** FFmpeg, librosa, NumPy/SciPy; tonic candidates, pitch/temporal/spectral features, fixed overlap and phrase candidates; PyTorch embeddings where feasible. Capture model/config/feature versions, failure states, and timestamps. Do not synthesize replacement music.
- **Retrieval:** PostgreSQL/pgvector, workspace-filtered candidate retrieval, numerical re-ranking (pitch contour, temporal alignment and weighted evidence). Treat uncertain or partial matching as such.
- **Version and graph:** version DAG for histories; separate typed/provenance-aware relationships among ideas, motifs, recordings, sessions, segments, annotations. SQL relationship tables initially, no additional graph database required.
- **Alignment and diff:** Dynamic Time Warping or validated local sequence alignment; match confidence, comparable regions, measured changes, unmatched/new sections.
- **Background processing:** RabbitMQ in local profile; Redis cache/transient coordination; bounded durable job fallback for hosted profile if free services unavailable. Idempotent ingestion, retries with caps, visible failures, and no duplicate active jobs.
- **Optional assistant:** read authorized search/comparison/graph/metadata/annotation/analytics tools; cite returned internal recording/time references, prevent tool privilege expansion, treat uploaded content and notes as untrusted data. Deterministic search/reports continue if LLM unavailable; proposed metadata edits require user confirmation.
- **ML experiments:** PyTorch, MLflow, versioned dataset manifest, baselines and reproducible runs. Browser export via ONNX only after model operators, latency and memory are verified. Never claim model quality without evaluation.

## Proposed REST boundaries (contracts refined during authorized implementation)

| Path family | Scope |
|---|---|
| /api/workspaces | Membership, invitations, quotas, access |
| /api/recordings | Authorized uploads, metadata, analysis lifecycle |
| /api/recordings/analyze | Idempotent bounded analysis jobs |
| /api/search/audio and /api/search/text | Permitted candidate retrieval, re-ranking and evidence |
| /api/projects and /api/ideas | Workspace creative organization |
| /api/versions | Version DAG, parent links, milestones |
| /api/comparisons | Authorized alignment and diff results |
| /api/graph and /api/annotations | Typed relationships and annotations |
| /api/assistant | Permission-checked retrieval and optional LLM orchestration |

## Entities and permission boundaries

Workspace, User, Membership, RecordingSession, Recording, AudioSegment, AudioFeature, AudioEmbedding, MusicalProject, MusicalIdea, Motif, Version, VersionRelationship, Alignment, Comparison, Annotation, GraphRelationship, AnalysisJob, SharePermission, AssistantSession. Derive workspace from the authenticated caller's authorized membership rather than trust parameters. Enforce resource permissions at query time and before reading original or derived files. Filter vector candidates before retrieval and do not leak scores or identifiers for inaccessible records. Prevent cross-user cache collisions, stale share links and worker-job disclosure. Private object storage; issue scoped, short-lived access URLs where supported. Uploads and queries are private by default.

Audio bytes go to restricted object storage; metadata, version references, access control, vector embeddings and graph relations reside in PostgreSQL; compact feature arrays and analysis artifacts use restricted storage/database as appropriate. Temporary worker files and public query bytes expire and are removed. Permanent deletion removes associated stored audio and derived indexes/links as required; do not recreate deleted content from backups/replays. Keep data manifests devoid of private audio, sensitive PII or credentials.

## Development profile

Separate API, worker, web, PostgreSQL/pgvector, RabbitMQ, Redis, private local/object-store adapter, experiment tracking. Docker Compose for reproducibility; model experiments/evaluation in authorized local environment. Optional Azure/Terraform definitions validated only where eligible and expressly authorized. In local development, keep audio outside Git and use permission-cleared fixtures. Do not pull arbitrary unlicensed records.

## Public profile — $0 total across both projects

As of planning, candidate providers rather than commitments:

| Component | Candidate | Constraint |
|---|---|---|
| Frontend | Cloudflare Pages | Static SPA assets, no continuous heavy backend |
| Backend | Render free Docker service | Shared free quota with ChronicleGate; inactivity sleep, constrained memory; no perpetual compute assumption |
| PostgreSQL/vector store | Supabase or Neon | Confirm current free quotas and pgvector availability; restrict workspace and data size |
| Private object storage | Supabase free storage or eligible Azure only | Verify storage/egress quotas and account permissions; scoped access |
| Browser | ONNX Runtime Web or lightweight DSP | Model size, device support and operators must be measured |
| Background jobs | bounded API job processing or no-charge broker | Limit concurrent work; local RabbitMQ/Redis profile retained |
| LLM | Optional actually free authorized integration | deterministic core always works without external LLM |

No new paid subscriptions, card-required commitments, paid API keys, quota overages, automatic upgrades, or billed infrastructure. Verify provider terms and aggregate EchoGraph/ChronicleGate usage immediately before deployment; no guarantee of permanent availability. Azure for Students eligibility intentionally undecided and only checked with approval before provisioning. Candidate provider links: [Render free](https://render.com/docs/free), [Cloudflare Pages limits](https://developers.cloudflare.com/pages/platform/limits/), [Supabase pricing](https://supabase.com/pricing), [Neon plans](https://neon.com/docs/introduction/plans), [ONNX Runtime Web](https://onnxruntime.ai/docs/tutorials/web/). Avoid relying on compute-based Hugging Face Spaces unless eligibility for genuine no-cost compute is verified.

For live release require real retrieval and comparison, permission-cleared sample fixtures, bounded temporary query processing, robust reset/errors, private workspaces, and documented differences between local and public profiles. If required permissions or server capacity are unavailable, stop and report precise omissions; no fake demonstration output or fabricated deployment links.
