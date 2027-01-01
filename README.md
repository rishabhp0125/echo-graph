# EchoGraph

**Intelligent Musical Memory & Version Control**

EchoGraph is a planned music intelligence workspace for finding, analyzing, and understanding the evolution of musicians' authorized recordings. It combines a searchable audio archive, non-destructive recording version history, musical comparison, relationship graphs, and optional grounded AI assistance.

> **Current status: development in progress.** Setup is verified and the workspace API and browser session foundations have been merged; private local ingestion, analysis, numerical retrieval and manual version-graph foundations are under development. No deployed service or complete user workflow yet; planned features are not shipped.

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
- [Free hosting decision and deployment gate](docs/HOSTING_DECISION.md)
- [Hosted readiness build, migration and approval runbook](docs/HOSTED_READINESS.md)
- [Agent instructions](AGENTS.md)

## Backend development

Python 3.12 and PostgreSQL 17 with pgvector are used for the workspace API foundation. Install dependencies from `backend/requirements.txt` in an isolated environment. Use only a disposable local database for development and tests. Apply `backend/migrations/001_workspaces.sql` then `backend/migrations/002_workspace_runtime.sql` then `backend/migrations/003_recordings.sql` then `backend/migrations/004_analysis_jobs.sql` then `backend/migrations/005_analysis_results.sql` and `backend/migrations/006_retrieval_vectors.sql` then `backend/migrations/007_recording_deletion.sql` then `backend/migrations/008_version_graph.sql` then `backend/migrations/009_annotations.sql` then `backend/migrations/010_preferred_take.sql` then `backend/migrations/011_membership_revocation.sql` then `backend/migrations/012_hosted_upload_reservations.sql` then `backend/migrations/013_hosted_upload_promotion.sql` then `backend/migrations/014_hosted_upload_recovery.sql` then `backend/migrations/015_hosted_upload_recovery_discovery.sql` with `psql -v ON_ERROR_STOP=1 -f <migration>` against the separately configured disposable database (never put credentials in command history or Git). Migrations 002, 004 and 007 require a trusted schema owner with CREATEROLE. Migration 006 requires a trusted local migration role and installed pgvector extension files; CI uses a disposable PostgreSQL 17/pgvector container. Migrations 002, 004 and 007 create restricted NOLOGIN roles, not production credentials.

From `backend`, run `python -m unittest discover -s tests -v` (database integration tests require `TEST_DATABASE_URL` targeting the disposable `echograph_test` database). For service startup, set `DATABASE_URL`, `SUPABASE_URL`, and `SUPABASE_ANON_KEY` via the environment or authorized secure secret inputs; run `uvicorn echograph.main:create_app_from_env --factory`. For a remote PostgreSQL connection, use `postgresql+psycopg://` with `sslmode=verify-full` and the provider's trusted CA configuration. No production migration or deployment is performed automatically. Supabase Auth identity is resolved server-side; workspace permissions are scoped to authoritative membership. Set `FRONTEND_ORIGIN` to the exact frontend origin (HTTPS or local loopback) for cross-origin browser use. Workspace creation is capped at five owned workspaces per principal, including inactive owner memberships. List requests support `limit` (1–50) and `offset` (0–10000); workspace creation JSON is capped at 4 KiB and provider authentication is bounded by a per-process token bucket. Before public deployment, provision a separate secure server-only login inheriting only `echograph_workspace_runtime`, verify its actual grants, add shared ingress/abuse limits, and test real provider authentication; the runtime role is not a replacement for server-side tenant authorization. The [browser session shell](frontend/README.md) supports existing-account sign-in, workspace listing/creation and memory-only sessions; real provider integration is not yet verified. Private local ingestion is available when explicitly configured. Bounded retrieval and manual graph routes remain explicit local-only opt-in; no production enablement.

## Private media validation foundation

