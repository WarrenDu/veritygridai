# Tasks

- [x] Create threat model before security implementation
- [x] Implement database and Pydantic schemas
- [x] Implement deterministic policy engine
- [x] Implement verification engine
- [x] Implement approval-bound enforcement gateway
- [x] Implement synthetic refund tool
- [x] Add audit hash chaining
- [x] Add automated security tests
- [x] Run tests and document results
- [x] Add README and Windows setup

## Phase 2 milestones

- [x] Add Python SDK for protected execution and advisory verification.
- [x] Add versioned policy publication and preview, credential rotation and disablement, approval review and rejection, and paginated audit retrieval.
- [x] Verify management changes with unit tests and API integration tests.
- [x] Add paginated per-agent activity history.
- [x] Build the dedicated verification playground UI.

## Phase 3 milestones

- [x] Add PostgreSQL support, an initial Alembic migration, and PostgreSQL CI coverage for the refund gateway.
- [x] Add Redis-backed rate limiting for authenticated verification and execution requests.
- [x] Add deployment-configured operator identities with tenant and role scoping, expiration, and audit attribution.

## Phase 4 — Advanced Policy Enforcement

- [x] 4.0 Baseline verification at `0457129` with backend and SDK tests and startup smoke checks.
- [x] 4.1 Organization emergency controls with admin authorization, serialized enforcement, version-bound approvals, and atomic audit logging.
- [x] 4.2 Resource-level permissions using validated order identifiers.
- [x] 4.3 Per-agent monthly spending limits by UTC calendar month.
- [x] Enforce shared daily and monthly refund budgets across all agents in an organization.
- [x] 4.4 Combined policy precedence, regression testing, and documentation. Full backend and SDK runs passed on SQLite (72 passed, 2 skipped) and PostgreSQL 17 (71 passed, 3 skipped). Both runs skipped the Redis integration tests, and PostgreSQL also skipped the SQLite-only startup test.

## Phase 5 — Task Verification and Evaluation

- [x] Publish the versioned synthetic refund task contract and its evidence reference schema.
- [x] Add deterministic synthetic refund task verification and tenant-scoped evidence validation.
- [x] Build the synthetic refund evaluation runner with an 11-scenario starter dataset.
- [x] Expand the evaluation dataset to 50 synthetic scenarios.
- [x] Benchmark false allows, false blocks, approval accuracy, and policy engine latency across 22 synthetic policy scenarios.
- [x] Extend the Python SDK with shadow mode, task verification, and evaluation calls.

## Phase 6 — Operator Dashboard

- [x] Build the Next.js approval queue for listing, inspecting, approving, and rejecting refund requests.
- [x] Add agent registration, credential rotation, disable controls, and policy history, preview, and publication to the dashboard.
- [x] Add organization-wide emergency pause and resume to the dashboard.
- [x] Add paginated audit history, event filtering, record details, and stored-chain verification to the dashboard.
- [x] Show per-agent daily and monthly refund spending, policy limits, and UTC reset times in the dashboard.
- [x] Run the synthetic refund evaluation and inspect scenario results in the dashboard.

## Phase 7 — Execution and Audit Reliability

- [x] Add independently stored, signed audit checkpoints and checkpoint verification.
- [x] Commit durable execution intents before synthetic dispatch and preserve exact retries across rollback or restart.
- [x] Reserve budget before downstream submission and reconcile ambiguous refund outcomes by stable operation ID on exact retries.
- [x] Add operator recovery for unresolved downstream holds, including crashes before initial submission.

## Phase 8 — AI Ecosystem Integrations

