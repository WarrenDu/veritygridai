# VerityGrid AI Implementation Plan

## Phase 1 — Core Verification MVP

1. FastAPI application and versioned REST routes.
2. SQLite-backed organization, agent, tool, policy, decision, approval, execution, and audit models.
3. Determinative policy and verification engine with ALLOW, BLOCK, and REQUIRE_APPROVAL.
4. Enforcement gateway with credential validation, approval binding, idempotency, and fail-closed execution.
5. Synthetic refund environment and downstream execution isolation.
6. Security tests for allow, deny, approval, replay, idempotency, tenant isolation, and audit integrity.
7. Windows setup and API documentation.

## Phase 2 — Developer Infrastructure

The Python SDK, versioned policy management, credential management, approval review, audit retrieval, per-agent history, and verification playground are implemented.

## Phase 3 — Deployment Foundations

PostgreSQL and Alembic migrations, Redis-backed request rate limiting, and tenant-scoped deployment operator identities are implemented.

## Phase 4 — Advanced Policy Enforcement

- **4.0 Baseline verification.** Run the existing backend and SDK suites and smoke-test startup, health, OpenAPI, and the playground.
- **4.1 Organization emergency controls.** Persist pause state and enforce it in advisory verification and the protected gateway. Authorize changes with tenant-scoped admin identities, version-bind approvals, and audit transitions atomically.
- **4.2 Resource-level permissions.** Define validated resource identifiers and enforce resource scope in deterministic policies.
- **4.3 Monthly spending limits.** Add per-agent limits using UTC calendar months. Treat organization-wide shared budgets as a later extension.
- **4.4 Regression testing and documentation.** Verify how pause state, explicit denies, resource scope, budgets, and approvals interact.

Track milestone completion in [TASKS.md](TASKS.md).

## Phase 5 — Task Verification and Evaluation

- Publish a versioned synthetic refund task contract with a validated expected outcome and a gateway execution record reference. Consumers pin the contract ID and version. Changes to the contract requirements get a new version.
- Add deterministic task verification and resolve evidence from tenant-scoped gateway records. Define results for missing, unsuccessful, or conflicting evidence.
- Build an evaluation runner and at least 50 synthetic scenarios. Benchmark false allows, false blocks, approval accuracy, and latency.
- Extend the Python SDK with shadow mode, task verification, and evaluation calls as their backend capabilities land.

## Phase 6 — Operator Dashboard

Build a Next.js dashboard for agents, policies, emergency controls, the approval queue, audit exploration, budgets, and evaluation results.

## Phase 7 — Execution and Audit Reliability

Add independently stored, signed audit checkpoints and verification. Add durable execution intents, downstream idempotency, persistent budget reservations, ambiguous outcome reconciliation, and crash recovery. Continue deployment hardening and observability, including OpenTelemetry.

## Phase 8 — AI Ecosystem Integrations

Build the MCP gateway and OpenAI, Anthropic, local model, and external tool adapters. Enable real side-effecting external tools only after downstream reliability and reconciliation are in place.

## Phase 9 — AWS deployment foundations

Run the existing gateway and dashboard locally with PostgreSQL, Redis, migrations and non-root containers. Keep demo and deployment data separate. Validate the opt-in single-host Terraform module and build pipeline without cloud access. Preserve GHCR publishing and keep the manual OIDC release disabled.

The [deployment guide](infrastructure/README.md) defines the cost boundary and release prerequisites. A funded, independently approved staging exercise must still verify IAM, host bootstrap, backups, restore, rollout, rollback, monitoring and teardown. No AWS deployment has occurred.

## Phase 10 — Product experience and dashboard

The approval queue at `/` uses a reviewer token. The other five pages use an admin token. Each page asks for its own credentials and keeps them in page memory. The access guide links between the two roles. Use the skip link to reach the main content, then use the arrow keys, Home or End within the verification chart. Audit history can filter for shared budget changes.

Run `python dashboard/tests/operator_browser.py` with both `VERITYGRID_DEMO_ADMIN_TOKEN` and `VERITYGRID_DEMO_REVIEWER_TOKEN` set privately for the local demo. The test checks role rejection, focus, disconnect, navigation and audit verification. It simulates the evaluation response and blocks other writes. The dashboard pull-request workflow uses a temporary SQLite database and fresh operator credentials on the runner.

Admins can edit shared limits from the overview. The dashboard supplies the organization control version with both limits and an audit reason. A concurrent budget or pause change returns HTTP 409 and requires a refresh. Existing API clients can omit the version. The separate open-holds list reads ten items at a time and never initiates settlement or replay.

Start with the admin overview at `/overview`. Aggregate verification decisions by UTC date on the server. Keep current actionable approvals distinct from historical approval decisions. Reuse the existing shared budget and execution controls. Never send action parameters or credentials in aggregate results. Navigation keeps the reviewer queue at `/`.

Test each increment with `python -m pytest -q` from `backend` and `npm test` from `dashboard`. For optional end-to-end checks, run `python dashboard/tests/overview_browser.py` from the repository root with Playwright, Chrome, the local demo stack and its admin token in `VERITYGRID_DEMO_ADMIN_TOKEN`. This checks real reads, then intercepts browser responses to test populated charts and refresh failures without writing gateway records.

## Phase 11 — Security and compliance center

The admin page at `/security` reads the organization overview and verifies its stored audit chain on demand. The two reads happen separately. The JSON summary includes the server's control snapshot time and the browser's check completion time. A valid empty chain has zero verified records. Failed verification returns a null count. An unavailable or inconsistent response clears the previous result.

Treat downloads as sensitive, unsigned summaries. The stored chain alone cannot establish whether records were removed from its end. An independently retained signed checkpoint is needed for that comparison. The dashboard makes no compliance determination.

### Configure signed checkpoint verification