The backend validates already-staged, authorized PCM WAV files only (20 MiB maximum, up to 300 seconds of decoded audio, 8–48 kHz, mono/stereo). It uses ffprobe and a bounded complete FFmpeg decode through a local descriptor with no network protocols, calculates SHA-256 without altering the original, and rejects unsafe staging, malformed or unsupported media, and absent rights attestation. For the isolated local profile only, set `ECHO_LOCAL_STORAGE_ROOT` to an existing canonical private directory (mode 0700, trusted ancestors) outside the repository. Run a single backend process. `GET /api/workspaces/{workspace_id}/recordings` lists permitted metadata; `POST` accepts raw WAV bytes, `Content-Type: audio/wav`, `X-Recording-Filename` and `X-Recording-Title` (percent-encoded UTF-8), and `X-Recording-Authorized: true` as explicit rights attestation. Both require verified membership; upload authorization rechecked on DB insert. Workspace-scoped content hashes deduplicate; quotas cap 10 recordings/100 MiB per workspace and 100/500 MiB deployment-wide. Local private storage preserves validated original bytes and denies overwrites. Definite transaction rejections clean new bytes; ambiguous DB failure preserves potentially referenced bytes. Local owner-requested original erasure is available in the restricted profile below. Broader retention, orphan reconciliation, secure hosted object storage, shared ingress/concurrency and worker resource isolation remain release gates. No deployed processing worker, playback, hosted service or rights verification is claimed. Other formats and full local/public profiles remain planned, not removed. Tests use ephemeral nonmusical all-zero WAV fixtures and malformed bytes; no corpus or benchmark claim.

The versioned acoustic baseline (`backend/echograph/audio_features.py`) produces measured mono RMS, peak, silence fraction and timestamped overlapping windows from a verified staged recording. The combined internal analysis also measures sparse pitch periodicity and pitch-class evidence; these are not validated tonic/Sa/raag or musical similarity estimates.

## Durable analysis queue foundation

Migrations 004–005 and the internal queue store allow one job per recording, scoped enqueue/status, bounded worker claims, expiration fencing, and up to three attempts. The separate worker role obtains object metadata only for an active authorized lease. The one-job worker (`backend/echograph/analysis_worker.py`) stages verified private bytes, rechecks access, decodes and computes features, and atomically persists a bounded versioned result with the successful state. The environment-based app enables the enqueue/status, retrieval and manual project/idea/version routes only in the explicitly restricted local analysis profile described below. A secure hosted worker, retention handling, and production configuration remain required before enabling the queue for real recordings. No remote database migration is performed.

## Retrieval descriptor and candidate baseline

Versioned measured acoustic and optional pitch-class descriptions can be derived from a completed durable result and indexed by an authorized server-side caller. The internal pgvector store ranks candidates in an authorized workspace by a bounded numeric component distance; missing evidence is excluded. A scoped, explicit local-only HTTP route and browser search panel expose this limited whole-recording numeric baseline. It is not a public search route, approximate learned embedding index, or validated musical retrieval system. It makes no claim of melody, rhythm, tonic or match accuracy. Held-out permission-cleared recordings, additional musical features, query handling and measured retrieval evaluation remain required.

### Weighted browser ranking

In **Find similar recordings**, choose **Weighted acoustic and pitch-class distances** to retrieve up to ten authorized indexed acoustic candidates. The browser combines the two measured distances using the selected acoustic weight (10–90%, default 50%) and complementary pitch-class weight, with fixed pitch-class bins; lower distances rank first. A pair without usable pitch-class distance remains in a separate acoustic-only fallback list, not assigned a fabricated weighted score. An optional bounded title/filename filter narrows those returned candidates locally; it does not search outside the authorized library or issue a server-side text search. Changing weights reorders existing measured results without a new request. This is a bounded interim whole-recording heuristic, not a learned embedding, melody/rhythm/timbre model, transposition-aware hybrid, or measured retrieval accuracy.

## Explicit restricted local analysis and graph profile

For isolated development only, after applying migrations 001–015, configure separate trusted local PostgreSQL logins inheriting solely their designated NOLOGIN groups: API login `echograph_workspace_runtime`, one-job analysis worker login `echograph_analysis_worker_runtime`, and one-shot deletion worker login `echograph_deletion_worker_runtime`. No login may be the schema owner, possess elevated roles, CREATE privilege on the database or application schema, or unrelated/direct grants. Verify privileges with the local database administrator; runtime checks reject elevated or extra inherited roles but cannot replace a complete grant audit. Use numeric loopback PostgreSQL URLs (`127.0.0.1` or `::1`) with explicit login and database, without URL options. Keep passwords in separately configured secure environment inputs, not commands, Git, or frontend.

