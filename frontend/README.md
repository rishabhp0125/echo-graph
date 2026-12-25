# EchoGraph browser workspace foundation

This initial application signs users into an existing verified Supabase Auth
account, lists server-authorized workspaces, and creates a private workspace.
It is not a complete recording library, sign-up/invitation UI or public demo.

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

This AI-assisted slice implements the browser portion of EG-01. It does not
establish production registration, token renewal, account recovery, complete
collaboration or live deployment.
