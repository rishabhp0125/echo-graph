# EchoGraph browser workspace — local development

This initial application signs users into an existing verified Supabase Auth
account, lists server-authorized workspaces, and creates a private workspace.
The browser also contains a private WAV library, analysis status, whole-recording and passage retrieval, manual version history, and a limited numerical comparison panel. These require the explicitly configured restricted backend profile; this is not a complete recording library, sign-up/invitation UI or public demo.

## Local build

Use Node 24 and run `npm ci`, `npm test`, and `npm run build` in this
directory. Configure these three **public build-time** values in your local
environment or the static hosting provider's build configuration:

- `VITE_API_URL`: backend origin, e.g. `http://localhost:8000` for local dev;
  HTTPS required for non-loopback hosts.
- `VITE_SUPABASE_URL`: HTTPS Supabase project origin (not an Auth URL path).
- `VITE_SUPABASE_PUBLISHABLE_KEY`: public publishable key or legacy anon key.
  Never use a secret key, service-role key, database connection string or other
  private credential. All values embedded by Vite are public. A build with
  no configuration is suitable for CI; loading it displays a configuration
  error rather than sending any requests.

Run `npm run dev`, then open the reported localhost origin. The backend must
allow the exact browser origin (local default `http://localhost:5173`, plus
only the actual production frontend origin when authorized) for GET and POST
with Authorization and Content-Type headers in CORS. No credentialed cookies
or wildcard origins are needed. Use a verified account in an authorized
project; the tests do not create a provider account, access real workspaces,
or contact Supabase or the backend.

Session/access tokens remain in memory only. Reloads and expiry require a new
login; refresh tokens are discarded. Sign-out removes local private state
immediately and requests provider logout for this session. Supabase JWTs may
remain valid until expiry even after logout; the server independently verifies
each request and must enforce authoritative membership. This app does not
store private content in localStorage/sessionStorage or print provider errors.
Future deployment requires restrictive Content Security Policy and transport
headers, provider integration tests, server-side quotas/limits and verification
of the actual free hosting configuration.

## Local walkthrough (not an acceptance result)

Read the root README's restricted local analysis instructions before trying this
flow. Use only authorized recordings outside the repository and never put
credentials in browser build inputs, Git, issue comments or logs.

1. Sign in with an existing authorized account and select/create a private
   workspace. Upload a permission-cleared PCM WAV within the media limits.
2. Select an uploaded recording in **Recording analysis**, request analysis,
   then run the separately configured one-job local worker. Use **Check analysis
   status** to verify the outcome; the browser does not launch or poll a worker.
3. Index successfully analyzed recordings explicitly in **Find similar
   recordings**. Select a recording and a numeric component and search. This is
   a limited whole-recording candidate baseline, not humming/passage retrieval
   or calibrated musical similarity.
4. In **Find similar recordings**, index each analyzed candidate with **Index
   selected recording**. Select the source recording and choose **Search for
   passages**. Results show source and candidate time ranges in seconds from
   each recording's start. Up to five results are ranked from at most ten
   indexed acoustic candidates. Abstained alignments are omitted. The sparse
   absolute-pitch heuristic can miss transposed passages and does not provide
   calibrated confidence. Insufficient evidence or no comparable passages can
   produce an empty result.
5. In **Manual version history**, load projects, create a project and idea,
   add recordings as versions, then select explicit parent and child versions
   and create a manual link. The server checks scope and cycles; the browser
   refreshes authoritative data rather than assuming a write succeeded. The version
   graph displays the manual parent-to-child structure, including branches and
   merges of references; the node and link lists remain the accessible exact
   fallback. Placement represents dependency depth, not recording chronology,
   musical similarity or automatic audio merging. Suggested relations and their
   confirmation workflow are not yet available.
6. In the selected idea, load annotations for a version. Add a timestamped note or named milestone; append a revision to a current entry to preserve the original. Review the history after each confirmed save. This does not alter audio; viewers cannot add revisions.
7. Load the current preferred take for the selected idea, choose one of its existing versions and save explicitly (or clear it). Changing the marker does not alter the graph, annotations or audio. The server checks current owner/editor authorization; reload for other members' changes.
7. With two analyzed recordings, select source and candidate in **Compare two
   recordings**. Observe the returned numerical spans, observation coverage and
   pitch error, or an honest abstention. Neither result establishes a complete
   musical diff, influence, or calibrated confidence.

Refresh the library or sign out to clear in-memory panel data. If a write
outcome is ambiguous, refresh instead of blindly repeating it. Do not expose
the restricted local API through a public proxy.

These AI-assisted browser slices do not establish actual provider integration,
a successfully completed fresh-session workflow, production registration,
playback, account recovery, collaboration, hosted storage or live deployment.
Permission-cleared evaluation and public demo acceptance remain outstanding.