- API environment: `ECHO_LOCAL_ANALYSIS=1`, the API-only `DATABASE_URL`, an existing private canonical `ECHO_LOCAL_STORAGE_ROOT`, the previously described Auth settings, and optional exact loopback `FRONTEND_ORIGIN`. From `backend`, start a single instance with `uvicorn echograph.main:create_app_from_env --factory --host 127.0.0.1 --no-proxy-headers`. Never expose this local profile through a public proxy. Default is disabled.
- Worker environment (separate process): `ECHO_LOCAL_ANALYSIS=1`, its own `ECHO_ANALYSIS_WORKER_DATABASE_URL`, same restricted storage root. From `backend`, run `python -m echograph.local_worker` to process at most one authorized claim; it reports only an outcome, not private data. It is not a background loop or hosted worker.
- The local API exposes authorized analysis enqueue/status, index and whole-recording similarity routes, plus manual project/idea/version/link routes and scoped numerical comparison. Manual graph edges are scoped and cycle-checked; the browser now exposes manual project/idea/version history and existing-recording numerical comparison. Suggested relationships, richer graph visualization, hosted storage, complete musical comparison and release tests remain unfinished. See the [local browser walkthrough](frontend/README.md#local-walkthrough-not-an-acceptance-result).

### Version annotations and milestones

In the restricted local profile, select a version in its project/idea graph. The authenticated routes
`GET` and `POST /api/workspaces/{workspace_id}/projects/{project_id}/ideas/{idea_id}/versions/{version_id}/annotations` list and append timestamped notes or milestones. POST accepts only `previous_id` (null for a new note), integer `at_ms` within the recording duration, `kind` (`note` or `milestone`), and single-line `text` (1–500 trimmed characters). A revision must name the current tip of the same kind and version; earlier text and timestamps remain immutable. The API returns only annotation ID, predecessor, timestamp, kind and text, not audit identities. Only current owners/editors may append; viewers may read. Records are bounded to 64 revisions per version and 512 per workspace; missing, inaccessible and stale revision targets are uniformly unavailable. Erasing a recording cascades through version nodes and annotations. This is a private local path, not public sharing, audio editing or production enablement. Do not enter secrets or third-party private notes in public test fixtures.

### Preferred take

The restricted local idea route `GET /api/workspaces/{workspace_id}/projects/{project_id}/ideas/{idea_id}/preferred-take` returns the current explicit preference as `{"version_id": null}` or a version UUID. An active owner/editor can POST the same exact JSON shape to select an existing version of that idea or clear the preference with null. Active members may read; wrong scope or revoked/edit-ineligible access is unavailable. Selecting, replacing or clearing a preference changes only the current marker, not version nodes, history, links, annotations or audio. If the selected recording is erased, the scoped marker is removed by cascading deletion. No automatic choice or inference from similarity; no hosted release claim.

### Local recording erasure walkthrough

With migrations 001–015 applied and the restricted API running as described above, an authenticated active workspace owner may request deletion using `DELETE /api/workspaces/{workspace_id}/recordings/{recording_id}` with the owner's bearer access token. Use an authorized disposable recording if exercising this locally. A successful response is HTTP 202 with `{"status":"erasure_requested"}`. The recording and its database derivatives are revoked atomically and the original is queued for erasure. This response does not confirm physical removal. Missing, unauthorized, wrong-workspace and already-requested targets return 404. A service failure returns 503.

The separate deletion worker requires `ECHO_LOCAL_ANALYSIS=1`, the same private `ECHO_LOCAL_STORAGE_ROOT`, and its own `ECHO_DELETION_WORKER_DATABASE_URL` configured securely with a numeric loopback PostgreSQL+psycopg URL and no URL options. Its login must inherit only `echograph_deletion_worker_runtime` and satisfy the same restrictions and grant audit described above. The worker verifies the connected role before touching storage. From `backend`, run `python -m echograph.local_deletion_worker` with those environment variables already configured. No command arguments are accepted. It processes at most one queued original and prints `erased_original`, `idle`, or `unavailable`; unavailable exits nonzero. Storage failures leave the request pending for a later explicit invocation. Pending originals continue to count against quota until acknowledged.

The outcome concerns only the queued local original. Temporary analysis stages, backups, orphan files and hosted storage are outside this guarantee. There is no automatic queue drain or hosted erasure service. The walkthrough requires no deletion of real user recordings.

### Passage search

The restricted local profile also exposes
`GET /api/workspaces/{workspace_id}/recordings/{recording_id}/passages`.
Send the verified user's bearer token. The source must have a current authorized
analysis, and candidates must have been explicitly indexed in the same workspace.
The optional `limit` is 1–10 (default 5). The request takes no body and rejects
unknown or repeated query parameters. The source is excluded from results.

The response has `status`, `matches`, and `limitations`. Status is `ranked`,
`insufficient_query_evidence`, or `no_comparable_passages`. Each match contains a
`recording_id` and an `alignment` with source and candidate spans in seconds,
matched observation count, coverage and pitch error in cents. Unmatched spans
describe audio outside the alignment, without establishing structural changes.
The service considers at most ten indexed acoustic candidates and excludes
abstained alignments. Ranking uses sparse absolute-pitch evidence and is not
calibrated match confidence. Unobserved audio is not compared, and transposed
passages may be missed. This is a bounded heuristic without held-out musical
evaluation.

An unavailable or unauthorized source returns 404. Invalid parameters or a
request body are rejected. Concurrent searches are limited to one per API
process and may return 429 with `Retry-After: 1`. Service failures return 503.
The local-only process limit does not provide shared hosted ingress protection. Migration 012 and the internal hosted reservation helper provide a pre-upload capacity fence, counting outstanding reservations alongside live and pending-erasure bytes. Migration 013 and the internal hosted ingestion coordinator implement exact upload verification and atomic reservation-to-recording registration. They are not wired to an HTTP route or live storage; failed or ambiguous attempts remain reserved pending a separately authorized reconciliation protocol. See the [hosted readiness runbook](docs/HOSTED_READINESS.md).
See the [browser walkthrough](frontend/README.md#local-walkthrough-not-an-acceptance-result)
for indexing and searching.

The local profile does not certify production credentials, real provider authorization, deployment, or held-out musical quality.

## Constraints and attribution

- $0 combined hosting budget with ChronicleGate; no purchases, paid upgrades, subscriptions, or metered services without explicit approval.
- Only use authorized audio and data. No external fetching of protected music; no unauthorized redistribution or model training. Original recordings are preserved subject to user-directed deletion.
- Public demos must use synthetic nonmusical test data or appropriately permission-cleared audio; demo visitors' raw queries are private and temporary.
- This is an AI-assisted development project directed by Rishabh Prasad. Development agents are to acknowledge substantive AI implementation contributions accurately; neither the README nor commit history may imply independent human coding where it did not occur.

### Existing workspace membership review and revocation

In the restricted local analysis profile only, an active workspace owner can request `GET /api/workspaces/{workspace_id}/members` (up to 100 existing membership rows, including inactive rows), then explicitly revoke a non-owner membership with an empty `POST /api/workspaces/{workspace_id}/members/{user_id}/revoke`. No request can grant, reactivate, change roles, or revoke an owner. The operation is idempotent and returns 204 only after the server accepts the revocation; subsequent access checks use the authoritative membership. The routes are disabled outside the restricted profile. Invitations, selected-recipient links, public sharing, hosted authentication/storage and release-level revocation acceptance remain outstanding.


### Internal hosted orphan recovery foundation

Migration 014 records positive completion only after the internal coordinator
has received the exact upload acknowledgment and verified matching private
readback of the one-shot write. An active workspace owner can ask the trusted
server store to recover an exact reservation: never-started attempts can be
cancelled, and positively completed started attempts are atomically exchanged
for pending erasure. Started attempts with uncertain completion remain
reserved. Pending erasure retains the quota until confirmed deletion; no
automatic deletion, expiry, object listing, HTTP route or live provider
integration is introduced. See the [hosted readiness runbook](docs/HOSTED_READINESS.md).

Migration 015 provides bounded server-only discovery of eligible reservations
for the current workspace owner (up to ten, no audio/digest/uploader
metadata), enabling explicit recovery even when the original in-memory
ticket was lost. It rechecks the exact candidate state before acting:
an unstarted ticket that has since started cannot be cancelled or queued
using a stale candidate. No uncertain started ticket is offered, and no
automatic recovery or public inventory route is enabled.