- [x] Build a local MCP gateway for synthetic refund verification and protected execution.
- [x] Build tool adapters for OpenAI Responses, Anthropic Messages, and local Ollama Chat models.
- [x] Add an external HTTP refund sandbox with a durable ledger, idempotent submission, and outcome lookup.
- [x] Add a Stripe test-mode refund adapter, offline gateway recovery tests, and an opt-in one-cent idempotency check.
- [x] Persist provider receipt IDs and reconcile posted refunds with atomic audit and spending corrections.
- [x] Simulate stale holds and delayed failures offline and add read-only Stripe checks for older refunds and delayed failures.
- [x] Authenticate Stripe test refund events, deduplicate deliveries, and verify the original receipt before correcting spending.
- [x] Monitor unresolved demo holds and signed events with bounded lookup batches, persistent retry delays, and age-based operator review.
- [x] Run the provider check against a dedicated Stripe sandbox and record the outcome.
  - Passed on 2026-12-19 at 00:04:21 UTC. Two identical one-cent refund submissions on a $1.00 test Visa payment returned the same refund ID. Stripe listed one matching refund and reported $0.01 refunded on the charge. Receipt details remain in the private sandbox record.
- [x] Confirm signed failure delivery and lookup after 24 hours in Stripe's sandbox.
  - Signed delivery passed on 2026-12-19 at 00:12:27 UTC. The 5126 one-cent refund initially succeeded, then the receiver verified a signed `refund.failed` event. A fresh lookup of the matching Stripe receipt confirmed failure (`PROBE_CONFIRMED`).
  - The read-only 4242 lookup passed on 2026-12-20 at 17:19:43 UTC. The original one-cent refund matched the saved receipt and creation time more than 24 hours after issuance (`aged_lookup`).
- [x] Report provider-specific review actions and document escalation for unresolved operations and signed events.
- [x] Add an optional systemd timer, aggregate demo metrics and Prometheus alerts for missed checks and overdue refunds.
- [x] Verify local firing and recovery notifications for both refund alerts through node exporter, Prometheus, Alertmanager and a loopback webhook.
- [x] Deploy supervised monitoring and verify alert delivery and recovery before enabling real payments.
  - On 2026-12-19 UTC the Ubuntu demo VM recorded overdue review at 00:34:07 and a stale worker at 00:41:07. A failed database read returned exit code 1 without refreshing the heartbeat. Restarting the timer cleared both alerts at 00:41:17–18. All four notifications survived a guest reboot.
  - This covers the [synthetic demo and its private inbox](deploy/refund-monitor/README.md). Live payments remain disabled. Independent outage detection and off-host notifications are still needed before real payments.

## Phase 9 — AWS deployment foundations

- [x] Build and smoke-test non-root backend and dashboard images with private PostgreSQL and Redis, persistent volumes and a migration gate.
- [x] Validate deployment identities and isolate demo credentials. Exercise both Compose configurations locally.
- [x] Format and validate disabled-by-default staging Terraform with backend initialization disabled.
- [x] Prepare manual CI checks, image scanning and a disabled OIDC release job. Preserve GHCR publishing.
- [x] Document architecture, pricing assumptions, zero-cost boundaries and cleanup.
- [ ] After budget approval, review state protection, AMI, IAM, SSM release document, image provenance, backups and external alerting.
- [ ] Only after explicit authorization, deploy and verify AWS staging, restore, rollback, teardown and final billing.

## Phase 10 — Product experience and dashboard

- [x] Add responsive operator navigation and a tenant-scoped overview at `/overview` without changing the reviewer queue URL.
- [x] Show 7- and 30-day UTC verification counts, current approval backlog, active agents, pause state and shared refund budget usage.
- [x] Exercise tenant isolation, role checks, expired approvals, date windows, refresh failures and desktop/mobile browser flows.
- [x] Let admins review and edit shared daily and monthly limits with a required reason and stale-edit protection.
- [x] List open refund holds by age with read-only pagination and independent refresh.
- [x] Guide reviewers and admins through sign-in, catch common credential mistakes locally and add keyboard navigation for the activity chart.
- [x] Test navigation across all six operator pages, role isolation, disconnect, audit filtering and keyboard focus at desktop and mobile sizes.
- [x] Add dashboard unit, build and browser checks for pull requests that touch the dashboard or backend.

## Phase 11 — Security and compliance center

