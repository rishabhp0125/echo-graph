# EG-21 hosted readiness runbook — December 30, 2026 (Eastern)

**Not a deployment approval, a deployed app, or full release acceptance.**
The restricted hosted readiness entry point is for workspace API build/configuration
checks only; do not expose it as the public audio demo. Full local functionality
remains separate. No provider changes are authorized by this runbook. Each live
migration, credential, bucket, or service creation needs explicit owner approval.

## 1. Verify no-charge eligibility before any approved live step

Use only the existing EchoGraph Supabase project and Rishabh's existing Render
workspace. The December 30 owner dashboard inventory showed Render Hobby, no
payment card or pending charges, empty services, and 0/750 shared instance hours,
0/5 GB bandwidth, 0/500 pipeline minutes; Supabase was Free, healthy, with no
app migrations or buckets. These are dated account-readiness observations;
recheck plan, current combined ChronicleGate/EchoGraph consumption, actual
storage/database/egress headroom, billing, and no-charge behavior immediately
before creation. Do not infer billing from connector health. If any evidence
is unavailable, stop the affected deployment operation. Keep free services
demand-driven; no keep-alives, paid worker, persistent disk, paid IPv4 add-on,
additional database/project, or automatic upgrade. See [hosting decision](HOSTING_DECISION.md)
and [Render Free terms](https://render.com/docs/free),
[Supabase pricing](https://supabase.com/pricing).

## 2. Rehearse the database migrations without touching hosted data

First run the standard public Linux backend CI against a disposable PostgreSQL
17/pgvector database. Use the exact reviewed commit and trusted migration role;
CI uses an isolated non-production database. Run each reviewed file in this
order, using an authenticated **disposable** psql connection supplied through
the environment, not a connection string in shell history or this repository:

```sh
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/001_workspaces.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/002_workspace_runtime.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/003_recordings.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/004_analysis_jobs.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/005_analysis_results.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/006_retrieval_vectors.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/007_recording_deletion.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/008_version_graph.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/009_annotations.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/010_preferred_take.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/011_membership_revocation.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/012_hosted_upload_reservations.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/013_hosted_upload_promotion.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/014_hosted_upload_recovery.sql
psql -X -v ON_ERROR_STOP=1 -f backend/migrations/015_hosted_upload_recovery_discovery.sql
```

All fifteen are transactional individual scripts, not a single all-or-nothing
upgrade; they are not a repeatable migration runner. Record the exact commit,
ordered applied filenames, transaction outcome and catalog/grant checks, stopping
on first failure. Check actual installed PostgreSQL version, pgvector availability,
extension namespace, target DB and prior catalog/migration state before any
approved live operation. The migration role needs schema ownership, role-creation
authority for 002/004/007, and the ability to install the trusted vector extension.
Migration 006 expects `vector` **in the echograph schema**; having pgvector
available is not proof it is installed. If already installed in another schema
or Supabase cannot install it in the required namespace, stop; prepare and test
a compatibility change in disposable CI. Do not silently relocate or drop an
extension. Keep `echograph` out of the Supabase Data API exposed schema list.

Read-only preflight catalog queries (no user data):

```sql
SELECT current_database(), current_setting('server_version');
SELECT name, default_version, installed_version
FROM pg_available_extensions WHERE name = 'vector';
SELECT e.extname, n.nspname, e.extversion
FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace
WHERE e.extname='vector';
SELECT n.nspname FROM pg_namespace n WHERE n.nspname='echograph';
SELECT rolname, rolcanlogin, rolinherit, rolsuper, rolcreatedb,
       rolcreaterole, rolreplication, rolbypassrls
FROM pg_roles
WHERE rolname IN ('echograph_workspace_runtime',
                  'echograph_analysis_worker_runtime',
                  'echograph_deletion_worker_runtime');
```

## 3. Separate server login from migration owner and verify privileges

The group roles above are `NOLOGIN`, not usable database credentials. After
approved migration verification, provision separate owner-controlled login roles
for API, analysis worker, and deletion worker, each `LOGIN INHERIT`, not
superuser, no CREATE ROLE/DB, replication, BYPASSRLS, schema/table ownership,
or other inherited/direct grants. Use an operator-approved `echograph_`-prefixed API login name; the readiness
config requires that prefix, not the role name itself. Grant each only its corresponding NOLOGIN
group; do not grant this role to the browser, Supabase anon/authenticated,
other projects, or to another service. Store passwords directly in a secure
provider input; never put a password-bearing SQL statement, URI, screenshot,
env file, or log in Git/chat. A trusted migration credential is never a runtime
credential. For now only the API login is needed for the workspace readiness
profile; worker credentials must not be injected until running the isolated
worker profile is approved.

Audit the **effective login**, not only the group DDL. Execute these read-only
checks as each restricted role (edit the expected role constant for the worker
checks); redact any environment identifiers before publication:

```sql
SELECT current_user = session_user AS unchanged_login,
       pg_has_role(current_user, 'echograph_workspace_runtime', 'USAGE') AS expected_group,
       NOT has_database_privilege(current_user, current_database(), 'CREATE') AS no_db_create,
       NOT has_schema_privilege(current_user, 'echograph', 'CREATE') AS no_schema_create;
SELECT rolcanlogin, rolinherit, rolsuper, rolcreatedb, rolcreaterole,
       rolreplication, rolbypassrls
FROM pg_roles WHERE rolname=current_user;
SELECT rolname FROM pg_roles WHERE rolname<>current_user
  AND pg_has_role(current_user, oid, 'MEMBER');
SELECT table_name, privilege_type
FROM information_schema.role_table_grants WHERE table_schema='echograph'
  AND grantee IN (current_user, 'echograph_workspace_runtime');
SELECT table_name, column_name, privilege_type
FROM information_schema.role_column_grants WHERE table_schema='echograph'
  AND grantee IN (current_user, 'echograph_workspace_runtime');
```

Separately audit by schema owner the ownership, ACLs/default ACLs (including
PUBLIC and Supabase anon/authenticated grants), function EXECUTE ACLs,
security-definer search paths, and direct or transitive role memberships. Group
roles intentionally have some server-level table/column privileges: workspace
and membership reads/inserts, recording metadata insertion/scoped columns, and
job operations. Those grants are not database-per-tenant RLS policies. The
trusted API's authorization checks are essential, and role membership alone
does not prove exact least privilege. 005/006/007/008–011 restrict results,
retrieval, deletion, graph, annotations and revocation through scoped functions
or constrained grants. Provider default grants may differ from disposable CI;
explicitly test denied schema/table/column/function access via anon,
authenticated and cross-role logins, and ensure no direct privileged login
escapes the runtime contract. Stop on unexpected grants; do not broaden them
for convenience.

## 4. Verified TLS and isolated database connection

Select the exact project host/certificate from the owner-approved Supabase
dashboard. The direct database endpoint may require IPv6; if the free Render
network cannot reach it, use the shared **session-mode** pooler (port 5432,
dashboard-provided regional hostname and role-qualified project username),
not the transaction-mode pooler or a paid IPv4 add-on. See
[connection options](https://supabase.com/docs/guides/database/connecting-to-postgres)
and [psql TLS instructions](https://supabase.com/docs/guides/database/psql).
Use the restricted login rather than the dashboard's default postgres user.
`DATABASE_URL` must be SQLAlchemy `postgresql+psycopg` with
`sslmode=verify-full` and an independently trusted certificate chain. The readiness factory requires exactly `sslmode=verify-full` and
`sslrootcert` URL options; the CA path must be the system bundle
`/etc/ssl/certs/ca-certificates.crt` or an absolute mounted provider CA under
`/etc/secrets/`. Provision the independently trusted provider-documented CA
through an approved provider secret-file input if the system bundle is not
sufficient. Do not set libpq `PG*` environment variables in this profile.
Never disable hostname verification, accept an unknown CA, use plaintext,
or work around blocked access. Confirm the client connected via verified TLS
and the real effective runtime login through an actual trusted read-only probe;
a string check is not a connectivity or authorization test. Verify pooler
session compatibility and bounded pool/recovery before deployment.
A server-side TLS session probe, where available, is:

```sql
SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid();
```

A pooler can terminate client TLS, so the SQL probe alone may not prove the
client-side transport. Check the actual connection driver verification and the
provider-documented transport. The readiness factory requires both driver TLS
and backend SQL TLS evidence, as well as role and schema checks. If the
endpoint does not satisfy these checks, stop rather than weakening them.

## 5. Build/launch configuration for approved future readiness testing

API: build the Docker image from the repository's `backend/` context, with
`backend/Dockerfile`. Run as non-root, one bounded process, no migrations at
startup. The separate `echograph.hosted_main:create_app_from_env` factory
is the workspace readiness profile. Never point the public service at the
local-analysis factory or configure `ECHO_LOCAL_ANALYSIS` or
`ECHO_LOCAL_STORAGE_ROOT` for hosted operation. Required inputs, using secure
provider env fields for secrets:

| API input | Intended value / protection |
| --- | --- |
| `ECHO_HOSTED_READINESS` | Explicit `1` for readiness profile only |
| `DATABASE_URL` | Server-only restricted API connection URI, verified TLS |
| `SUPABASE_URL` | Exact approved HTTPS project URL |
| `SUPABASE_ANON_KEY` | New `sb_publishable_` key only (legacy anon JWT rejected by this factory); never privileged storage key |
| `FRONTEND_ORIGIN` | Exact chosen HTTPS frontend origin (no path or wildcard) |
| `PORT` | Provider-supplied/validated listener port |

Static React: root/build context `frontend/`, Node 24, `npm ci && npm run build`,
publish `dist/` on the chosen Free static host only following approval.
Public build inputs are precisely `VITE_API_URL`, `VITE_SUPABASE_URL`, and
`VITE_SUPABASE_PUBLISHABLE_KEY` (use the same new publishable key class as
the API; the existing frontend also recognizes legacy anon). These values
are embedded in downloadable JS. No service-role, database, storage or worker
credential belongs in a `VITE_` variable or JS bundle. Set exact API/SPA
origins, verify CORS denied for another origin, Supabase Auth redirect allowlist
and real user-token verification; do not enable broad signup or public data.
Use build/config/health/readiness checks in disposable CI, then in an approved
controlled provider validation. `/health` is process liveness; `/ready` is a
bounded connection, role/schema and TLS readiness recheck with a process-local
budget. Do not configure frequent readiness calls as an artificial keep-alive. A health response alone is not deployment, authenticated
workflow, or provider-connectivity evidence.

## 6. Storage, worker and public release gates remain unmet

Current `HostedObjectTransport` supports bounded verified upload/read and
exact-key deletion confirmation; it rejects collisions and is not a production
recording adapter. It does not provision or audit a bucket, reconcile ambiguous
writes/deletions or enforce global quota. `HostedReadStaging` uses a short-lived bounded verified
temporary file, and `process_next_hosted` binds each read to an exact active
job lease, checks authorization again before decoding and atomically publishes
only a fenced durable result. These components are not wired to the readiness
entry point. No original recording may persist on Render's ephemeral disk.

Before approved audio traffic, configure a **private** bucket in only the
EchoGraph project, restrictive RLS/policies and size/content restrictions for
the actual adapter, and scoped server credentials. Test denied anonymous and
other-tenant reads/writes and revoked access, not just the bucket flag. The
Supabase service-role key bypasses RLS and is not itself a scoped credential;
do not expose or substitute it to make a failing test pass. No public/signed
URL until authorization and revocation behavior is implemented and tested.
See [storage access model](https://supabase.com/docs/guides/storage/buckets/fundamentals).

Migration 012 adds a server-only, durable pre-upload capacity reservation.
It counts live recordings, pending erasures and both unstarted/started
reservations in the same global/workspace allocation limits. It blocks
duplicate digests and key reuse and uses the existing global lock; access is
rechecked under lock. Only the matching current authorized principal and
attempt token can begin once or cancel an unstarted reservation. The begin
transaction must commit before any object request. A lost commit, revocation,
or interrupted started attempt keeps the reservation; there is no automatic
expiry or release based on age or provider absence. The reservation helper and internal ingestion coordinator
remain unwired from HTTP routes. Migration 013 exchanges the exact started
reservation for an immutable recording in one transaction under the global
lock; rechecks current write membership, token, scope, size, digest and
rights attestation. The coordinator requires successful exact-key upload
acknowledgment and bounded private readback matching the validated snapshot
before registration; no user-visible readback. An interrupted write or
ambiguous registration commit must not trigger deletion, blind replay, or
release of capacity. The database cannot independently attest provider
behavior; only this trusted coordinator may call promotion. Never activate
in production until authorized reconciliation, queue recovery, restricted
credential checks and controlled real provider integration complete. No new login is required for
these scoped API-role functions; verify no direct table access and no PUBLIC,
anon/authenticated, analysis-worker or deletion-worker execution.

Migration 014 records a durable quiescence marker only after synchronous
exact-key acknowledgment and readback of identical bytes by the trusted
one-shot coordinator; it never infers completion from age, absence, or
a failed provider call. Recording the fact of completion does not grant
the uploader access and is permitted for the exact ticket even after
revocation. A separate active workspace owner may authorize recovery of
one exact server-held ticket. Under the global lock an unstarted
reservation is removed; a verified-quiescent started reservation is
exchanged for one pending erasure, keeping capacity counted. Promotion
and recovery cannot both consume the reservation. An unmarked started
attempt remains blocked, including after an ambiguous marker commit
unless its durable state actually establishes completion. No public
recovery route, provider deletion, or general ambiguous write recovery is enabled. Never expose keys/tokens or infer physical
erasure from this transition. The separate deletion worker must still
positively confirm the exact provider operation.

Migration 015 adds internal, owner-scoped discovery of up to ten eligible
reservations, ordered deterministically. Only never-started or positively
verified-quiescent reservations appear. The trusted server obtains only the
exact key, attempt token and recovery state; these are never serialized to a
client or logged. Selection is not authorization. An explicit recovery of
one discovered candidate rechecks current owner membership, exact scope,
token and expected state under the allocation lock before using migration
014. In particular a stale unstarted candidate cannot become an erasure
request after a concurrent start or completion. No automatic sweep, expiry,
provider request, public inventory or recovery endpoint is enabled.
Unmarked started attempts still need independently established quiescence;
ambiguous deletion and failed acknowledgment remain separately unresolved.

Complete hosted ingestion (secure HTTP wiring and ambiguous upload
reconciliation), authorized exact-object erasure with durable pending work
and safe acknowledgement, and bounded scheduling/recovery after process
interruption. Migration 007's pending-deletion outbox counts pending bytes
and acks only in the transaction that locks the exact object after storage
deletion. The unwired internal `HostedErasureStorage` adapter sends one
UUID-derived key to the configured private bucket and accepts only a bounded
HTTP 200 response naming exactly that key. This is provider acknowledgment,
not independent evidence of physical byte destruction. An empty response,
missing object, denial, timeout, malformed response or DB commit failure
must not be silently treated as success. A repeated exact-key delete after
an ambiguous outcome can fail closed and leave the oldest pending item and
its quota reservation blocked; do not spin-retry or automatically clear it.
A trusted, independently authorized reconciliation protocol and a tested
recovery/queue policy remain necessary before hosted audio traffic. Verify
the bucket's unversioned deletion semantics and actual response contract
using an owner-approved disposable object; a version delete marker, cache,
backup or inaccessible object is not proof of erasure. Scope the deletion
credential separately to the exact private bucket, with only the required
SELECT/DELETE policies, never a broad service-role bypass. See
[Supabase remove](https://supabase.com/docs/reference/javascript/storage-from-remove)
and [Storage access control](https://supabase.com/docs/guides/storage/security/access-control).
No bulk cleanup based on untrusted listing or ambiguous upload. Lease expiry, revocation,
or deletion must prevent stale worker publication. Enforce overall quota,
max request sizes/duration, concurrency, global temporary-space and cost
bounds; process-local locks alone do not enforce shared limits.

## 7. Rollback and release approvals

On migration failure, don't proceed to the next script; verify what committed
and compare to reviewed schema. Roll back only the failed open transaction.
Existing scripts have no destructive down migrations. Never issue DROP or
truncate on a live database to recover. For a committed incompatibility,
disable affected API traffic, retain durable data/outbox and temporarily pin
the last compatible image if schema compatibility is verified; design a
forward repair and rehearse it on disposable data. Backups and restore
capability must be verified before any real data is admitted; don't assume
paid backup/PITR or provision it. No live restore without separate approval.
If secrets are compromised, revoke/rotate them through the owner-approved
secure provider process. On quota uncertainty, disable/suspend affected service
rather than incur charges. Do not use automatic keep-alives.

Owner action before any cloud mutation: approve the reviewed migration/grant
plan and exact target, verify current combined free limits, approve secure
credential setup/private storage/service creation individually, and supply
permission-cleared recordings for the bounded public demo and held-out
benchmark. Then prove real auth/CORS, isolated upload/ingestion, retrieval,
comparison/versioning, deletion/orphan/lease recovery, cold-start and actual
public smoke tests on the approved service before release. Do not infer
accuracy from synthetic unit tests or report a workspace-only readiness image
as a full demo. See [release acceptance](ACCEPTANCE.md).