Create the checkpoint using the [offline signing instructions](README.md#signed-audit-checkpoints). Keep the private key offline. Give the gateway read-only access to the trusted Ed25519 public key and a copy of the independently retained checkpoint. Protect the public key and minimum sequence independently of the database and the checkpoint publisher.

Set the backend environment variable `VERITYGRID_AUDIT_CHECKPOINTS` to a JSON object keyed by organization ID. Paths must be absolute in the backend's filesystem. For example, a local Compose override could contain the following settings.

```yaml
services:
  backend:
    volumes:
      - /srv/veritygrid/verification:/verification:ro
    environment:
      VERITYGRID_AUDIT_CHECKPOINTS: >-
        {"demo-org":{"public_key":"/verification/public.pem","checkpoint":"/verification/latest.json","minimum_sequence":42}}
```

Replace 42 with the sequence from your independently confirmed checkpoint. Raise the minimum as you accept newer checkpoints. A valid older file at or above this floor can still pass, so the check cannot establish freshness by itself. Keep the mounted directory free of private keys and readable by the gateway user.

The Security Center requests `include_checkpoint=true` on the admin audit verification endpoint. Other callers retain the original response. The gateway checks the full history and signed prefix separately. Records after the signed sequence have no coverage from that signature. A later chain failure can coexist with a verified prefix.

An absent tenant configuration reports `not_configured`. Missing or unreadable files and malformed configuration report `unavailable`. A rejected signature, organization mismatch, sequence below the floor or discrepancy in the stored prefix reports `failed`. Investigate failures before relying on the history. The response omits paths, keys, signatures and audit payloads.

## Phase 12 rollout review

**Decision for the release based on `b7ca318`** — Retain operator-token access. Keep browser sign-in, logout and reviewer administration private. The release gateway does not mount the preview application. The ordinary dashboard cannot complete browser sign-in on its own.

The review covered the private Keycloak rehearsal and a separate local run of the production Compose configuration with disposable PostgreSQL, Redis and synthetic operator identities. The latter used the release images, ran migrations and reached healthy status. The gateway and dashboard returned 404 for all six private routes without redirects or cookies. Each accepted the correct token for the organization overview and review queue and denied missing, wrong-role and other-organization access. Chrome showed the unavailable message and both token links.

The dashboard workflow runs `python backend/tests/provider_rehearsal/release.py` against the ordinary local stack before exercising the isolated preview. To repeat it, use disposable local services on ports 8000 and 3000 with synthetic admin and reviewer tokens for `demo-org`. Supply the two test tokens to the test process as `VERITYGRID_DEMO_ADMIN_TOKEN` and `VERITYGRID_DEMO_REVIEWER_TOKEN`. In production-mode tests, configure only the corresponding hashed operator identities in the gateway. Never supply live credentials to this test.

| Open decision | Evidence still needed for the intended deployment |
| --- | --- |
| Provider and ingress | Record the approved issuer, callback registration, proxy addresses, TLS checks, traffic-based quotas, log redaction across telemetry and signing key rollover. Use the [deployment preflight](#oidc-deployment-preflight). |
| Session lifecycle | Verify cookie transport at the real ingress, idle and absolute expiry, logout, stale callbacks and emergency recovery on every replica. Follow the [incident procedure](#phase-122---emergency-browser-session-recovery). |
| Reviewer administration | Obtain owner acceptance of the decision window, individual host attribution, monitored cleanup and independent identity checks using the [review checklist](#reviewer-onboarding-deployment-review). |

If a later rollout fails, suspend sign-ins and callbacks, restore the token-only release, verify that private routes are unavailable and follow the recovery procedure for any sessions issued. Retain the migrated schema and audit records.

## Phase 12.1 - User identities and organization memberships

Revision 0008 stores a generated local ID and a unique, case-sensitive issuer and subject pair. Accounts start pending until activated. A disable timestamp takes precedence and the current maintenance helper refuses reactivation. Memberships use a composite organization and user primary key, an exact ADMIN or REVIEWER role and an optional disable timestamp. No credentials or sessions are stored. No existing operator or agent grants are imported.

The [offline bootstrap procedure](README.md#initial-human-administrator) is the only new command. The internal require_membership function reads current database columns on each check and returns a namespaced audit actor. The calling code must already have authenticated the local ID. Existing HTTP handlers retain their bearer checks. No public authentication, enrollment, invitation or account administration is enabled.

## Phase 12.2 - Internal server sessions

Revision 0009 introduces operator_sessions. The backend uses Python secrets for independent random session and CSRF values and stores only their SHA-256 digests. Sessions have a 30-minute idle limit and an eight-hour absolute limit. Tenant switches rotate both secrets and preserve the absolute deadline. Logout and account disablement revoke sessions. The audit chain records issuance and revocation without secrets.

The internal API assumes an independently verified issuer and subject. It does not perform authentication. The gateway exposes no cookie login or dashboard session flow. The existing bearer checks still protect the HTTP surface.

## Phase 12.2 - Isolated OpenID Connect adapter

The optional oidc dependency group adds Authlib, joserfc and httpx2. The test extra includes these dependencies. Run `python -m pytest -q tests/test_oidc.py` from backend after installing the test extra. The provider is an in-process HTTP mock with ephemeral RSA keys. Configure only an isolated VERITYGRID_TEST_REDIS_URL to exercise Redis GETDEL.

The provider object takes operator-pinned HTTPS endpoints, an exact issuer, one dashboard origin, client credentials and trusted public keys. Authlib negotiates the authorization code flow with S256 PKCE. The backend validates RS256 ID tokens and resolves pre-provisioned identities. Redis holds a five-minute, single-use transaction bound to a separate random browser cookie. Callback processing consumes the transaction before the token request. The session cookie is Secure, HttpOnly and SameSite=Lax. A separate Secure cookie supplies the CSRF value for the logout header.

The test fixtures create a separate FastAPI application with `browser_preview`. The production gateway has no browser authentication routes. Keep the preview private pending deployment and reviewer workflow reviews.

Use distinct hosts for the dashboard and the provider authorization endpoint. Cookies can cross ports on a single host. Both preflight and provider construction check this boundary. At ingress, validate the incoming authority before rewriting Host and verify the original HTTPS scheme. The rehearsal proxy returns 421 for an unexpected dashboard authority.

The preview disables automatic trailing-slash redirects so a malformed callback cannot redirect with its query intact. Responses prevent caching, framing and MIME sniffing. Only the successful sign-in document uses `Referrer-Policy: same-origin` to preserve the native form's Origin header. Authentication responses and errors use `no-referrer`. Verify these headers at ingress, including on proxy-generated errors, and inspect error logs separately for sensitive values.

## Remaining 12.2 session architecture (review required)

- Prefer [Authlib's Starlette OpenID Connect client](https://docs.authlib.org/en/v1.7.0/oauth2/client/web/starlette.html) for the FastAPI backend. It integrates provider metadata and ID token handling. Use a configured allowlist of issuers and exact redirect URIs. Validate state, nonce, PKCE, signature, issuer, audience and expiration. Resolve only an existing issuer and subject pair. Never link by email or create an account at login.
- [Starlette SessionMiddleware](https://www.starlette.io/middleware/#sessionmiddleware) provides signed, readable cookies. Cookie-only authorization cannot give us immediate server-side revocation. Keep login transaction state and sessions server-side with short lifetimes.
- [FastAPI's pwdlib and PyJWT approach](https://fastapi.tiangolo.com/tutorial/security/oauth2-jwt/) supports local password verification and bearer tokens. It adds password recovery, MFA and token revocation responsibilities. Defer local passwords. No new authentication dependency was installed in 12.1.
- Use an opaque, high-entropy session identifier from an established library. Store only its digest with the user ID, selected organization, issue time, idle and absolute expiry and revocation time in PostgreSQL. Prefer same-origin HTTPS with a host-only Secure, HttpOnly, SameSite=Lax cookie. Use CSRF protection and Origin validation on mutations. Never send provider tokens to dashboard storage.
- Rotate the session on login, tenant switch and privilege change. Revoke it on logout or account disablement. Reject expired, ambiguous or unavailable authentication. Check current membership on every request and again under the existing write lock for protected changes. Do not cache grants in the cookie. Preserve the independent bearer and agent paths.
- Review tenant-binding, identity-provider trust, individual audit attribution and emergency recovery first. Then test a local provider fixture, session theft and fixation, revocation, stale membership and CSRF before exposing login.

## Phase 12.2 - Isolated dashboard sign-in preview

The dashboard at `/sign-in` checks for a same-origin session adapter. Without it, the page offers the existing operator token links. Only the isolated test application mounts the adapter. The read-only view shows unexpired pending approvals for the current organization and active agent totals for administrators. Existing operational pages still require operator tokens.

The session summary includes the remaining lifetime in milliseconds without extending it. The preview hides its summary and asks the server to revalidate at the deadline, when a signed-in tab becomes visible and after a successful logout in another tab. Only a sign-out notification crosses tabs. Browsers without BroadcastChannel still recheck on visibility changes and expiry. A failed logout hides the workspace and provides a session check before retrying. The browser adapter requires the configured HTTPS host, unambiguous scope and cookie values, and one logout proof matching the CSRF cookie and server digest.

Run the built dashboard on loopback port 3000. From `backend` with the test extra, Playwright and Chrome installed, set `VERITYGRID_BROWSER_DASHBOARD_PORT=3000` and run `python -m pytest -q tests/test_oidc.py -k browser_login`. The fixture starts its own HTTPS server with a temporary certificate, redirects between two loopback hostnames and mocks the signed token exchange. Only the test browser ignores certificate errors. The dashboard workflow exercises this path.

## Phase 12.2 - Provider hardening and recovery rehearsal

The isolated router requires a `LoginRateLimiter`. Use a shared Redis instance across replicas. The test fixture allows ten login starts and ten callbacks per peer per minute in separate windows. Set deployment values after evaluating shared networks and distributed traffic. A quota rejection returns 429 and Retry-After. A Redis failure returns 503 and blocks authentication. Session inspection and logout remain independent of the login quota.

### Planned signing key rollover

1. Verify the issuer, client, exact HTTPS endpoints and new public verification key through an independent trusted channel. Require a distinct key ID. The adapter accepts only public RSA keys of at least 2048 bits for RS256.
2. Construct a fresh provider with both public keys and roll it out to every replica before the issuer switches. Exercise a pre-enrolled test identity with the new key. The adapter never fetches keys from token headers.
3. After the issuer stops using the old key and outstanding exchanges and old token lifetimes have elapsed, deploy a new snapshot containing only the new key. Confirm the old key is rejected. An endpoint change invalidates pending exchanges and requires a fresh login.
4. For suspected compromise, suspend sign-in immediately, retire the compromised key on every replica and revoke affected server sessions before reopening. Removing a key alone leaves existing sessions valid. Use the trusted-host procedure below and rehearse it in the target deployment before rollout.

Run `python -m pytest -q tests/test_oidc.py tests/test_rate_limit.py` from backend. The shared quota tests require an isolated VERITYGRID_TEST_REDIS_URL. The Chrome setup above also exercises callback throttling with changing forwarding headers.

### Browser regression with PostgreSQL and Redis

The dashboard workflow runs the same Chrome sign-in test first with SQLite and an in-memory login store, then with disposable PostgreSQL and Redis services. Chrome trusts the temporary loopback certificate key for this run. The test checks scoped recovery while a reviewer is signed in, verifies the recovery ID, confirms cookie removal on refresh and signs in again before testing expiry.

To repeat the combined run, start a built dashboard on loopback. Set `VERITYGRID_BROWSER_DASHBOARD_PORT` to its port, `VERITYGRID_TEST_POSTGRES_URL` to a disposable test database that permits schema creation and `VERITYGRID_BROWSER_REDIS_URL` to a fresh, dedicated Redis database. From backend with the test dependencies, Playwright and Chrome installed, run `python -m pytest -q tests/test_oidc.py::test_browser_login`. The test consumes the loopback callback quota. Reusing a Redis database before the 60-second window ends can affect the result.

The provider is a signed local fixture. Record the private Keycloak and deployment ingress results separately.

## Phase 12.2 - Emergency browser session recovery

Alembic revision `0010` adds one generation counter per recovered organization. Missing rows mean generation zero. The local SQLite initializer advances its independent schema version to 9. Migrate before starting updated workers. Drain older workers first because they do not enforce the generation check. Stop login traffic and expire pending Redis transactions before any downgrade or database restore. Recovery state can be lost on rollback.

1. Suspend new sign-ins and callbacks on every replica during an incident. Confirm the affected issuer and scope, replace compromised credentials or keys and record the responsible operator and incident in the host change log.
2. On the trusted database host, select the intended database using the existing secret environment variable `VERITYGRID_DATABASE_URL`. From backend, preview the scope with `python -m app.session_recovery --organization example` or `python -m app.session_recovery --all-organizations`. The count includes expired records that have never been revoked. Pending login transactions are invalidated even if that count is zero.
3. For one organization run `python -m app.session_recovery --organization example --confirm-revoke org/example`. For a deployment compromise use `python -m app.session_recovery --all-organizations --confirm-revoke all-organizations`. The command acquires the shared write lock, so schedule an appropriate interruption for large deployments. A preview does not reserve its count.
4. Record the recovery ID printed after commit. Before any fresh login or grant, run `python -m app.session_recovery --organization example --verify-recovery ID` or `python -m app.session_recovery --all-organizations --verify-recovery ID` with the same scope and the printed UUID. This command holds the shared write lock while it verifies each stored audit chain, checks for exactly one matching recovery event per organization, compares the target count and login generation, and checks for unrevoked session records. It makes no changes. Older events without a recovery ID require manual review.
5. If verification fails, keep sign-in suspended. Check for intervening sign-ins, tenant switches, grants, organization changes, later recoveries or restored database state. Repeating recovery advances the counter again. The check describes the local database at verification time. It cannot detect a complete rollback to a previously valid snapshot without independent records.
6. Verify that old cookies and pending callbacks fail on every replica. Confirm that the browser clears session and CSRF cookies on the next session check. Test a fresh login with a known account after restoring trust and before resuming traffic. Check that logout invalidates the new session. Keep sign-in suspended if any check fails.

Existing operator bearer tokens, agent credentials, upstream provider sessions and account memberships remain unchanged. Revoke those separately if compromised. A scoped reset allows new logins and authorized tenant switches. Disable the identity when continued access must be denied.

### Gateway launch settings

Use `python -m app.server` from backend or the gateway container's default command. The launcher drops query strings from Uvicorn access records and ignores forwarding headers by default. Direct invocations of Uvicorn bypass these settings. Only set `VERITYGRID_TRUSTED_PROXY_IPS` to a comma-separated list of individual proxy IP addresses after restricting origin access and configuring the proxy to overwrite incoming forwarded headers. Never trust an address shared with arbitrary clients. Verify actual ingress logs, traces and error reporting separately with synthetic markers. No public login router is enabled.

## Phase 12.2 - Private Keycloak rehearsal

The opt-in rehearsal runs the isolated adapter in a temporary Python environment on a Linux VM. Two disposable Keycloak instances import the same synthetic realm and generate independent signing keys. Nginx presents a fixed issuer and dashboard origin. The host runs Nginx, the dashboard, Keycloak and Redis on loopback. SSH carries the traffic between host and VM. Each of the two isolated gateway processes pins the test certificate, checks the issuer and exact endpoint URLs, and loads the realm's RS256 verification keys once. Chrome accepts only the additional temporary certificate key for this drill. Existing deployment databases and identity providers are outside its scope.

### Repeat the drill

Use a trusted single-user Linux test host with Bash, Docker, OpenSSL, curl, Git, Python 3, Chrome and Playwright. The VM needs Python 3.11 or newer with venv, GNU timeout, pip package access, a pinned SSH host key and authorized loopback forwarding in both directions. Use Linux Docker host networking for the loopback Nginx container. Reserve ports 13101, 16379 and 18443 through 18448 on the host, and 13101, 16379, 18443 through 18445 and 18448 on the VM. Use an SSH destination that limits remote forwarding to loopback. Leave other users off these hosts during the run. Use a clean checkout and build the dashboard from the same revision.

Check clock synchronization between the host and guest after booting or restoring a VM. ID token validation uses zero leeway. The VM's dashboard preflight reaches Nginx through reverse forwarding on port 18444. Nginx connects back to two gateway processes on ports 18445 and 18448. This preserves the configured dashboard origin and exercises the proxy response headers during both signing key overlap and retirement.

From the repository root run the following with your test VM alias in place of `demo-vm`. Set `BROWSER_PYTHON` to a Python executable with Playwright installed if it differs from `python3`.

```bash
docker build -t vg-rehearsal-dashboard:local dashboard
DASHBOARD_IMAGE=vg-rehearsal-dashboard:local bash backend/tests/provider_rehearsal/run.sh demo-vm
```

The runner creates a private temporary workspace and realm with random credentials. It migrates a fresh database to head and enrolls the synthetic subject as alpha administrator and beta reviewer. It exchanges phase markers with Chrome through pipes. Avoid shell tracing. No operator-supplied password or production database URL is needed.

SQLite is the default. To run the same drill with PostgreSQL 17, reserve loopback port 15432 on the host and VM and run the following command using the same dashboard build.

```bash
REHEARSAL_DATABASE=postgres DASHBOARD_IMAGE=vg-rehearsal-dashboard:local bash backend/tests/provider_rehearsal/run.sh demo-vm
```

The PostgreSQL container stores data in temporary memory-backed storage and uses `deploy/postgres-init.sql` to create the application role. Only the application password is copied to the VM in a private libpq password file. Both workers connect over SSH forwarding and check that the database user is `veritygrid` without superuser, database creation or role creation privileges. The runner checks the proxy and gateway logs for the application password. Never substitute a deployment database.

A passing run verifies current and pending login invalidation for alpha, continued beta access, fresh authentication, logout, denial of beta administrator access, deployment-wide revocation, both audit chains and callback query suppression. The runner stops temporary services and removes its test directories on exit. After an interrupted SSH connection, check the VM for remaining test processes and temporary files. Never reuse test keys or realm settings.

### Reviewer expiry and cleanup drill

Chrome opens an approval form for the synthetic candidate. The VM moves the stored request timestamp back by the review window while the form stays open. Even with the correct provider subject, submission must return 404. The VM checks that the expired request still exists before cleanup.

The runner stages and ages one additional batch of synthetic requests. The trusted-host monitor must return exit code 3 with 101 expired requests, then 3 with one remaining after the first batch, then 0 with none remaining after the second. Each batch is previewed before removal. The runner stages the original candidate again, checks onboarding preflight and verifies that a mismatched subject fails before the correct subject succeeds.

The final audit check matches each expired request to a staging record, checks the host UID for staging and cleanup, and ties the sole approval to the new request and the signed-in administrator. The synthetic host and browser share a fixture. The drill cannot establish independent human verification, acceptance of the 24-hour window or monitoring of missed scheduled jobs.

### Proxy, expiry and signing key checks

- The fixture seeds one disposable database before starting two independent gateway processes. Each has its own Redis connection. Nginx sends login starts to the first process and callbacks to the second. The test-only `replica` parameter selects between two fixed loopback ports for quota and session checks. Keep this routing confined to the private rehearsal.
- For reviewer disablement, scoped recovery, idle expiry, absolute expiry and deployment-wide recovery, Chrome copies the original cookies into a separate browser context before checking either process. Both processes must independently reject the session and clear the cookies. The proxy log records the upstream address without query strings so the runner can verify routing.
- For administrator and reviewer logout, Chrome keeps the synthetic session cookies in memory before clicking Sign out. The logout response must return 204 and clear the browser cookies. Each gateway then receives a separate copy of the old cookies and must return an expired session with `Cache-Control: no-store` and clear the cookies. Never save cookie values in the review evidence.
- Nginx terminates browser TLS and verifies TLS on the next hop. It overwrites forwarding headers and logs only the peer, method, path and status. Sixteen invalid callbacks from one loopback peer supply different claimed addresses. The gateway must throttle request sixteen and continue to serve Chrome on a different peer. The drill checks both proxy and gateway logs for query markers.
- Chrome checks the session and CSRF cookies for Secure, SameSite, host, path, eight-hour lifetime and expected JavaScript visibility. The VM ages two disposable database rows to simulate the 30-minute idle and eight-hour absolute deadlines without changing host clocks. Chrome must receive a signed-out response and lose both cookies on refresh. Expired rows still count as unrevoked records during the final reset.
- The fixture preloads both public keys from fixed TLS endpoints. After sign-in with the original signer, Nginx switches to the standby. The runner checks its public key and completes another login during overlap. A test-only signal swaps the verifier to the standby key alone. Returning to the original signer must now produce a 401 without a session. The standby must still permit a fresh login. This simulates key rollover using separate disposable instances. It does not exercise an in-place production key manager or a cluster rollout.

Before enabling public sign-in, repeat the checks with the intended issuer, proxy topology, certificate chain, quotas, application replicas and telemetry. The local fixture assumes exclusive loopback access and cannot establish production readiness on its own.

### Private rehearsal result, 2026-12-21 UTC

The run based on `f48f8ea` passed with PostgreSQL 17 and again with SQLite. Both runs exercised the same Keycloak and Chrome flow across two gateway processes. Each verified scoped and deployment-wide recovery, both audit chains, reviewer disablement, shared quotas, expiry and key retirement. PostgreSQL ran on the test host with a temporary data directory. Managed database failover and deployment network behavior remain outside this drill.

The follow-up run based on `ab1b6bc` passed with two gateway processes on one disposable VM. The proxy log confirmed that login starts and callbacks reached different processes. Alternating callback requests across the two processes triggered the shared limit on request 16. Both processes acknowledged key retirement. Scoped and deployment-wide recovery checks found zero unrevoked records in their respective scopes. This covers shared state on one VM. Repeat the checks on the intended deployment with its actual database, replicas and proxy configuration.

The Phase 12 rehearsal based on `88fc7c2` with the ingress preflight changes passed on a disposable Ubuntu VM snapshot using Chrome 159, Keycloak 26.8.3, Nginx, Redis and SQLite. An earlier attempt timed out waiting for the first authenticated session. The successful run followed guest clock synchronization. The timeout alone did not establish its cause.

- The dashboard preflight passed through Nginx with each approved signer and after retirement. Preflight rejected the retired signer. Chrome also confirmed denial of the retired signer's login and successful replacement login.
- The proxy rejected an unexpected authority. The sixteenth callback from the same peer was throttled despite changing forwarding headers. The log checks passed.
- Reviewer approval, disablement, role denial, cookie checks, idle and absolute expiry, fresh login and logout passed. Recovery verification found zero unrevoked sessions for the scoped organization and later for both organizations. Both stored audit chains verified.
- The temporary guest stopped and no rehearsal containers or listeners remained. This run used synthetic accounts and test quotas. Deployment-specific acceptance remains open.

## OIDC deployment preflight

Use a trusted, access-controlled JSON file. The example uses illustrative values. Replace the public modulus and key identifier with independently verified provider values. Do not copy a live discovery response into the trust configuration automatically.

```json
{
  "issuer": "https://identity.example/realms/operators",
  "client_id": "dashboard",
  "origin": "https://console.example",
  "authorization_endpoint": "https://identity.example/realms/operators/protocol/openid-connect/auth",
  "token_endpoint": "https://identity.example/realms/operators/protocol/openid-connect/token",
  "jwks_uri": "https://identity.example/realms/operators/protocol/openid-connect/certs",
  "signing_keys": [
    {"kty": "RSA", "kid": "approved-key-id", "alg": "RS256", "use": "sig", "n": "replace-with-public-modulus", "e": "AQAB"}
  ],
  "trusted_proxy_ips": [],
  "requests_per_window": 15,
  "window_seconds": 60
}
```

1. Review the exact issuer, client registration, HTTPS endpoints, callback at the dashboard origin plus `/auth/callback`, proxy addresses and quotas. Empty proxy lists ignore forwarded headers. The example quota is for testing. Size real limits based on shared networks and actual load. Keep the client secret separate.
2. From backend with the OIDC extra installed, run `python -m app.oidc_preflight review.json`. This performs local validation only. Duplicate fields, unknown settings, private signing keys, invalid quotas and broad proxy trust fail validation.
3. Run `python -m app.oidc_preflight review.json --check-provider` to fetch the issuer's OpenID configuration and configured public key set. Use `--ca-file path/to/ca.pem` only for a separately trusted private CA. Each uncompressed JSON document is limited to 256 KiB. The client rejects redirects and checks exact endpoints, code flow, S256, client secret basic authentication and RS256 support.
4. Check the exit status and review unadvertised pins. Each advertised RS256 signing key must match an approved key ID and public key thumbprint. Additional local pins permit staged rotation but remain trusted until explicitly removed. After planned overlap ends, run `python -m app.oidc_preflight review.json --check-provider --require-exact-pins`. This also fails on any unadvertised local pin. Compare both sets against the approved retirement record, since an old key present in both sets still matches. Verify each gateway loaded the reviewed configuration and rejects the retired signer. The command checks only the file and the provider response.
5. From a test client that reaches the private dashboard through the intended proxy, run `python -m app.oidc_preflight review.json --check-dashboard`. For a private CA, add `--ca-file path/to/ca.pem`. Run the dashboard and provider checks separately if they need different trust bundles. Confirm the configured origin routes through ingress before interpreting the result. A direct connection to an application worker skips the proxy.

The dashboard check sends anonymous HTTPS GET requests to `/sign-in` and `/auth/session`. It requires a nonempty HTML document and a JSON response containing only `{"authenticated":false}`. It checks the preview's cache, framing, content type and referrer protections and rejects redirects, cookies and responses larger than 256 KiB. A gateway that requires an upstream login or sets a load-balancer cookie will fail this strict check. Review the routing and response headers on the approved test network. Keep TLS verification enabled.

This check never starts a login or sends callback data. Record the tested revision, environment, time and result. Use the private browser drill separately for the full sign-in flow, cookie transport, quota enforcement, callback log redaction, key retirement and recovery. Repeat on the intended deployment before enabling public routes.

The private rehearsal provisions its own test-only pins from two direct TLS connections before switching the proxy. Its server and CLI share the same configuration. Successful preflight cannot confirm the registered callback, credential validity, ingress behavior, deployment logging or quota capacity. Keep the deployment review open until those checks and recovery have passed on the intended environment.

## Phase 12.3 - Internal reviewer onboarding

Revision `0011` stores a pending request separately from identities and memberships. The trusted-host staging command requires an active human admin in the target organization with the candidate's exact issuer. One issuer and subject pair can have at most one pending request. The bootstrap command also checks this reservation. Deploy the migration before updated workers, and avoid running older identity maintenance tools during enrollment.

The internal decision function binds the request ID to the organization authorized by the administrator session. Rejection consumes the request. Approval creates a new active identity and one REVIEWER membership, consumes the request and records the human audit actor under one write lock. Approval advances the organization's login generation to force a fresh authorization flow. Other in-flight logins for that organization must restart, while established sessions remain valid.

Disabling a reviewer revokes that user's sessions in the selected organization. It cannot disable an administrator, transfer a membership, promote a user or reactivate a disabled grant. Account-wide disablement remains a separate host operation. Existing identities cannot be enrolled through this first workflow. Review request retention and the authenticated decision interface before rollout.

### Reviewer request lifecycle

The provisional review window is 24 hours from the stored UTC creation time. A request must already have started and still be inside this window at decision time. This uses the existing revision 0011 timestamps. SQLite timestamps without an offset are interpreted as UTC. The deadline applies to previously staged requests without a migration. Future-dated records are excluded from decisions and the queue.

The isolated session summary returns a maximum of five request IDs and UTC deadlines plus a flag for additional rows. It orders by deadline and then request ID. The dashboard renders deadlines in local time. The list is a snapshot at refresh. A decision always performs a fresh eligibility check under the same write lock as the grant. Only the isolated administrator preview can approve or reject a staged request. The same preview supports a separate, confirmed disablement action.

The private router accepts a same-origin POST to `/auth/reviewers/decision` with one CSRF header and a JSON body limited to 4096 bytes. Both decisions require the displayed organization and request ID. Approval also requires the independently obtained subject. The service compares the configured issuer and exact subject with the stored pair before granting access. No client-selected role is accepted. Success returns 204. The dashboard clears the form and rechecks the queue without automatically retrying uncertain decisions. Other open tabs receive a refresh signal without identifiers.

The isolated dashboard sends `POST /auth/reviewers/disable` with the organization, a canonical local user UUID and the explicit decision `disable`. This route uses the same origin, session, CSRF and strict JSON checks with its own rate limit. The server resolves the current reviewer membership and writes its disablement, session revocations and audit event in one transaction. No migration is required. The private Keycloak rehearsal signs in a second synthetic user after approval, obtains the grant ID from the trusted audit record, disables that reviewer and verifies session rejection and denial of a new sign-in.

Cleanup is a separate trusted-host operation. Expiry blocks decisions even when cleanup has not run. Removing expired records releases the issuer and subject reservation. A failure to append any audit event rolls back that batch. Before deployment, agree on retention, monitoring for cleanup failures and how administrators will verify each request independently.

### Reviewer onboarding deployment review

Run `--preflight-issuer` for each organization using the approved provider configuration. Staging repeats the administrator check inside the write transaction. The host accepts an issuer supplied by the operator, so verify it against the browser configuration. A matching administrator record does not establish that the administrator can sign in.

Keep administrator routes private until the deployment owner records the following evidence for each environment. Record the date, responsible operators and evidence references without copying provider subjects or credentials into the review.

| Review item | Evidence to collect |
| --- | --- |
| Decision window | Confirm the proposed 24 hours fits staffed review hours. Check clock synchronization across staging, browser and cleanup hosts. Investigate future timestamps. Verify a synthetic request becomes ineligible at the deadline even before cleanup. |
| Host attribution | Run the check as each staging and cleanup account. Use `--request-outcome REQUEST_ID --include-actors` on synthetic requests to compare each recorded operator with the expected `host_actor` or administrator ID and independent login records. Investigate missing actors. Document how shared UIDs, service accounts or elevated sessions map back to an individual. |
| Cleanup | Name the owner, interval and escalation contact. Rehearse monitoring, preview and audited removal on isolated data. Confirm monitoring detects missed runs and a backlog larger than one batch. Record how long expired identities may remain reserved. |
| Independent verification | Have a separate administrator sign in and check the organization and request ID against the trusted staging record. Obtain the exact issuer and subject from an independently authenticated provider source. Demonstrate that a mismatched subject fails and a matching synthetic approval grants only reviewer access. Check the audit actors and confirm request bodies are absent from logs. |

When using `--cleanup-status --metrics-dir`, pause the status check to test stale snapshot detection. Resume checks and delay cleanup to test overdue age and a backlog larger than one batch. Verify alerts reach the owner and clear after recovery.

Record unresolved exceptions and keep the rollout decision open until the deployment owner has reviewed them. A successful preflight alone cannot establish separation of duties or candidate ownership.

## Phase 12.4 local release boundary

The release based on `d1011e4` retains operator tokens. Browser sign-in, logout, session lookup, callback and reviewer administration stay confined to the isolated preview. Keep cleanup manual on a trusted host with an explicit database and repeated organization confirmation. No release route, scheduled deletion, infrastructure or live financial integration changes in this milestone.

Local Windows validation on 2026-12-21 used disposable data and loopback listeners.

| Check | Result |
| --- | --- |
| Backend and Python SDK | 349 passed. Four Redis checks and one Chrome check skipped in the default run and exercised separately. |
| PostgreSQL 19.0 and Redis 7.4.11 | 142 passed in the gateway, rate limit, identity, reviewer, session and OIDC suites. Eight SQLite-only cases and the separately run browser case skipped. Local PostgreSQL differs from CI's version 17. |
| Dashboard and browser | 25 unit tests and the production build passed. Chrome passed operator and overview checks at desktop and mobile widths. Isolated login passed separately with SQLite and with PostgreSQL plus Redis. |
| Ordinary local release | Both servers returned 404 without cookies or redirects for all six private routes. The overview and queue accepted their respective tokens and denied missing, wrong-role and other-organization access. Chrome showed token fallback. |
| [Reviewer alert rehearsal](deploy/refund-monitor/README.md#reviewer-cleanup-rehearsal) | Prometheus 3.17.0 and Alertmanager 0.35.1 delivered firing and resolved notifications for stale checks, overdue age and multiple batches. The failed write preserved the old snapshot. Explicit cleanup removed 100 then 1 and the audit chain verified. |

This closes the local validation scope. The run used the ordinary local application and dashboard build, a simulated identity provider for private login and a local metrics file served directly to Prometheus. It did not repeat the multi-gateway Keycloak VM or production Compose rehearsals. It cannot verify deployment telemetry, node exporter permissions, independent alert delivery or operator identity.

The deployment owner still needs to review the [three rollout decisions](#phase-12-rollout-review) against the intended environment. Require evidence for provider and ingress configuration, cookie transport and session recovery, and reviewer administration including the 24-hour window, host attribution, cleanup schedule and independent verification. Keep the release token-only until separately authorized. No production readiness claim follows from the local results.

## Phase 13 General-Purpose AI Agent Enforcement

Phase 13.1 starts from `c5344d1` after the Phase 12.4 merge. The initial deliverable is internal contract resolution. Keep the existing refund API and execution path intact. Require a separate authorization and execution boundary review before exposing any new execution route.

| Milestone | Design and acceptance criteria |
| --- | --- |
| 13.1 Registry and contracts | Reuse `RegisteredTool` for tenant enablement. Resolve its exact name and version against immutable server-defined contracts. Require a stable identifier, strict input schema, explicit permissions, side-effect classification and a trusted adapter binding. Deny unknown, inactive, unsupported or ambiguous registrations, invalid inputs and missing tenant or agent grants. Test resolution without invoking an adapter. |
| 13.2 Deterministic policies | Extend the policy engine with tool-specific constraints. Preserve tenant and agent checks, emergency stops, explicit denials, resource scope and mandatory spending controls. Model output and metadata cannot grant permissions or weaken policy. |
| 13.3 Trusted adapters | Bind implementations in server code. Use synthetic fixtures first. Require explicit downstream idempotency and recovery semantics for writes. Reject executable plugins, arbitrary commands, SQL and caller-selected network destinations. |
| 13.4 Approval and audit | Bind tool and contract version, validated parameters, tenant, agent, session, resource and policy to the approval and evidence. Recheck on execution. Maintain idempotency, reservation accounting, reconciliation and audit integrity. |
| 13.5 Simulation | Evaluate identical policy inputs without execution, new approvals, reservations or downstream calls. Test parity and distinguish simulated results from execution evidence. |
| 13.6 SDK and MCP | Extend existing clients with version-aware schemas and error handling. Keep credentials server-configured and preserve refund compatibility. |
| 13.7 Dashboard | Show administrators tenant-scoped registrations, versions, permissions and effects. Require authorization and stale-edit protection for changes. |
| 13.8 Examples | Supply runnable local examples for a read and an approval-gated synthetic write, including denied and retried requests. |
| 13.9 Validation | Test cross-tenant denial, malformed and unsupported requests, policy changes, approval replay, concurrent retries, crash recovery and refund regressions on SQLite and PostgreSQL. |

The current table has one row per organization and tool name. Treat the version column as the selected contract, without creating a second grant store. Keep the task evidence schema in `task_contracts.py` independent of tool input validation. Preserve `issue_refund` semantics in `gateway.py`, `policies.py`, `downstream.py`, the SDK and MCP. A known contract alone never authorizes execution.

### Phase 13 acceptance checks

These checks cover `issue_refund` v1 and `get_order_status` v1. A new contract still needs an explicit evaluator and adapter review.

| Milestone | Behavior to preserve | Regression coverage |
| --- | --- | --- |
| 13.2 | Agent grants and effect-level review cannot override tool denials, shared order restrictions or tool-specific denials. Spending caps apply before review. | [Policy tests](backend/tests/test_policy.py) and [gateway tests](backend/tests/test_refund_gateway.py) cover both contracts, live controls, budgets and retries. |
| 13.3 | Submit, lookup and replay use the original account and operation. If the reservation changes during provider I/O, leave the outcome pending. | [Recovery tests](backend/tests/test_refund_recovery.py) check adapter capabilities. The gateway tests change the account, decision ID and reservation time while the call is in progress. |
| 13.4 | A reviewed refund retains its decision link and spending period. After restoring the original hold, an exact retry can settle it by lookup without another submission or approval. | [Gateway tests](backend/tests/test_refund_gateway.py) check one consumption, reservation and execution for the same decision, along with rollback, concurrency and read approval redaction. |
| 13.6 | Simulation, verification and execution have distinct response shapes. An unexpected simulation response must fail without a retry. | [SDK tests](sdk/python/tests/test_client.py), [MCP tests](sdk/python/tests/test_mcp_gateway.py) and [model adapter tests](sdk/python/tests/test_model_adapters.py) exercise version checks, credential boundaries and error handling. |

From the repository root with backend and SDK test dependencies installed, run the following suites. The [backend workflow](.github/workflows/backend.yml) also runs the gateway and registry tests against PostgreSQL with Redis.

```shell
python -m pytest -q backend/tests/test_policy.py backend/tests/test_tool_registry.py backend/tests/test_refund_gateway.py backend/tests/test_refund_recovery.py backend/tests/test_refund_monitor.py backend/tests/test_sandbox_adapter.py backend/tests/test_stripe_test_refunds.py backend/tests/test_stripe_events.py
python -m pytest -q sdk/python/tests
```

### 13.3 Trusted adapter boundary

The first implementation uses the existing synthetic refund path. The verified contract selects the refund handler. External test adapters must declare that exact contract, their account ID, deduplication lifetime and replay support. Initial submission, lookup and operator replay are distinct operations. Validate the write binding before consuming approval and again after the reservation commits. On return, compare the pending reservation and intent with the original attempt under the write lock before posting a result.

Refund v1 is the only executable write. Keep provider selection in trusted server code. Before introducing another write contract, review how the contract version, account and recovery capabilities will remain bound to outstanding operations across upgrades.

### 13.4 Refund approval and audit

Migration `0012` adds the tool version, side effect and approval reason to approval requests. SQLite startup also upgrades local files to schema version 11. Historical rows keep all three fields null. They remain usable only if the original fingerprint and stored action match the current decision. A partial snapshot fails closed.

The gateway rechecks the tenant, agent, session, tool, parameters (including order), policy and contract before consuming approval. The fingerprint also covers the credential hash and organization control version. Consumption and its audit event commit with the local result or downstream reservation. A pending operation can be reconciled without consuming the approval again.

Follow `approval_id` from request through review and consumption. The request and consumption each reference their own verification decision. Use the consumption `decision_id` to locate the reservation or final `tool_executed` event and its `execution_id`. The corresponding decision rows retain the action details. The approval events omit raw parameters, session IDs, credentials and review comments. This implementation covers refund v1 only.

### 13.5 Active policy simulation

`POST /api/v1/simulate` shares the verification credential scope, rate limit and policy evaluator with `/verify`. It reads current organization controls, registration and policy. The existing administrator preview continues to evaluate proposed rules. Simulation returns the decision, reasons, explanation, policy version and available contract details under `mode=SIMULATION`. It produces no decision ID, audit reference, approval ID or execution evidence.

The dry run stops at policy evaluation. Live spending, holds, adapter checks and idempotency remain execution-time checks. Run `python -m pytest -q tests/test_refund_gateway.py -k simulation` from `backend` to check parity, read-only database access and dispatch isolation.

### 13.6 Python and MCP simulation

The Python client and MCP `simulate_refund` tool accept refund v1. The version is a client expectation. The gateway selects the registered contract. The client checks the returned version and financial side effect before returning a typed `SimulationResult`. A block before contract resolution can omit both values. The client rejects mixed simulation and execution evidence and never retries a failed simulation through another route.

Agent credentials and identity come from the MCP server configuration. Existing verification, shadow and execution calls retain their request formats. Additional tool contracts and version selection for writes remain outside this change.

### 13.7 Tool management dashboard

The administrator page at `/tools` reads registrations for one organization and resolves the exact name and version against the server registry, including disabled registrations. The permission key is the tool name. Agent and resource permissions remain subject to the active policy. An unsupported registration can be disabled and cannot be enabled.

The gateway checks the registration ID, contract version and organization control version under the write lock. A state change advances the same version used by pause and shared budget edits and commits the audit event atomically. All unused approvals for that organization become stale, even after a tool is enabled again. Existing reservations and recorded results remain available for recovery and exact retries. No migration is needed. Creation of registrations, contract replacement and adapter selection remain outside this page.

### 13.8 Local developer examples

The [local examples](README.md#run-the-local-python-examples) route SDK requests through FastAPI's in-process test client. Each script runs in a separate process with a temporary SQLite database, synthetic orders and disposable operator tokens. The read example uses the existing task contract endpoint and simulates two amounts. The write example exercises policy denial, explicit reviewer input, retries and recorded evidence. The approved path requires identical retry results and a single execution event. The rejected path requires zero executions.

Run `python -m pytest -q sdk/python/tests/test_local_examples.py` to exercise the documented entry points, including invalid reviewer input and isolation from inherited deployment settings.

### 13.9 Refund security, concurrency and recovery validation

Run `python -m pytest -q tests/test_refund_gateway.py tests/test_tool_registry.py tests/test_rate_limit.py tests/test_refund_recovery.py` from `backend`. Start with SQLite, then repeat with `VERITYGRID_TEST_POSTGRES_URL` and `VERITYGRID_TEST_REDIS_URL` pointing to dedicated test services. The PostgreSQL fixture creates and removes a schema for each database test. The existing CI jobs exercise the gateway tests on both databases.

| Scenario | Expected behavior |
| --- | --- |
| Unsupported registrations and malformed parameters | Simulation, verification and execution agree on denial. Invalid inputs leave no approval, reservation, durable intent or execution. |
| Two tenants sharing a credential value, order, session and request key | The second tenant cannot consume the first tenant's approval or retrieve its cached result. |
| Policy changes after simulation | A newly published financial denial blocks execution even if the simulation allowed it. |
| Two keys racing to consume one approval | One call succeeds and one receives `INVALID_APPROVAL`. Only one dispatch, completed intent and execution remain. |
| Interruption after a synthetic provider commits | The approval remains consumed and the reservation survives. After disabling the tool and restarting the gateway lifespan, two overlapping lookups settle one execution without a second submission. New work remains blocked. |

The recovery case injects an exception between the synthetic provider commit and local settlement, then reopens the adapter against its persisted ledger. It does not exercise a host failure or a live payment provider.

### Phase 13 follow-up — Order status policy checks

After PR #78, the first extension beyond refunds is `get_order_status` v1. An active tenant registration and an explicit tool grant are required. The strict schema accepts only `order_id`. Existing order scope and explicit denials apply. The policy keeps its required refund spending fields, but the read evaluator uses no amount or spending thresholds. The SDK checks for the `read_only` side effect on resolved order status simulations.

PR #79 introduced policy evaluation only. Preview, simulation and verification can report approval requirements without looking up an order. No tenant receives an automatic grant or schema change.

### Phase 13 follow-up — Synthetic order status adapter

The [read boundary review](THREAT_MODEL.md#synthetic-order-read-boundary) covers ownership, response fields, approval handling, retries and audit redaction. The existing execution endpoint accepts an order status read only with the trusted in-process fixture, an active v1 registration and an explicit policy allow. The default server has no fixture. The [local example](examples/read_order_status.py) installs it in an isolated gateway. There is no production data source or new HTTP route.

The read runs entirely inside one transaction. Current authorization precedes any access to prior results. The version-bound request key identifies a single execution. Ordinary retries recheck the current status and append an `order_status_retried` event linked to the original execution. No refund reservation or spending is created.

Run `python -m pytest -q tests/test_refund_gateway.py -k order_status` from `backend` on SQLite or a dedicated PostgreSQL test database. The tests cover disabled adapters, tenant isolation, stale access, concurrent retries, response filtering and audit rollback.

### Phase 13.6 follow-up — Python and MCP order reads

After PR #80, Python and MCP expose `get_order_status` through the existing execution endpoint. The client accepts only v1. The gateway resolves the registration and binds execution to v1. The execution response omits the contract version, so the client validates the v1 result shape and allowed status values. Every retry calls the gateway again. A block returns reason codes without order data.

Run `python -m pytest -q sdk/python/tests` with the backend and MCP extra installed. The local example checks a real fixture read, retry and denial. MCP tests check discovery, configured identity and a block after a successful read.

### Phase 13.6 follow-up — Model adapter order reads

After PR #81, the host can select `get_order_status` for OpenAI, Anthropic and Ollama. The default selection stays limited to the two refund tools. The adapter checks the same host selection when listing tools and handling each completed call. A read accepts only `order_id` from the model and requires a host-supplied idempotency key. It uses the typed Python client for each attempt, including retries.

Run `python -m pytest -q sdk/python/tests/test_model_adapters.py` to check provider message formats, read-only selection, blocked retries, host-only fields and refund compatibility.

### Phase 13.2 follow-up — Order scope by tool

After PR #82, the optional `tool_order_scopes` policy field lets administrators narrow the shared order scope for each registered tool. The evaluator checks shared and tool-specific denials first, then requires membership in every applicable allow list. Preview, simulation, verification and execution use the same evaluator. Existing policies need no migration.

The [policy example](examples/read_policy.py) previews a permitted read and blocked refund for the same order. Gateway tests cover malformed publications, reads after scope changes and approved refunds blocked by a later restriction.

### Phase 13.4 follow-up — Human review for synthetic order reads

After PR #83, an execute-scoped host can explicitly request review for an order status lookup under a `read_only` approval rule. The existing reviewer endpoints handle approval and rejection. No new database columns or HTTP routes are required. See the [read boundary](THREAT_MODEL.md#synthetic-order-read-boundary) for the single-use rule and [local example](examples/review_order_status.py) for both decisions.

Run `python -m pytest -q tests/test_refund_gateway.py -k "order_status or approval"` from `backend` to check request binding, rejection, expiry, policy and control changes, concurrent consumption, rollback and refund compatibility.

### Phase 13.6 follow-up — Reviewed model calls

After PR #84, `ModelAdapter.handle_reviewed_read()` lets the host request review and resume the original OpenAI, Anthropic or Ollama order call. The existing tool selection and argument checks apply to both steps. Only the host supplies the key and approval ID. The gateway remains responsible for reauthorization and single use. The model tool schema, ordinary `handle()` calls and MCP behavior are unchanged.

Run `python -m pytest -q sdk/python/tests/test_model_adapters.py` to check provider replies, approval privacy, blocked replays, malformed calls and timeout handling.

### Phase 13.6 follow-up — Reviewed order lookups through MCP

After PR #85, the local stdio gateway can enable two tools with `VERITYGRID_MCP_READ_REVIEWS=1`. The first requests review and the second submits a matching lookup for gateway authorization. Both use the configured agent identity. No reviewer token, approval ID or execution ID is part of these tool schemas. See the [MCP workflow](README.md#human-review-through-mcp).

Run `python -m pytest -q sdk/python/tests/test_mcp_gateway.py` with the MCP extra installed to check discovery, private replies, mismatched calls, expiry, eviction and transport errors.

### Phase 13.4 follow-up — Agent refund holds

The agent detail panel uses the organization hold list with an optional `agent_id` filter. The dashboard checks every returned agent ID, including the extra row used to detect another page. Switching agents clears the displayed holds. The organization overview keeps its unfiltered request.

Run `python -m pytest -q tests/test_refund_gateway.py -k refund_holds_filter` from `backend` for mixed-agent pagination, authorization and adapter call counts. Dashboard unit and browser tests cover mismatched responses, agent changes and the organization list.

### Phase 13.4 follow-up — Agent activity in the dashboard

The administrator dashboard loads the selected agent's activity when the panel opens. It requests six records to display five and determine whether older records exist. Switching agents closes the panel. Refreshing, rotating or disabling the agent returns an open panel to the newest activity.

Run `npm test` in `dashboard` for request scope, pagination and response handling. The operator browser checks cover mixed activity, navigation, failed refresh recovery and switching agents. Run `python -m pytest -q tests/test_refund_gateway.py -k agent_activity` in `backend` for authorization and redaction.

### Phase 13.4 follow-up — Agent activity filters

The administrator activity route applies optional `kind` and `tool_name` filters to the selected agent's records before ordering and pagination. The dashboard resets the page on filter changes and rejects responses that contain mismatched records.

Run `python -m pytest -q tests/test_refund_gateway.py -k agent_activity` from `backend` for filter combinations and authorization. Run `npm test` from `dashboard` for filtered requests and validation. The operator browser checks cover tool selection, empty results and credential changes at four widths.

### Phase 13.4 follow-up — Credential expiration monitoring

The [trusted-host credential report](README.md#check-credential-expiration-from-a-trusted-host) counts active agents and credential expiration categories in one read-only query. It distinguishes an empty organization from an unknown one. Optional metrics contain aggregate counts and a check timestamp. Operators choose the schedule and monitoring target.

Run `python -m pytest -q tests/test_credential_report.py tests/test_credentials.py` from `backend`. Tests cover tenant isolation, expiration boundaries, disabled and legacy agents, exit codes and preservation of the last successful metrics file after a failed check.

### Phase 13.4 follow-up — Credential alerts

The optional [credential monitoring rehearsal](deploy/refund-monitor/README.md#credential-expiration-alerts) uses the report from PR #100. Prometheus rule tests cover count changes, stale snapshots, missing metrics and scrape failures. The local drill exercises firing and resolved notifications for all three rules using synthetic grants.

### Phase 13.4 follow-up — Agent credential status

The admin-only credential status endpoint reads the agent and grant in one tenant-scoped query. It excludes credential hashes and returns a UTC snapshot with caching disabled. The dashboard requests a fresh snapshot on selection, rotation, disablement or manual refresh and clears old results if a refresh fails.

Run `python -m pytest -q tests/test_refund_gateway.py -k credential_status` from `backend` for authorization, legacy grants, rotation, expiry and disablement. The operator browser checks cover refresh failures and recovery at desktop and mobile widths.

### Phase 13.4 follow-up — Credential grant history

After PR #97, new registration and rotation audit events include a `grant` snapshot with sorted scopes and UTC expiration. Rotation also captures `previous_grant` before replacing the grant in the same transaction. A null previous grant identifies a legacy credential. Older records omit these fields and remain unchanged. The dashboard reads each event independently of the agent's current status.

Run `python -m pytest -q tests/test_refund_gateway.py -k "credential_audit or credential_status"` from `backend` for repeated rotations, legacy credentials, secret exclusion and chain verification. The operator browser checks cover earlier records and both sides of a rotation.

### Phase 13.5 follow-up — Simulation-only agent credentials

Administrators can issue a `simulate` scope through the existing registration and rotation APIs. A grant containing only this scope permits active policy simulation. Verification still requires `verify` and execution still requires `execute`, including cached retries. Existing `verify` credentials retain simulation access. Both policy checks use the same verification quota. The grant stores scopes in the existing JSON column.

Run `python -m pytest -q tests/test_credentials.py tests/test_refund_gateway.py` from `backend`. Set `VERITYGRID_TEST_REDIS_URL` to a disposable Redis instance to include the shared quota check.

### Phase 13.5 follow-up — Dashboard credential settings

The registration and rotation forms use the gateway credential options from PR #95. Registration retains the gateway defaults. Rotation starts with no access selected and asks the administrator to confirm the agent, scopes and lifetime. The dashboard sends registration options under `credential_options` and rotation options as the request body.

The operator browser checks cover access selection, lifetime bounds, cancellation, confirmation, request bodies and rejected registration at desktop and mobile widths.

### Phase 13.5 follow-up — Credential expiration filters

The administrator agent list accepts an optional credential status filter. The gateway checks tenant and active state, applies the expiration window or missing-grant condition, then pages by agent ID. The dashboard keeps the selected detail panel open when a filter changes or a rotation removes the agent from the list.

Run `python -m pytest -q tests/test_refund_gateway.py -k credential_filters` from `backend` for time boundaries, isolation, disabled agents and pagination. The operator browser checks exercise filtering and selection at four widths.

### Phase 13.6 follow-up — SDK approval queue

Reviewers can use `list_approvals` to read one organization page of requests or select only pending items. The SDK validates order lookup and refund parameters, preserves legacy refund metadata gaps and rejects duplicate IDs and unexpected statuses in pending pages. The [order review example](examples/review_order_status.py) reads the queue before review and checks consumption in the history after the lookup attempt.

Run `python -m pytest -q sdk/python/tests/test_approval_queue.py sdk/python/tests/test_local_examples.py` for pagination, reviewer authorization, invalid responses and the disposable review flow.

### Phase 13.6 follow-up — SDK credential status

The Python SDK reads the configured agent's credential status with a per-call administrator token. It validates scope names, grant presence and expiration against the gateway check time. Disabled agents can retain a grant or have no stored grant. The SDK never retries with the agent key.

Run `python -m pytest -q sdk/python/tests/test_client.py sdk/python/tests/test_local_examples.py` to check response handling and the [read-only gateway example](examples/read_policy.py).

### Phase 13.6 follow-up — SDK refund budgets

Administrators can read agent and organization refund budgets through the existing gateway endpoints. The Python SDK checks monetary values, remaining balances, UTC reset boundaries and policy availability. Each snapshot is independent. The refund example reads both budgets after the approval decision and any retry.

Run `python -m pytest -q sdk/python/tests/test_refund_budgets.py sdk/python/tests/test_local_examples.py` to check budget parsing, operator access and the effect of approved and rejected refunds.

### Phase 13.6 follow-up — SDK agent filters

After PR #102, operators can use `list_agents` to retrieve one page from the configured organization. The SDK checks organization IDs, duplicate IDs, page size and the active state of filtered results. An optional `agent_id` on `credential_status` selects a grant for that request alone. Both methods require an administrator token.

Run `python -m pytest -q sdk/python/tests/test_client.py sdk/python/tests/test_local_examples.py` for pagination, malformed responses and the disposable gateway example.

### Phase 13.6 follow-up — SDK open refund holds

The Python SDK reads open reservations across the organization by default. Operators can pass an explicit `agent_id` to filter before pagination. The SDK rejects duplicate operation IDs and rows outside the requested agent, and returns decimal amounts and UTC timestamps. The [disposable example](examples/read_refund_holds.py) compares organization and agent results and checks that both synthetic reservations remain pending without further adapter calls.

Run `python -m pytest -q sdk/python/tests/test_refund_holds.py sdk/python/tests/test_local_examples.py` to check authorization, pagination, invalid responses and read-only behavior.

### Phase 13.6 follow-up — SDK organization overview

`organization_overview` returns daily decision counts for seven or thirty UTC days, current active agent and pending approval totals, execution pause state and the shared refund budget. The SDK checks that the dates are consecutive and end on the budget snapshot's UTC date. The [refund example](examples/review_refund.py) reads pending approvals before and after human review.

Run `python -m pytest -q sdk/python/tests/test_organization_overview.py sdk/python/tests/test_local_examples.py` to check both windows, malformed responses and the approval flow.

### Phase 13.6 follow-up — SDK tool registry

`organization_tools` reads the administrator snapshot for the configured organization. It preserves disabled and unsupported registrations, rejects duplicate IDs or names and checks permission and side-effect metadata. The [local example](examples/read_tool_registry.py) inspects both demo contracts without executing them.

Run `python -m pytest -q sdk/python/tests/test_tool_registry.py sdk/python/tests/test_local_examples.py` to check the response contract, administrator requests and disposable gateway.

### Phase 13.6 follow-up — SDK agent activity

After PR #104, Python operators can read the same activity as the agent dashboard. The SDK checks the record fields and outcomes for each activity type, normalizes timestamps to UTC and rejects malformed pages. The [refund example](examples/review_refund.py) finds the approval by its original request ID after the reviewer decides.

Run `python -m pytest -q sdk/python/tests/test_agent_activity.py sdk/python/tests/test_local_examples.py` to check pagination, administrator authorization, response validation and both review outcomes against a disposable gateway.

### Phase 13.6 follow-up — SDK agent activity filters

The Python SDK forwards optional `kind` and `tool_name` filters to the activity route from PR #106. Unfiltered requests keep their previous query parameters. The SDK rejects invalid filter values before dispatch and discards a page if any record falls outside the requested filters.

Run `python -m pytest -q sdk/python/tests/test_agent_activity.py sdk/python/tests/test_local_examples.py` for filtered pagination, mismatched responses and both outcomes of the refund approval example.

### Phase 13.6 follow-up — Model policy simulation

Hosts can opt into `simulate_order_status` and `simulate_refund` independently by passing `allowed_tools` to `ModelAdapter`. Both use the existing v1 SDK simulation checks. The model receives the simulation mode, decision and reason codes. A simulation-only selection excludes advisory verification and execution.

Run `python -m pytest -q sdk/python/tests/test_model_adapters.py` for provider schemas, tool selection, private fields and contract mismatch handling.

### Phase 13.6 follow-up — Simulation-only MCP gateway

After PR #93, hosts can set `VERITYGRID_MCP_SIMULATION_ONLY=1` or pass `simulation_only=True` to `create_server`. The server registers the two simulation tools and returns before registering any other tools. Existing gateway credentials, rate limits and policy evaluation still apply.

Run `python -m pytest -q sdk/python/tests/test_mcp_gateway.py` with the MCP extra installed to check stdio discovery, invalid startup settings, direct calls to excluded tools and the two simulation request bodies.

### Phase 13.4 follow-up — Reviewer dashboard for order lookups

After PR #86, the reviewer queue identifies order lookups and refunds by tool contract. Reviewers see the agent, session, policy, expiry and scope of the requested action. Only an exact v1 read contract with the expected approval reason offers **Approve one lookup**. The dashboard uses the existing reviewer endpoints and never performs a lookup. The **Used** label reflects `consumed_at` independently of execution success.

Run `npm test` in `dashboard` for the action summaries. The operator browser checks cover a mixed queue, lookup decisions, comments, consumption and refund compatibility at desktop and mobile widths.

### Phase 13.2 follow-up — Compare draft policy decisions

After PR #87, the dashboard policy editor previews a refund, an order lookup or both against the same draft and order ID. Comparison calls the existing policy preview endpoint once per tool. Only refunds include an amount. Each request resolves the current registration independently. The editor displays both outcomes together after both requests succeed and clears them when inputs change.

Run `npm test` in `dashboard` for request and response handling. The operator browser checks cover changing actions, comparing decisions, clearing stale results and mobile layout.

### Phase 13.2 follow-up — Visual policy builder

After PR #88, the visual controls and advanced JSON editor share a single policy draft. Administrators can change order lookup and refund permissions, read-only and financial restrictions, refund limits and the approval threshold. Agent-specific exceptions and order scopes remain in the JSON editor. The gateway validates the same draft for preview and publication.

Run `npm test` in `dashboard` for permission precedence and preservation of unrelated fields. The operator browser checks exercise both editing modes, stale preview removal and narrow screens.

### Phase 13.2 follow-up — Visual order access controls

After PR #89, administrators can edit the shared order lists and narrow them separately for order lookups and refunds. Removing the last allowed ID preserves an empty list and blocks all orders at that scope. Removing the allow restriction explicitly retains any denials. Preview and publication use the existing policy schema and gateway evaluator.

Run `npm test` in `dashboard` to check list editing and preservation of other policy fields. The operator browser checks exercise both editors, request payloads, empty lists and preview invalidation.

### Phase 13.2 follow-up — Multiple draft policy scenarios

After PR #90, the dashboard supports up to 10 scenarios per preview. Each scenario can test a lookup, a refund or both. The dashboard evaluates one scenario at a time against the same draft through the existing preview route, with up to two requests in flight. Results stay in input order. A failed request stops the run without presenting an incomplete summary. Scenarios stay in the editor and are excluded from published policies.

Run `npm test` in `dashboard` for mixed outcomes, request limits and failure handling. The operator browser checks cover duplication, removal, editing and responsive layouts.

### Phase 13.2 follow-up — Agent-specific permissions

After PR #91, administrators can edit the selected agent's order lookup and refund entries in `agent_allows` and `agent_denies`. The builder shows the combined tool permission before category, order and spending checks. Either explicit denial takes precedence. Changing an entry clears previous preview results and preserves other agents and tools.

Run `npm test` in `dashboard` for all nine permission combinations and conflicting JSON entries. The operator browser checks exercise the combined permission, draft preview payload and removal of a grant on desktop and mobile.

## Phase 14 Production readiness and private beta preparation

Baseline reviewed at `49a8c84` after PR #115. Preserve the modular monolith and its transaction, authorization, audit and idempotency boundaries. Use synthetic data and local services with zero additional spend. Keep browser sign-in and reviewer administration private, retain the token-only gateway and keep live financial execution disabled. Record the commit, environment, test output, skipped checks, owners and unresolved findings for each review. Rehearsal evidence and deployment approvals are separate.

### Milestones and exit criteria

| Milestone | Evidence required |
| --- | --- |
| 14.1 Authentication and readiness | Pass the [local baseline](#authentication-and-readiness-baseline) with no unexplained failures. Require the deployment evidence below before enabling browser routes. |
| 14.2 Sessions and access | Exercise fixation, replay, CSRF, cookie transport, 30-minute idle and 8-hour absolute expiry, cross-tab logout, revocation and emergency recovery on two gateways. Verify zero cross-role or cross-tenant access. Rehearse reviewer staging, independent identity checks, approval, rejection, disablement and expiry. Assign a cleanup owner, schedule and missed-run alert. Resolve all three Phase 12 reviews with the owner. |
| 14.3 Configuration and secrets | Fail startup for missing production dependencies, demo credentials or missing operators. Test docs, playground and CORS exposure against an explicit ingress policy. Rotate each credential class. Scan repository, build context, both images, logs and responses with synthetic markers. Require zero exposed secrets and no unreviewed high or critical findings. Record dependency locks and image digests. |
| 14.4 Performance | Run a repeatable local workload at 10, 50 and 100 agents as capacity permits. Cover verification, simulation, SDK/MCP, approvals, synthetic execution, shared budgets, audit and throttling across tenants. Record hardware, throughput, p50/p95/p99, unexpected errors, CPU, memory, connections, query plans and lock waits. Require zero authorization, accounting or audit violations. Compare single-tenant and multi-tenant contention before changing locks or indexes. |
| 14.5 Observability and recovery | Inventory targets. Exercise low-cardinality latency, traffic, 5xx, dependency, connection, lock, approval, credential, refund and missed-job alerts. Check log redaction and correlation IDs. Agree RPO/RTO before the drill. Time an isolated restore, verify the independent audit checkpoint, recover pending operations and sessions safely, restart and roll back. Record measured loss and downtime against both targets. Require separate evidence of independent notification delivery. |
| 14.6 Staging design | Review protected encrypted, versioned and locked state, IAM, AMI, host bootstrap, mandatory encrypted volume mounts, scoped SSM document and protected release environment. Rehearse missing-disk refusal, verified digest releases for both images, failed migrations, restore and rollback locally. Review cost and teardown assumptions. Keep staging disabled and perform no AWS plan or apply. |
| 14.7 Staging deployment | Blocked. Obtain explicit budget and deployment authority, account, region, spending cap, cost and entitlement review, IAM scope and separate infrastructure plan approval. Verify secrets, storage, network isolation, HTTPS, migrations, release digests, monitoring and rollback. Require approved teardown and final billing review. Alerts and credits do not cap spend. |
| 14.8 Deployment validation | Record local and authorized staging results separately for both roles, tenant isolation, registration, rotation, publication, simulation, approved and rejected actions, reviewed reads, synthetic refunds, concurrent budgets, SDK/MCP, audit, emergency stop, dependency outages, sessions, restore, rollback, alert delivery, log redaction and HTTPS proxy handling. Require every scenario to pass in the target environment. |
| 14.9 Private beta | Scope the pilot to policy simulation. Have a pilot operator complete organization onboarding, credential rotation, SDK/MCP simulation and offboarding from the runbook. Require documented support, feedback, incident, disclosure and retention/deletion procedures, zero unresolved critical findings and an explicit release decision. Separately authorize any read access. |

### Phase 14.5 approval monitoring

The [approval monitoring rehearsal](deploy/refund-monitor/README.md#pending-approval-monitoring) exercised stale and expiring alerts through local Prometheus and Alertmanager, including resolution. Rule tests also simulated a target disappearing while another stayed healthy. Scheduling, deployed target inventory, independent notification delivery and measured recovery remain open.

### Authentication and readiness baseline

The release gateway uses expiring operator tokens with exact tenant and role checks. The isolated OIDC preview already uses pinned RS256 keys, PKCE, state, nonce, Redis transaction consumption, server-side sessions and recovery generations. Preserve the separation between these applications. A successful dependency probe does not establish identity provider availability or authorize any action.

| Local evidence | Still required from the deployment owner |
| --- | --- |
| Offline preflight checks HTTPS endpoints, configured callback origin, distinct browser hosts and public pins. Simulated failures consume state without issuing a session. | Supply the approved issuer, client, endpoints, public keys and exact registered callback. Compare discovery and keys from the intended network. Test denied logins, outage and fresh sign-in with the approved provider. |
| The launcher removes access-log queries and accepts forwarding headers only from listed IPs. | Verify TLS termination, host checks, overwritten forwarding headers and blocked direct access. Trace synthetic codes, state, cookies and tokens through success and failure paths. Require zero matches in ingress, application, tracing and external logs. |
| Redis shares separate start and callback quotas across workers per peer. | Measure shared-network traffic, test distributed attempts and agree ingress-wide limits, alerts and recovery. Per-peer quotas alone cannot bound aggregate attempts. |
| Local tests cover key overlap and retirement, role isolation, revoked access and recovery. | Record replica pin sets before, during and after rotation. Require exact pins after retirement. Revoke sessions separately, suspend upstream access during recovery and verify all replicas and independent audit evidence. |
| Database and configured Redis probes fail closed on error or timeout. | Configure private routing checks and prove traffic drains and returns without restarts. Independently verify migrations, database write permissions, Redis script permissions, backup recovery and production network controls. |

Run from the repository root with the backend test extras installed. Use disposable services for `VERITYGRID_TEST_POSTGRES_URL` and `VERITYGRID_TEST_REDIS_URL`. Run the isolated Chrome fixture separately with a local dashboard and `VERITYGRID_BROWSER_DASHBOARD_PORT`. Do not supply customer credentials.

```shell
python -m pytest -q -rs backend/tests/test_readiness.py backend/tests/test_oidc.py backend/tests/test_oidc_preflight.py backend/tests/test_server.py backend/tests/test_deployment_config.py backend/tests/test_operators.py backend/tests/test_sessions.py backend/tests/test_identities.py backend/tests/test_reviewers.py backend/tests/test_rate_limit.py
```

The release image still uses ranged Python dependencies. The global PostgreSQL advisory write lock and the metrics handler's full tenant decision read are measurement targets for 14.4. Preserve locking until controlled measurements and correctness tests justify a change.

#### Production configuration review (14.3)

The [production gateway configuration](README.md#production-gateway-configuration) removes development-only routes and localhost CORS at application construction. Test it in a fresh interpreter to avoid sharing development settings. Reject query options that could replace validated hosts, credentials, cache database selection or Redis timeouts. Keep the documented TLS options available. SQLAlchemy hides bound values in its diagnostics. Driver messages, SQL literals and external logs still need independent review.

Run `python -m pytest -q backend/tests/test_deployment_config.py backend/tests/test_playground.py backend/tests/test_readiness.py`. Repeat against disposable PostgreSQL and Redis, then check the migrated gateway in production mode. Verify authorized dashboard operations through the intended proxy before deployment. Keep image scanning, dependency locking, secret rotation and ingress approval open.

#### Local evidence from the 14.1 working branch

Windows, Python 3.12, based on `49a8c84`. These suites overlap.

| Environment | Scope and result |
| --- | --- |
| SQLite | Baseline plus gateway and playground tests. 297 passed, five Redis cases skipped and Chrome deselected. |
| Disposable PostgreSQL 19 and Redis on loopback | Baseline plus the gateway rate-limit integration test. 162 passed including the Redis cases and isolated Chrome flow with the local dashboard build. Three SQLite-only cases skipped. CI uses PostgreSQL 17. |
| Local production settings, disposable credentials and migrated database | Stopped Redis, restarted Redis, stopped PostgreSQL and restarted PostgreSQL. Readiness returned 200, 503, 200, 503, 200 in order. Liveness returned 200 throughout. The gateway stayed running. |

No deployment provider configuration was supplied. These tests used a simulated identity provider and native local services. They do not verify the container network, an approved ingress, production key custody or external log handling.

### Phase 14.2 session and administrator access review

The initial review reproduced two cases where a sign-in begun before access was granted could finish after the grant. Administrator bootstrap and account activation now use the same pending-login invalidation as reviewer approval. The existing transaction lock orders each grant against session issuance. A failed grant rolls back the counter. No new session store, migration or browser route is required.

The local OIDC tests exercise callback replay across two preview applications, remote logout, emergency recovery, expired-cookie clearing and fresh login after a grant. Session tests cover hashed credentials, rotation, origin and CSRF validation, exact idle and absolute deadlines and current tenant membership. The simulated provider and shared test store cannot establish production proxy or replica behavior.

Before exposing any routes, record evidence for each open Phase 12 decision.

1. Confirm the exact issuer, callback and proxy addresses, test query suppression at each hop, size quotas and verify rotation and retirement across replicas.
2. Rehearse cookie transport, session rotation, cross-tab logout, idle and absolute expiry and emergency revocation through the deployed HTTPS ingress. Verify recovery receipts before granting new access. Preserve the token-only fallback.
3. Assign a staging operator and a separate administrator to verify the exact issuer and subject using independent records. Confirm host attribution, the 24-hour review window and per-organization cleanup. Proposed targets are a one-minute status check, a five-minute stale alert and cleanup every 15 minutes. Verify missed-run and backlog alerts before approval. No schedule is installed by this change.

### Phase 14.4 local performance baseline

Measured on Windows 11, Intel Core i7-13700F, 24 logical processors, Python 3.12, starting from `e72ffcc`. See the [commands](README.md#local-gateway-load-baseline). HTTPX used the in-process ASGI transport with SQLite, no network, no Redis and no downstream adapter. Setup and database seeding were excluded. Short runs and process CPU time include the local client. Percentiles use nearest rank. These results cannot predict deployment capacity.

**Metrics.** Seeded two tenants with 10,000 decisions each. One authorized tenant read warmed the gateway and captured the SQLite plan. Timed 20 sequential reads, then measured peak traced Python allocations during a separate request. Both plans searched the existing organization index. No cache or index change was needed.

| Implementation | p50 ms | p95 ms | p99 ms | Peak traced bytes |
| --- | ---: | ---: | ---: | ---: |
| Load all matching ORM objects | 93.48 | 117.70 | 119.23 | 21,384,950 |
| Database counts and latency sum | 4.20 | 4.55 | 4.86 | 51,713 |

**Gateway bursts.** Each agent sent one request. Two tenants split the agents evenly, one allowing the refund and one explicitly denying it. Synthetic agents shared one bcrypt credential per tenant. Checks cover each expected decision, decision IDs, per-tenant decision counts and verified audit chain lengths. Simulation must leave no records.

The original 50-agent verification burst returned 21 HTTP 500 responses. A repeat identified 21 SQLite busy errors. The original 100-agent simulation burst returned 60 HTTP 500 responses. The precise exception for that simulation run was not captured. Verification at 100 was deferred until after the fixes. Both endpoints now acquire and release their sessions in the same worker. SQLite verification queues behind one per-process writer slot before taking a worker or connection. The transaction still covers authentication, policy and audit. This queue does not coordinate other processes or other write routes.

| Endpoint | Agents | Requests/s | p50 ms | p95 ms | p99 ms | Process CPU seconds | Errors |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| simulate | 10 | 41.52 | 197.17 | 227.59 | 227.59 | 1.828 | 0 |
| simulate | 50 | 61.79 | 422.10 | 748.16 | 751.08 | 9.078 | 0 |
| simulate | 100 | 70.79 | 977.55 | 1314.99 | 1328.65 | 18.453 | 0 |
| verify | 10 | 5.45 | 902.71 | 1795.65 | 1795.65 | 1.750 | 0 |
| verify | 50 | 5.58 | 4435.68 | 8545.57 | 8899.81 | 8.703 | 0 |
| verify | 100 | 5.57 | 8938.14 | 16939.07 | 17668.92 | 17.438 | 0 |

**PostgreSQL contention.** In a disposable PostgreSQL 19 database, hold a gateway write transaction after updating organization A. In another connection, lock organization B's control row with `FOR UPDATE NOWAIT` and release it. That succeeded. A separate call to `lock_writes` with a 500 ms local lock timeout failed after 510.9 ms with SQLSTATE 55P03. Updating B succeeded after A committed. This demonstrates cross-tenant serialization under a deliberately held transaction. It does not measure its frequency during ordinary traffic.

Keep the PostgreSQL lock intact. Measure queue times, pool utilization, memory, Redis quotas and sustained throughput on the intended PostgreSQL version. Exercise approval consumption, budget contention, execution, retries, SDK and MCP before choosing a concurrency strategy. The high SQLite verification latency remains an open limitation.