- [x] Show tenant administrators the stored audit verification result, verified record count, execution status and shared limits at `/security`.
- [x] Distinguish empty history, failed verification and unavailable checks. Clear results and downloads on failed refresh.
- [x] Export a read-only JSON summary without credentials or raw audit records. Test role restrictions, downloads and mobile layouts.
- [x] Compare stored history against an operator-configured signed checkpoint and report the verified sequence separately. Independent storage must be configured per deployment.

## Phase 12 — Human operator access

- [x] 12.1 Add pending, active and disabled human identities and one constrained role per organization and user.
- [x] 12.1 Add offline first-admin provisioning, membership authorization, migration and security regression tests.
- [x] 12.1 Document the proposed session design and existing token boundaries.
- [x] 12.2 Add internal server-side sessions with tenant binding, idle and absolute expiry, rotation, revocation and mutation checks.
- [x] 12.2 Exercise a fixed-provider OpenID Connect flow with a local signed fixture, one-time Redis transactions, state, nonce, PKCE and callback validation.
- [x] 12.2 Test secure cookie issuance and CSRF-protected logout on an isolated test application.
- [x] 12.2 Exercise a read-only dashboard sign-in preview, role-scoped counts, logout and account disablement in desktop and mobile Chrome layouts with a loopback provider.
- [x] 12.2 Validate provider configuration, bind transactions to endpoints and test pinned signing key overlap and retirement.
- [x] 12.2 Require separate login and callback quotas in the isolated adapter. Test shared Redis limits, outages and spoofed forwarding headers.
- [x] 12.2 Add trusted-host emergency session revocation and invalidate in-flight logins by organization or deployment. Test recovery rollback and fresh sign-in.
- [x] 12.2 Strip gateway access-log query strings and restrict optional proxy trust to explicit IP addresses in the container launcher.
- [x] 12.2 Exercise real Keycloak authorization codes, role denial, scoped and deployment-wide recovery, audit verification and query suppression over private SSH on the demo VM.
- [x] 12.2 Verify Nginx forwarding, per-peer quotas, query suppression, browser cookie flags and simulated idle and absolute expiry on the private demo.
- [x] 12.2 Rehearse signing key overlap, retirement and fresh sign-in with two independent Keycloak signers behind a fixed issuer.
- [x] 12.2 Add read-only OIDC configuration checks for approved endpoints, advertised capabilities, signing keys, proxy addresses and quota values. Run against both private demo signers.
- [x] 12.2 Isolate the preview app, require separate dashboard and authorization hosts, protect error responses and check in Chrome that provider requests carry no dashboard cookies or referrer.
- [x] 12.2 Add an opt-in anonymous HTTPS check for dashboard response protections and signed-out session data. Validate it against the local TLS preview.
- [x] 12.2 Run the dashboard check through Nginx during private Keycloak rotation and verify scoped and deployment-wide recovery IDs on the demo VM.
- [x] 12.2 Split sign-in and callback across two private gateway processes and verify shared quotas, cookie clearing, expiry and revocation on both.
- [x] 12.2 Repeat the two-gateway Keycloak rehearsal against disposable PostgreSQL 17 using the release application role and verify the SQLite fallback.
- [x] 12.2 Complete the [release configuration review](IMPLEMENTATION_PLAN.md#phase-12-rollout-review) and test the token-only fallback in local production-mode Compose and the dashboard workflow.
- [x] 12.2 Add an optional exact signing key comparison to provider preflight and use it in the private rotation rehearsal after overlap.
- [ ] 12.2 Verify deployment-specific provider settings, proxy trust, callback log redaction, quota sizing, key rotation and recovery before enabling browser routes.
- [x] 12.2 Reject conflicting cookies and logout proofs, require the configured HTTPS host and test automatic expiry, failed logout recovery and cross-tab sign-out in Chrome.
- [x] 12.2 Verify a specific emergency revocation against each affected audit chain, login generation and session state. Test cookie clearing and fresh sign-in after recovery locally.
- [x] 12.2 Exercise Chrome sign-in, scoped recovery, cookie clearing and fresh sign-in with PostgreSQL and Redis together using a temporary TLS certificate and a local provider.
- [x] 12.2 Add regression checks for logout across two gateway instances and extend the private browser drill to check both administrator and reviewer logout.
- [ ] 12.2 Review cookie transport, session lifecycle and recovery before enabling browser sign-in and logout.

### 12.3 - Reviewer onboarding

- [x] Stage verified issuer and subject pairs on a trusted host without creating active accounts or memberships.
- [x] Require a same-organization human admin session and mutation proof for internal approval, rejection and reviewer disablement.
- [x] Test concurrent decisions, cross-tenant denial, session invalidation, audit rollback and migration compatibility.
- [x] Limit pending reviewer decisions to 24 hours, record the staging host account and support audited cleanup of expired requests.
- [x] Show up to five active requests and deadlines in the isolated admin preview. Exclude candidate identities and hide the queue from reviewers.
- [x] Support confirmed approval and rejection in the isolated administrator dashboard with exact provider identity matching for grants and a fresh queue after each decision.
- [x] Rehearse scoped reviewer disablement and immediate session revocation from the private dashboard.
- [x] Report the full expired reviewer backlog and oldest overdue age per organization from a read-only trusted-host command.
- [x] Publish optional reviewer cleanup metrics for missed status checks, overdue requests and backlogs larger than one batch.
- [x] Look up reviewer decisions and subsequent disablement by request ID on a trusted host after verifying the organization's stored audit chain.
- [x] Allow operators to require a signed checkpoint covering the entire audit history used for a reviewer outcome.
- [x] Add read-only onboarding checks for the selected issuer, active administrator, host actor and pending request timing. Document the deployment evidence needed for review.
- [x] Rehearse stale approval denial, two-batch cleanup, restaging and subject mismatch in the private Keycloak workflow. Check host and administrator audit attribution.
- [x] Require an active administrator in the target organization for the exact issuer at staging and preserve rejection of older mismatched requests.
- [x] Add opt-in attribution to verified reviewer request outcomes for staging, cleanup, decisions and disablement.
- [ ] Review the proposed 24-hour window, host attribution, cleanup schedule and independent identity verification before exposing administrator decision routes.

### 12.4 — Operational validation and release closure

- [x] Rehearse stale checks, overdue reviewer requests, multiple batches and resolved notifications with local Prometheus and Alertmanager. Verify the snapshot contents and preserve the last successful timestamp after a failed publication.
- [x] Verify manual, audited cleanup against synthetic data and confirm token-only release behavior on both the gateway and dashboard.
- [x] Record [local regression results and release limits](IMPLEMENTATION_PLAN.md#phase-124-local-release-boundary). Keep the three deployment decisions above open for the owner.

## Phase 13 — General-Purpose AI Agent Enforcement

Phase 12.4 merged in PR #69. See the [design and acceptance criteria](IMPLEMENTATION_PLAN.md#phase-13-general-purpose-ai-agent-enforcement).

The [Phase 13 acceptance checks](IMPLEMENTATION_PLAN.md#phase-13-acceptance-checks) cover refund v1 and order status v1. Local checks use SQLite. PostgreSQL and Redis verification runs separately in CI.

- [x] 13.1 Resolve tenant registrations against server-owned versioned contracts, validate strict refund inputs and block unsupported tools across preview, verification and execution.
- [x] 13.2 Generalized deterministic policy enforcement
  - [x] Check that agent grants and effect-level review preserve explicit tool and order denials for both contracts.
  - [x] Apply registry side-effect restrictions across policy preview, verification and execution. Preserve explicit denials, tool-specific checks and completed retries.
  - [x] Evaluate order status v1 as a second, read-only contract with separate grants and shared order scope.
  - [x] Restrict order access separately for reads and refunds while preserving shared denials and spending controls.
  - [x] Let administrators compare draft order lookup and refund decisions for the same order in the dashboard.
  - [x] Edit tool permissions, approval requirements and refund limits visually while preserving advanced JSON rules.
  - [x] Edit shared and per-tool order allow and deny lists visually, distinguishing an empty allow list from an unrestricted one.
  - [x] Preview multiple independent order and refund scenarios against a draft policy and summarize outcomes by action.
  - [x] Edit the selected agent's lookup and refund permissions visually and show how they combine with general grants and denials.
- [x] 13.3 Trusted execution adapters
  - [x] Keep a refund pending if its decision ID or reservation time changes during adapter I/O.
  - [x] Bind refund writes to a server-owned contract, require explicit idempotency and replay capabilities, and recheck the reservation after downstream calls.
  - [x] Review the [synthetic order read boundary](THREAT_MODEL.md#synthetic-order-read-boundary) and add an opt-in tenant-scoped status adapter with reauthorization on every retry.
- [x] 13.4 Approval and audit integration
  - [x] Verify that recovery after restoring the original hold preserves the approval decision and spending period without a second submission.
  - [x] Inspect a selected agent's open refund holds beside its budget, with server-side filtering before pagination.
  - [x] Let administrators page through the selected agent's policy decisions, approvals, executions and credential changes in the dashboard.
  - [x] Filter the selected agent's full history by activity type and tool before pagination.
  - [x] Report active agent credential expiration on a trusted host and optionally publish per-organization totals to the node exporter textfile collector.
  - [x] Test credential expiration and stale report alerts with Prometheus rules and a loopback Alertmanager recovery rehearsal.
  - [x] Show administrators a tenant-scoped credential status snapshot with grant scopes, expiration and disabled or legacy state.
  - [x] Record issued scopes and expiration at registration and compare previous and replacement grants in the rotation audit history.
  - [x] Capture the refund contract and approval reason for reviewers, recheck the approved action at execution, and link approval consumption to the execution decision and result.
  - [x] Audit successful order reads and retries without order identifiers or status values in the event payload.
  - [x] Support explicit, single-use human approval for a synthetic order lookup. Recheck authorization and bind approval to the exact request and key.
  - [x] Distinguish order lookups from refunds in the reviewer dashboard and show when the gateway consumed an approval.
- [x] 13.5 Simulate the active policy through `POST /api/v1/simulate`, check parity with verification and keep simulation separate from execution evidence.
  - [x] Issue simulation-only credentials at registration and rotation while preserving verification access and the shared rate limit.
  - [x] Let dashboard administrators select credential access and lifetime at registration and require an explicit access choice on rotation.
  - [x] Filter active agents by expired, expiring within 24 hours or legacy credentials before pagination.
- [x] 13.6 SDK and MCP expansion
  - [x] Reject simulation responses on verification and execution routes and check inconsistent refund evidence in Python and MCP.
  - [x] Page through pending approvals and review history in Python with a reviewer token and distinguish approval from consumption.
  - [x] Read typed agent and organization refund budgets in Python, including spending, reservations, remaining amounts and UTC resets.
  - [x] List open refund holds by organization in the Python SDK without submitting, reconciling or replaying a refund.
  - [x] Support an explicit agent filter on SDK refund hold pages and reject pages containing another agent’s holds.
  - [x] Read typed credential status for the configured agent with an organization administrator token in the Python SDK.
  - [x] Page through organization agents by credential expiration or missing grant and inspect a selected agent from the Python SDK.
  - [x] Read paginated activity for a selected agent through the Python SDK with administrator authorization and typed records.
  - [x] Filter Python SDK activity pages by record kind and exact tool name and reject mismatched results.
  - [x] Expose refund v1 simulation in Python and MCP with contract validation, separate simulation results and server-configured MCP credentials.
  - [x] Add order status simulation to Python and MCP and check the side effect against the requested tool.
  - [x] Expose typed synthetic order reads in Python and MCP, validate v1 responses and send retries through current gateway authorization.
  - [x] Let hosts opt into order reads for OpenAI, Anthropic and Ollama, enforce the selected tools at dispatch and keep execution IDs out of model replies.
  - [x] Let a host pause an order lookup for human review and resume the original model call with a single-use approval.
  - [x] Offer opt-in MCP order review and retrieval tools with server-held approval IDs and separate human review.
  - [x] Let hosts offer order and refund simulations to OpenAI, Anthropic and Ollama independently of verification, reads and execution.
  - [x] Restrict an MCP process to policy simulations, including when reviewed reads are enabled.
  - [x] Read organization tool registrations, settings version and pause state in the Python SDK with an administrator token.
  - [x] Read 7 or 30 UTC days of organization decisions alongside active agent and pending approval counts, pause state and shared refund budget in Python.
- [x] 13.7 Show tenant tool registrations, permission keys, versions and side effects. Let administrators enable or disable existing registrations with audited, version-checked changes.
- [x] 13.8 Run local Python examples for contract reads, policy simulation, denied refunds, human review and exact retries against a disposable gateway.
- [x] 13.9 Validate refund tenant isolation, input denial, policy changes, concurrent approval use and recovery after provider commit on SQLite and PostgreSQL. See the [validation scenarios](IMPLEMENTATION_PLAN.md#139-refund-security-concurrency-and-recovery-validation).

## Phase 14 — Production readiness and private beta preparation

See the [acceptance criteria](IMPLEMENTATION_PLAN.md#phase-14-production-readiness-and-private-beta-preparation). Local results cannot close the Phase 9 or Phase 12 deployment decisions.

- [ ] 14.1 Authentication hardening and production security baseline
  - [x] Review release boundaries and exercise provider failures and recovery with synthetic identities.
  - [x] Separate process liveness from bounded database and Redis readiness. Test failure, recovery and redaction.
  - [ ] Obtain owner review of the intended provider, ingress, logging, quotas and recovery evidence before exposing browser authentication.
- [ ] 14.2 Session security and administrator access. Rehearse revocation and reviewer cleanup across gateways. Resolve the open Phase 12 decisions.
  - [x] Require fresh login after initial administrator provisioning or account activation, as for reviewer approval.
  - [x] Exercise callback replay, logout and emergency revocation across two isolated gateway applications with shared state.
  - [ ] Obtain owner sign-off for session transport, identity verification, cleanup operations and recovery on the intended deployment.
- [ ] 14.3 Production configuration and secrets. Review exposure, rotate secrets, test startup failures and verify reproducible scanned builds.
  - [x] Disable developer documentation, the playground and localhost CORS in production. Test development compatibility.
  - [x] Restrict production connection URL options, sanitize configuration errors and hide bound SQL parameters.
  - [ ] Rehearse secret rotation and scan the repository, logs, build contexts and both release images. Record dependency locks and verified digests.
- [ ] 14.4 Performance and load testing. Measure end-to-end behavior and tenant contention before changing locking.
  - [x] Record local two-tenant simulation and verification bursts, check audit integrity and compare metrics aggregation against the original query.
  - [x] Reproduce PostgreSQL contention between unrelated tenant writes without changing the advisory lock.
  - [ ] Measure sustained PostgreSQL and Redis workloads with connection, lock, CPU and memory telemetry. Include execution, shared limits, approval races, SDK and MCP clients.
- [ ] 14.5 Observability and recovery. Prove detection, isolated restore, rollback and independent notification delivery.
  - [x] Report pending approvals per organization, test missing targets and rehearse expiring and stale alerts on loopback.
  - [ ] Verify remaining service alerts, log redaction, correlation IDs and independent delivery. Agree recovery targets and measure restore and rollback.
- [ ] 14.6 AWS staging infrastructure readiness. Review and rehearse offline with staging disabled.
- [ ] 14.7 AWS staging deployment. Blocked on explicit authorization and budget.
- [ ] 14.8 End-to-end deployment validation. Rehearse locally, then repeat on authorized staging.
- [ ] 14.9 Private beta release readiness. Start with a simulation-only pilot and explicit release review.
