# Security controls and verification

The dashboard intentionally exposes public, read-only race data. No user account,
payment, upload, or browser credential flow is implemented. This document records
what the repository enforces; it is not a penetration-test certificate.

## Fixed quota bypass and bounded work

The old limiter evicted a live client when its bounded table filled. Creating
other client identities could therefore reset an exhausted quota. Entries now
expire by their original window, active entries are never evicted, and new clients
are refused when the table is full. A regression test reproduces that attack.

- `API_REQUESTS_PER_MINUTE` defaults to 120 per client per process.
- `API_MAX_CONCURRENT_REQUESTS` defaults to 16. Excess database work receives 503
  immediately with `Retry-After`, rather than building an unbounded wait queue.
- Function-scoped database dependencies close before response bytes are sent;
  slow clients cannot keep those sessions checked out while receiving JSON.
- `/health` is cheap liveness with no database access. `/ready` checks the database
  under the normal rate/concurrency controls. Render uses `/ready`.
- Pool waits and SQLite lock waits are capped at 5 seconds. PostgreSQL connections
  use a 10-second connect timeout and session defaults of 10 seconds for statements,
  5 seconds for locks, and 30 seconds idle in a transaction. Large administrative
  migrations may need a separately configured administrative connection.
- Uvicorn deployment commands additionally cap concurrent connections at 64,
  backlog at 128, and idle keep-alive at 5 seconds. Server identification is disabled.

These are process-local limits. Deploy an edge/shared rate limit for multiple
workers and volumetric attacks. A saturated client table deliberately refuses new
identities until entries expire. Never set `FORWARDED_ALLOW_IPS=*` on a directly
reachable server: trust only the real reverse-proxy IPs so forged forwarding
headers cannot choose the rate-limit identity.

## Host, origin and transport restrictions

`ALLOWED_HOSTS` names the API hostnames (comma separated, no scheme or port).
Production fails closed if neither it nor Render's `RENDER_EXTERNAL_HOSTNAME` is
available. `*` is rejected. Add custom domains explicitly. Compose supplies local
hosts, and development also permits `testserver` for tests.

Production CORS allows only `FRONTEND_URL`, if provided. It no longer implicitly
allows localhost. The URL must be an exact HTTP(S) origin; public production
origins require HTTPS. Compose explicitly allows its loopback frontend. Requests
remain public; CORS and host validation are not authentication.
Interactive API documentation and OpenAPI are available in development only.

Production PostgreSQL connections default to `sslmode=require` and reject
`disable`, `allow` or `prefer`. This guarantees encryption, **not server identity
verification**. For external production databases, configure `sslmode=verify-full`
and the provider's CA with `sslrootcert`; provision the CA as a runtime file.
Certificate/role configuration on the live host has not been verified here.

The database user available to the public API should have SELECT-only access,
including `schema_migrations`. The ingestion/migration job needs its own write
role. The current free Render startup command runs migrations using `DATABASE_URL`,
so it still needs write privileges. To use a read-only API role, run migrations in
a separate release/job step and start uvicorn with the read-only database URL.
No live database users or permissions were changed by this patch.

## Browser policy

`frontend/proxy.ts` generates a random 128-bit nonce on each document request,
overwrites any client-supplied nonce/policy headers, forwards that policy to Next.js
and sends it on the response. Framework and inline Flight scripts receive the
nonce during rendering. Production script policy has neither `unsafe-inline` nor
`unsafe-eval`; connections are restricted to the application and configured API.
Objects, framing, base URL injection and form submissions are blocked.

Inline **styles** remain allowed for React team colours and Recharts sizing.
This does not permit inline JavaScript. Development permits eval and WebSockets
for Next.js debugging/HMR; those exceptions are absent in production.

Nonce-bearing HTML renders per request and is private/no-store. It can no longer
be served as static shared/CDN-cached HTML. Preserve that behavior at a reverse
proxy; caching HTML with a reused nonce would undermine the policy. Static JS,
CSS and font assets keep their normal caching. HTTPS document responses also set
HSTS for this hostname. Public production API URLs must use HTTPS; loopback HTTP
is supported for local testing.

## Build and workflow protections

- Runtime images run as non-root users. Application code remains root-owned;
  only cache/data directories are writable by the service users.
- Backend image copies Python source and migrations explicitly, excluding tests
  and unrelated backend files. Docker ignores local databases, environment files,
  PEM files and credential directories.
- Compose uses read-only root filesystems, drops capabilities, prohibits privilege
  escalation and limits processes. Writes are limited to data/cache volumes and a
  small temporary filesystem.
- External GitHub Actions use full commit SHA pins, verified against official
  release refs. Checkout does not retain Git credentials. Workflows use read-only
  GitHub token permissions and ephemeral hosted runners.
- CI audits npm and the full hashed Python runtime lockfile on pushes, PRs and a
  weekly schedule. Dependency inputs/locks are unchanged by this hardening pass.

## Checks performed

Regression tests exercise quota churn, concurrency rejection/recovery, handler
failures, early DB cleanup, invalid hosts/preflight methods, production TLS/origin
configuration, nonce replacement, unique nonces, and production CSP directives.
A local production HTTP smoke check used an isolated database: all 13 returned
script tags carried the policy nonce, nonces differed on consecutive responses,
JS assets returned 200, and CORS/host rejection worked. Browser UI access was
unavailable, so visual hydration/chart behavior was not checked in a real browser.
The full Python and npm audits reported no known advisories on 2026-11-10.

Docker image/OS scanning, a live PostgreSQL check and live edge/proxy behavior
remain unverified locally because no Docker/PostgreSQL service is running.
The PostgreSQL CI test checks the configured session deadlines as well as ingestion.

## References

- [Next.js nonce-based CSP and rendering requirements](https://nextjs.org/docs/app/guides/content-security-policy)
- [FastAPI function-scoped dependency cleanup](https://fastapi.tiangolo.com/tutorial/dependencies/dependencies-with-yield/#early-exit-and-scope)
- [GitHub Actions secure-use guidance](https://docs.github.com/en/actions/reference/security/secure-use)
- [PostgreSQL connection/session defaults](https://www.postgresql.org/docs/16/runtime-config-client.html)
