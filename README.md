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

Python 3.12 and PostgreSQL 17 are used for the workspace API foundation. Install dependencies from `backend/requirements.txt` in an isolated environment. Use only a disposable local database for development and tests. Apply `backend/migrations/001_workspaces.sql` and then `backend/migrations/002_workspace_runtime.sql` with `psql -v ON_ERROR_STOP=1 -f <migration>` against the separately configured disposable database (never put credentials in command history or Git). Migration 002 requires a trusted schema owner with CREATEROLE. It creates a restricted NOLOGIN role, not a production credential.

From `backend`, run `python -m unittest discover -s tests -v` (database integration tests require `TEST_DATABASE_URL` targeting the disposable `echograph_test` database). For service startup, set `DATABASE_URL`, `SUPABASE_URL`, and `SUPABASE_ANON_KEY` via the environment or authorized secure secret inputs; run `uvicorn echograph.main:create_app_from_env --factory`. For a remote PostgreSQL connection, use `postgresql+psycopg://` with `sslmode=verify-full` and the provider's trusted CA configuration. No production migration or deployment is performed automatically. Supabase Auth identity is resolved server-side; workspace permissions are scoped to authoritative membership. Set `FRONTEND_ORIGIN` to the exact frontend origin (HTTPS or local loopback) for cross-origin browser use. Workspace creation is capped at five owned workspaces per principal, including inactive owner memberships. List requests support `limit` (1–50) and `offset` (0–10000); workspace creation JSON is capped at 4 KiB and provider authentication is bounded by a per-process token bucket. Before public deployment, provision a separate secure server-only login inheriting only `echograph_workspace_runtime`, verify its actual grants, add shared ingress/abuse limits, and test real provider authentication; the runtime role is not a replacement for server-side tenant authorization. The [browser session shell](frontend/README.md) supports existing-account sign-in, workspace listing/creation and memory-only sessions; real provider integration is not yet verified. Uploads and retrieval are still pending.

## Private media validation foundation

The backend validates already-staged, authorized PCM WAV files only (20 MiB maximum, up to 300 seconds of decoded audio, 8–48 kHz, mono/stereo). It uses ffprobe and a bounded complete FFmpeg decode through a local descriptor with no network protocols, calculates SHA-256 without altering the original, and rejects unsafe staging, malformed or unsupported media, and absent rights attestation. Caller-owned private 0700 staging, actual rights and membership checks, quota enforcement, private object storage, persistence, duplicate enforcement and retention/deletion integration remain required. No upload endpoint or processing job is available yet. Other formats and full local/public profiles remain planned, not removed. Tests use ephemeral nonmusical all-zero WAV fixtures and malformed bytes; no corpus or benchmark claim.

## Constraints and attribution

- $0 combined hosting budget with ChronicleGate; no purchases, paid upgrades, subscriptions, or metered services without explicit approval.
- Only use authorized audio and data. No external fetching of protected music; no unauthorized redistribution or model training. Original recordings are preserved subject to user-directed deletion.
- Public demos must use synthetic nonmusical test data or appropriately permission-cleared audio; demo visitors' raw queries are private and temporary.
- This is an AI-assisted development project directed by Rishabh Prasad. Development agents are to acknowledge substantive AI implementation contributions accurately; neither the README nor commit history may imply independent human coding where it did not occur.
