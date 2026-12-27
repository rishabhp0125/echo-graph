# EchoGraph

**Intelligent Musical Memory & Version Control**

EchoGraph is a planned music intelligence workspace for finding, analyzing, and understanding the evolution of musicians' authorized recordings. It combines a searchable audio archive, non-destructive recording version history, musical comparison, relationship graphs, and optional grounded AI assistance.

> **Current status: development in progress.** Setup is verified and the workspace API and browser session foundations have been merged; private ingestion is under development. No deployed service or complete user workflow yet; planned features are not shipped.

## Intended experience

- Search recordings by humming, playing a phrase, text, metadata, or an existing audio segment.
- Compare authorized performances across changes in tempo, tonic, phrasing, and structure.
- Maintain creative branches, versions, milestones, and timestamp-based annotations.
- Discover and confirm related motifs across recordings.
- Use individual and collaborative workspaces, with recordings private by default.
- Offer a bounded public demo using permission-cleared recordings and actual retrieval and comparison, not fabricated results.

The product is universal across musical styles, with additional support for Indian music (Sa-relative pitch representations, tonic candidates, continuous pitch transitions, and optional raag/taal annotations).

## Specifications

- [Product specification (41 decisions)](docs/PRODUCT_SPEC.md)
- [Architecture and deployment](docs/ARCHITECTURE.md)
- [Development roadmap and issue-sized tasks](docs/ROADMAP.md)
- [Acceptance criteria](docs/ACCEPTANCE.md)
- [Development workflow](docs/WORKFLOW.md)
- [Agent instructions](AGENTS.md)

## Backend development

Python 3.12 and PostgreSQL 17 are used for the workspace API foundation. Install dependencies from `backend/requirements.txt` in an isolated environment. Use only a disposable local database for development and tests. Apply `backend/migrations/001_workspaces.sql` then `backend/migrations/002_workspace_runtime.sql` then `backend/migrations/003_recordings.sql` and `backend/migrations/004_analysis_jobs.sql` with `psql -v ON_ERROR_STOP=1 -f <migration>` against the separately configured disposable database (never put credentials in command history or Git). Migrations 002 and 004 require a trusted schema owner with CREATEROLE. They create restricted NOLOGIN roles, not a production credential.

From `backend`, run `python -m unittest discover -s tests -v` (database integration tests require `TEST_DATABASE_URL` targeting the disposable `echograph_test` database). For service startup, set `DATABASE_URL`, `SUPABASE_URL`, and `SUPABASE_ANON_KEY` via the environment or authorized secure secret inputs; run `uvicorn echograph.main:create_app_from_env --factory`. For a remote PostgreSQL connection, use `postgresql+psycopg://` with `sslmode=verify-full` and the provider's trusted CA configuration. No production migration or deployment is performed automatically. Supabase Auth identity is resolved server-side; workspace permissions are scoped to authoritative membership. Set `FRONTEND_ORIGIN` to the exact frontend origin (HTTPS or local loopback) for cross-origin browser use. Workspace creation is capped at five owned workspaces per principal, including inactive owner memberships. List requests support `limit` (1–50) and `offset` (0–10000); workspace creation JSON is capped at 4 KiB and provider authentication is bounded by a per-process token bucket. Before public deployment, provision a separate secure server-only login inheriting only `echograph_workspace_runtime`, verify its actual grants, add shared ingress/abuse limits, and test real provider authentication; the runtime role is not a replacement for server-side tenant authorization. The [browser session shell](frontend/README.md) supports existing-account sign-in, workspace listing/creation and memory-only sessions; real provider integration is not yet verified. Private local ingestion is available when explicitly configured; retrieval is still pending.

## Private media validation foundation

The backend validates already-staged, authorized PCM WAV files only (20 MiB maximum, up to 300 seconds of decoded audio, 8–48 kHz, mono/stereo). It uses ffprobe and a bounded complete FFmpeg decode through a local descriptor with no network protocols, calculates SHA-256 without altering the original, and rejects unsafe staging, malformed or unsupported media, and absent rights attestation. For the isolated local profile only, set `ECHO_LOCAL_STORAGE_ROOT` to an existing canonical private directory (mode 0700, trusted ancestors) outside the repository. Run a single backend process. `GET /api/workspaces/{workspace_id}/recordings` lists permitted metadata; `POST` accepts raw WAV bytes, `Content-Type: audio/wav`, `X-Recording-Filename` and `X-Recording-Title` (percent-encoded UTF-8), and `X-Recording-Authorized: true` as explicit rights attestation. Both require verified membership; upload authorization rechecked on DB insert. Workspace-scoped content hashes deduplicate; quotas cap 10 recordings/100 MiB per workspace and 100/500 MiB deployment-wide. Local private storage preserves validated original bytes and denies overwrites. Definite transaction rejections clean new bytes; ambiguous DB failure preserves potentially referenced bytes. Retention/deletion, orphan reconciliation, secure hosted object storage, shared ingress/concurrency and worker resource isolation remain release gates. No active processing worker, playback, hosted service or rights verification is claimed. Other formats and full local/public profiles remain planned, not removed. Tests use ephemeral nonmusical all-zero WAV fixtures and malformed bytes; no corpus or benchmark claim.

The versioned acoustic baseline (`backend/echograph/audio_features.py`) produces measured mono RMS, peak, silence fraction and timestamped overlapping windows from a verified staged recording. It is not yet wired into persisted jobs and does not estimate pitch/tonic or musical similarity.

## Durable analysis queue foundation

Migration 004 and the internal queue store allow one job per recording, scoped enqueue/status, bounded worker claims, expiration fencing, and up to three attempts. The worker role is separate from the API role and cannot read recording objects. Success is deliberately rejected by the database until durable results can be saved atomically. The optional HTTP enqueue/status route exists only when an analysis store is explicitly injected into the application factory for isolated tests; the environment-based app does not enable it. A worker, fresh authorization at processing time, result persistence, and retention handling are still required before enabling the queue for real recordings. No remote database migration is performed.

## Constraints and attribution

- $0 combined hosting budget with ChronicleGate; no purchases, paid upgrades, subscriptions, or metered services without explicit approval.
- Only use authorized audio and data. No external fetching of protected music; no unauthorized redistribution or model training. Original recordings are preserved subject to user-directed deletion.
- Public demos must use synthetic nonmusical test data or appropriately permission-cleared audio; demo visitors' raw queries are private and temporary.
- This is an AI-assisted development project directed by Rishabh Prasad. Development agents are to acknowledge substantive AI implementation contributions accurately; neither the README nor commit history may imply independent human coding where it did not occur.
