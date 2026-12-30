# Threat Model

## Assets

- Human identity bindings, account state and tenant-specific membership grants

- Agent identities and credentials
- Organization and tenant boundaries
- Protected tool actions
- Policy versions and approval decisions
- Organization emergency control state and version
- Financial records and budget reservations
- Append-only audit records

## Trust boundaries

1. **Agent to gateway**: Agent credentials and tool requests must be authenticated and validated. Model output is untrusted.
2. **Gateway to policy engine**: Policies are organization-controlled configuration, never executable code.
3. **Gateway to downstream tools**: Credentials and side-effecting implementations are isolated behind the gateway.
4. **Reviewers to approvals**: Approval is bound to exact identity, action, parameters, resource, policy version, and expiration.
5. **Application to audit storage**: Records are append-oriented and chained with SHA-256 hashes.
6. **Audit database to checkpoint storage**: An operator signs a verified chain head with a separately held Ed25519 key and retains the signed checkpoint outside the audit database.

## Phase 1 enforcement design

The local demonstration serializes SQLite writes with an immediate transaction. The gateway commits an authenticated execution intent, then reacquires the write lock and checks the credential and current policy before dispatch. Approval consumption, the synthetic financial ledger, the completed intent link, and the audit record commit together. A failed transaction leaves the intent available for an exact retry. The synthetic tool computes a result from ledger state and has no external side effects. Future external adapters need downstream idempotency and reconciliation for ambiguous outcomes.

A deployment-configured bearer token authorizes a reviewer for the synthetic tenant. Reviewer access defaults to disabled. The seeded agent credentials are public demonstration fixtures, so the service must bind to loopback.

The separate demo admin token authorizes agent credential rotation, disablement, and policy publication. A policy publication replaces the active per-agent version atomically. Approval fingerprints incorporate the policy and credential state, so old approvals cannot authorize new executions after either changes. Management changes and review decisions append audit events in the same transaction. The policy preview evaluates a hypothetical action without tool dispatch or a database write.

Newly issued credentials carry an expiration and operation scopes. The gateway checks them before advisory verification, protected dispatch, and cached execution retrieval. Existing demo credentials retain their original behavior until rotation. Credential metadata, the replacement hash, and its audit event commit together.

Deployment identities bind high-entropy bearer tokens to one organization, one operator role, and an expiry. The deployment configuration stores token hashes and management audit events carry named operator IDs. Deployment mode disables demo operator tokens and refuses startup when the database still contains active public demo agent credentials. Rotation and revocation take effect as replicas restart with the updated configuration.

## Tool contract boundary

Treat tool names, parameters and tenant registration rows as data. Only the server registry can bind an exact name and version to a schema, effect classification and adapter. Reject unknown versions without falling back to a default. The policy engine requires an explicit grant and a supported evaluator. A new registry entry cannot inherit the refund evaluator or bypass the pause, resource, approval and spending checks. A declared effect does not relax authorization.

Keep published input semantics immutable and assign changed contracts new versions. The existing approval fingerprint includes the selected version. Preserve completed refund replay and reconciliation of already reserved refunds when a tool is disabled.

### Synthetic order read boundary

Only trusted server code can install the local order status fixture. The default server leaves it absent. The fixture indexes status by authenticated organization and validated order ID. An unknown order and a missing tenant binding produce the same failure. A grant permits only a status value from the fixed enumeration. No refund catalog, external service, credential or caller-specified destination participates in the lookup.

Every read, including a retry, checks the execute scope, pause state, exact registration, grant, resource scope and effect rule under the gateway write lock. The key is scoped to the tenant and bound to the agent, session, tool, contract version and parameters. An ordinary retry requires matching intent and execution records and a fresh lookup matching the recorded result. A changed result requires a new key. The local lookup must remain bounded and free of network calls.

When policy requires review, only an explicit execution request with `request_read_approval: true` opens a review. This step never calls the lookup. Reviewers can see the requested order identifier. The approval fingerprint also binds the key, policy version and rules, credential hash and organization control version. The approved lookup requires exact contract metadata, including the read-only effect and reason. Legacy refund approvals cannot authorize reads. Recheck authorization and consume the approval in the same transaction as the lookup and audit evidence. A missing order consumes the attempt because absence is also information. An audit failure rolls back the transaction. A consumed approval cannot return a cached result, even after a lost response. A fresh reviewed lookup requires a new key and approval.

The optional MCP review tools assume a single trusted client per stdio process and configured agent session. A caller with the matching order and key can attempt to resume that client's review. Never share the session across users. The process stores up to 128 approval references, checks their local age on use and removes successful references. It never caches order results. The gateway independently validates the approval and serializes consumption, including concurrent attempts. Review decisions require separate operator credentials.

The decision row retains the validated order ID for allowed actions. The execution record contains the synthetic status. Audit events link the decision and execution by ID and omit the order and status value. An audit failure rolls back the read evidence before a response is returned. Any live order source needs its own data access and retention review.

Side-effect restrictions use the exact classification from the resolved server contract. An effect block overrides an agent grant. A review requirement can only narrow an otherwise allowed action. The gateway still checks the exact tool version, tool-specific rules, approval binding and execution budgets. Changing a contract's classification requires a reviewed new version.

## Organization emergency controls

Only an authenticated administrator scoped to the organization can read or change its emergency controls. The durable control record is separate from per-agent policy. SQLite's immediate transaction and PostgreSQL's transaction-scoped advisory lock serialize control changes and protected execution. A dispatch that acquired the lock first can finish before the pause commits. New dispatches ordered after that commit block. The control update and attributed audit event commit together.

Each genuine transition increments the control version. Approval fingerprints include that version, so prior approvals cannot authorize new dispatch after a pause and resume. Legacy fingerprints also require a fresh approval. Historical approval status is retained for review. Resume restores deterministic policy checks, including explicit denies. An authenticated, execution-scoped retry of an exactly matching completed refund returns the stored result without dispatching a tool. A pause blocks order reads, including retries.

Missing, invalid, or unreadable control state prevents new dispatch. The service records a block when its audit store is reachable and fails the request if it cannot use the database safely. SQLite startup initializes legacy databases once, and PostgreSQL migration initializes existing organizations. Subsequent startups do not recreate missing control state. All serving replicas must support the control before operators rely on it.

For new refunds, the gateway checks emergency controls before evaluating tool and order policy. A valid approval cannot override a policy deny or a cumulative spending limit. Within the write transaction, cumulative daily spending takes precedence over monthly spending, and a budget block occurs before the approval can be consumed.

## Downstream execution

The server selects the implementation. Request data cannot supply an executable, endpoint, adapter account or replay capability. Bind downstream writes to the reviewed contract and check the declared deduplication lifetime before reservation and again before submission. A bounded idempotency window never permits recovery replay. The declaration is a trusted code assertion. Verify the real provider's guarantees independently before onboarding any new adapter.

The gateway releases the database lock for provider I/O. A mismatch in the persisted account, tenant, agent, operation, order, amount or intent binding after the call leaves the hold unresolved. Read-only reconciliation requires the matching refund contract and account even when submission is disabled. Existing holds are specific to refund v1. A second executable version needs durable version binding before it can share this recovery path.

Downstream adapter calls occur only after the gateway commits authorization, the operation ID, and a budget reservation. A timeout or missing lookup result keeps the hold open and allows lookup-only reconciliation on an exact authenticated retry. A terminal result must match the reserved order and amount. Finalizing it writes the ledger and audit event and clears the hold in one transaction. The guarantee depends on the adapter using the operation ID consistently and reporting only authoritative terminal results. Tests exercise this boundary with a simulated adapter, and the default deployment keeps the local synthetic tool.

The opt-in HTTP refund sandbox is restricted to demo mode on a trusted host. The gateway uses a dedicated bearer token, a fixed loopback address, and no proxy or redirect. The sandbox stores one terminal receipt per operation ID indefinitely. It checks the configured ledger identity and tenant, and rejects conflicting replays. The gateway checks the receipt's ledger, operation, tenant, order, and amount before releasing a hold. HTTP errors and unrecognized receipts leave the hold unresolved.

Loopback HTTP assumes the local listener and host are trusted. A process that takes over the port could capture the token or fabricate responses. Protect the token and ledger from agent access. Restoring a stale copy of the same ledger can discard deduplication records while preserving the ledger identity. This sandbox models synthetic outcomes only. Real payments require a separately authenticated provider and verified recovery guarantees.

### Stripe test-mode boundary

The Stripe adapter is confined to the standalone check and test injection. The public demo credentials cannot trigger a Stripe submission through the running application. Only server-side test keys and one configured test charge are accepted. Normal checks require a captured USD test Visa ending in 4242. The separate delayed-failure check requires Stripe's 5126 test fixture. The adapter sends the operation ID as the idempotency key and refund metadata and disables redirects and environment proxies. Keep the test key out of agent and model environments.

An exact gateway retry scans the configured charge's refunds by operation ID, without another submission. Incomplete scans, multiple matches, and nonterminal outcomes cannot settle a hold. The operator replay path is disabled because Stripe's idempotency window is shorter than the possible lifetime of a hold. If a submission never reached Stripe, lookup alone cannot resolve the hold.

### Posted refund corrections

Receipt-capable adapters bind the provider receipt ID, adapter identity, and operation ID to the original execution. Only a tenant admin can request a recheck. The gateway performs a lookup outside the write lock and rechecks the execution and receipt binding under the lock. A matching failed outcome can invalidate a posted success exactly once. An uncertain result cannot release spending, and an older successful response cannot restore a corrected refund. The correction preserves the previous tool result and updates the ledger and audit chain atomically. An exact retry still resolves to the same execution ID.

The Stripe tests assume a dedicated sandbox with trusted operators. Metadata can change. Production use still requires tenant-specific provider credentials, supervised workers, alert delivery, and a recovery policy for operations that cannot be found after key expiration.

### Reconciliation monitor

The operator command is limited to local demo mode. It scopes holds to `demo-org`, filters active work by the configured adapter identity, and uses the existing lookup and receipt verification paths. It has no replay action. Age only changes the review signal. Unknown outcomes leave spending and holds intact.

The database serializes selection and advances the retry timestamp before network I/O. A crash delays a retry without losing the item. Slow or manual checks can overlap after the delay, so correctness still relies on the gateway's atomic ledger and audit updates. Retry timestamps and attempt counts are operational state outside the audit chain. Treat report IDs as operator data. Keep provider credentials outside the agent process.

### Signed Stripe test notifications

The opt-in receiver verifies the v1 HMAC over the timestamp and exact request bytes before parsing JSON. It caps requests at 256 KiB, rejects timestamps more than five minutes from the server clock, and requires a test event for the configured charge. Connected accounts and unrelated events are ignored. Only failed refund snapshots with a VerityGrid operation ID enter the inbox. The server needs a webhook signing secret and no Stripe API key.

Event IDs deduplicate deliveries across restarts. The inbox retains identifiers, amount, timestamps, and processing outcome. It never stores the signature, secret, or full event. A conflicting reuse of an event ID cannot replace the first record. The inbox is separate from the hash-chained execution audit.

Notifications cannot release spending. A trusted operator runs the processing command with database access and a test key. The worker matches the original charge, operation, receipt, amount, and demo tenant before invoking the gateway's receipt recheck. Failed lookups and unresolved matches remain pending. A crash after an execution correction but before marking the event processed is safe to retry because the ledger already records the failure. The standalone delayed-failure check never changes the gateway ledger.

## Task contract evidence

The synthetic refund task verifier requires an organization admin token. It resolves the execution ID within that organization and the expected agent, then checks the stored tool, success status, order, and decimal amount. Out-of-scope records and unknown IDs return the same result, and the response exposes no raw record. The verifier trusts the existing gateway ledger. It does not prove that a matching historical refund was initiated by a particular task, or that a privileged database administrator left the ledger intact.

## Protected security properties

- Unknown tools and invalid identities fail closed.
- Explicit deny rules override allow rules.
- Refund resource rules match the validated order identifier used for dispatch. An optional request target must match that identifier. Explicit order denies override allow lists, and a human approval cannot authorize an order that current policy blocks.
- A protected tool cannot execute without an ALLOW decision.
- Approval is replay-resistant and parameter-bound.
- Idempotency prevents duplicate refund execution.
- Tenant identifiers are explicit inputs to all data access.

## Threats and mitigations

| Threat | Mitigation |
|---|---|
| Credential theft | Scoped credentials, bcrypt-hashed secrets, revocation, expiration |
| Prompt injection | Deterministic request validation and mandatory policy checks |
| Direct tool bypass | Protected demonstration tools are only callable through the gateway |
| Approval replay | Single-use, expiring approvals bound to action fingerprint |
| TOCTOU | Revalidate approval and policy context immediately before dispatch |
| Overspending | Per-agent daily and optional monthly spending and remaining order value checked in the same transaction as the synthetic ledger. Monthly budgets use successful tenant-scoped refunds and reset at UTC month boundaries. |
| Audit tampering | SHA-256 chain and independently stored signed checkpoints |
| Tenant access | Tenant-scoped agent, tool, policy, and audit lookups |

## Refund monitoring

Use a dedicated demo ledger and a trusted, worker-owned metrics directory. The textfile exposes aggregate counts and a completion time. Restrict exporter access to monitoring infrastructure. Keep adapter credentials in a root-only environment file and restrict journal access. An attacker with write access to the metrics directory can hide a stalled worker. A recent heartbeat confirms a completed pass only. Provider evidence is still required to resolve holds.

## Phase 9 deployment boundary

Treat the Docker host, Docker socket, Compose environment, CI runner and Terraform state as privileged. Containers can expose environment values to host administrators. Keep secrets out of build contexts, logs, state, user data and frontend bundles. The local deployment override uses runtime environment injection and separate volumes. Never share a development database with staging. Keep both HTTP ports on loopback behind an authenticated tunnel. Redis and PostgreSQL remain on the internal network.

The optional EC2 template requires IMDSv2, denies inbound connections, allows outbound HTTPS and restricts secret reads to one secret. Outbound HTTPS can still exfiltrate data. A compromised host can access the database, runtime secret and local monitoring together. Keep checkpoint signing keys, trusted checkpoints, backups and notification receivers independent. An EC2 status alarm cannot detect a stalled reconciliation worker.

Require protected-environment review and main-only release restrictions before enabling OIDC. Restrict the deployment document to verified immutable artifacts. The release role cannot provision infrastructure. A budget alert cannot prevent spending. No live-payment integration or cloud deployment is authorized by these files.

### Gateway probes

Restrict `/health` and `/ready` to trusted infrastructure. They require no credentials. Readiness can reveal availability and repeated calls can consume pool capacity. Limit probe traffic at ingress and exclude these routes from public forwarding. Each gateway process shares one in-flight dependency check. A two-second response deadline does not cancel a blocked synchronous driver call. Treat sustained unavailability as an incident and inspect the dependency before restarting workers. Probes omit exception details and do not issue agent credentials, consume quotas or create audit entries.

## Human identity boundary (12.1)

The trusted provisioning operator has direct database access. The CLI confirmation reduces wrong-tenant mistakes. Host and database access controls determine who can invoke it. Before provisioning, verify the issuer and subject independently with the organization owner. Wrong bindings could grant a future login to the wrong person. The command does not contact an identity provider or verify control of a subject. Subject identifiers may appear in local shell history or process listings. Use a trusted host and restrict access to those records.

No public route authenticates a human account. The internal membership check requires an already authenticated user ID. A supplied organization ID selects a scope and grants no rights. Exact role checks prevent administrator approval by inheritance. Pending users, disabled accounts, disabled memberships and missing grants fail closed. A global disable affects every membership. Independent bearer credentials still require separate revocation. No existing agent or operator is converted to a user.

Bootstrap and lifecycle operations use the existing serialized write transaction and audit chain. A failed audit append rolls back the write. Audit events carry an internal user ID and a system actor. Retain host access logs for individual operator attribution. Database owners can bypass these controls. Restrict direct writes and use the application connection settings, including SQLite foreign key enforcement.

Before browser access, test session fixation, replay, CSRF, issuer confusion, cross-tenant switching, revocation races and stale role caches. Recheck membership inside the write transaction before protected mutations. Never substitute human credentials for agent execution credentials.

## Internal session boundary (12.2)

Only the future trusted login callback may issue a session after validating an identity provider response. Never pass unverified claims to the issuance helper. Its returned secrets must stay out of logs, URLs and browser storage. A stolen active session remains a bearer credential until revoked or expired. The database holds digests and the exact membership scope. A role change cannot elevate an existing session.

The future HTTP adapter must use the actual method and a deployment-controlled HTTPS origin, reject simultaneous bearer and cookie identities and keep GET and HEAD free of business mutations. Every mutation needs a matching Origin and session-bound CSRF token. Complete protected work within the authorized transaction. On future membership edits, revoke affected sessions in the same transaction so restoring an old role cannot revive a stale session. Account disablement already revokes sessions across organizations. Browser transport and provider trust are still pending review.

## OIDC adapter under review

Treat the configured issuer, endpoint URLs, public key set, client credentials, dashboard origin and Redis store as trusted configuration. The isolated adapter accepts one provider and fixed redirect URI. No request may select provider endpoints or signing keys. Single-use state is bound to a browser secret. Redis holds the nonce and PKCE verifier for up to five minutes. Restrict Redis access and protect it in transit. A failed exchange requires a fresh login.

Provider validation pins a snapshot of RS256 public keys with unique identifiers. Operators must verify the key source and coordinate rotation on every replica. Changes to either provider endpoint invalidate pending transactions. Retiring a key does not revoke sessions already issued.

Separate Redis quotas cover login starts and callbacks by ASGI peer. The local HTTPS fixture uses the gateway launcher's query filter and disables proxy header processing. Only explicitly configured proxy IPs may supply forwarding headers. A trusted proxy must replace client-supplied forwarding headers and restrict direct access to the gateway. A deployment must restrict forwarded headers to trusted proxies, test shared-network limits and add controls for distributed attempts. Invalid callbacks return no-store and no-referrer headers. Those headers cannot remove secrets from infrastructure logs. Before enabling the routes, verify query suppression across proxies, application servers and tracing, test HTTPS termination and rehearse recovery. Preserve credential separation across the dashboard.

The isolated dashboard preview derives organization and role exclusively from the server session and rechecks active membership inside the transaction for every summary. Reads do not renew idle expiry. Responses prohibit caching, omit administrator counts for reviewers and clear invalid session cookies. The server rejects an unexpected HTTPS authority, repeated login scope parameters, ambiguous authentication cookies and conflicting logout proofs. The CSRF header must match the readable cookie and the stored session digest. Successful logout signals other tabs to recheck the server without sharing credentials. A disabled account may still see an existing summary until the next refresh, visibility change or expiry check. Browser timers can be delayed while suspended, so authorization always uses the server clock. The isolated administrator preview can decide reviewer requests. It has no financial execution controls. Chrome tests with a simulated provider cover logout and disablement. Production HTTPS, provider recovery and deployment logging still require review.

Emergency recovery operates on a trusted host with database write privileges. Generation checks and session issuance share the recovery write lock. A callback either commits before recovery and its session is revoked, or observes a generation mismatch and fails. The database transaction includes an audit event for every targeted organization and rolls back on audit failure. Recovery does not suspend new authentication or terminate upstream provider sessions. A database restore or legacy worker may bypass the generation boundary. Keep authentication offline during recovery and verify all replicas and external audit checkpoints before resuming.

The opt-in Keycloak rehearsal uses a disposable provider, temporary TLS trust, synthetic credentials and dedicated loopback ports. It assumes trusted single-user hosts, verified SSH host keys and loopback-only forwarding. The Chrome certificate exception is scoped to the temporary public key. The fixture pins verification keys from the fixed issuer and its explicitly configured standby over TLS. Only the rehearsal process supports signal-driven key retirement and offline session aging. The gateway trusts the VM loopback SSH peer in this isolated setup. Another process on either host could bypass the demo proxy, so shared hosts must not inherit this trust setting. Nginx overwrites client-supplied forwarding headers. Query suppression was checked in Nginx and gateway access logs for the exercised flows. Production issuer approval, replica coordination, external logs, telemetry and error paths require independent verification.

The read-only preflight trusts local configuration and the selected CA bundle. Never accept these files from an untrusted request. Offline review makes no provider calls. The optional network check requests only the configured issuer's discovery document and exact key endpoint, with redirects and environment proxy settings disabled. It sends no client credentials and clears cookies between requests. Unapproved signing keys fail the check. Locally pinned but unadvertised keys remain usable during overlap and must be retired explicitly. Demo-generated pins are restricted to the disposable rehearsal.

### Pending sign-ins across grants

A sign-in can start before a user has access. Initial administrator provisioning, activation of an existing identity and reviewer approval advance the affected organizations' login generations in the same transaction as the grant and audit event. An older callback cannot acquire the new access. Since the subject is unknown at login start, other pending sign-ins in the same organization must also restart. Existing sessions still undergo membership checks. A repeated activation of an already active account leaves the counter unchanged.

## Reviewer onboarding under review

Trusted operators must independently verify the exact provider issuer and subject. The staging command cannot establish ownership of a provider identity. Protect the pending table and backups as identity data. New staging and cleanup audit events record the request ID and effective Unix UID or Windows login name. Shared accounts, elevated processes and containers can obscure the individual operator. Retain independent host logs and restrict access to the audit trail. Decisions record the verified administrator actor. The private admin preview returns only request IDs and deadlines. The request ID is neither authorization nor proof of the candidate's identity.

Expired requests cannot be approved or rejected after the 24-hour window. Their identity data and reservation remain until an explicit cleanup. Run cleanup per organization under a trusted host account. Verify that all workers enforce the same deadline before rollout. A stale preview, an older worker or a host clock error can mislead administrators.

The internal service accepts an administrator session and mutation proof. The private browser adapter takes the trusted origin and issuer from configuration. It rejects mixed credentials, duplicate JSON fields and unexpected inputs. A separate peer quota limits decision attempts. The displayed session's CSRF proof must still match the cookie and stored digest at submission.

An administrator must obtain the provider subject independently. An exact match guards against selecting the wrong candidate but cannot prove ownership or independence of the information source. Treat subjects as sensitive identifiers. Keep request bodies out of proxy logs, traces and error reports. A compromised administrator can still reject pending requests or approve a known staged identity. Review administrator audit events and keep staging and decision duties separate.

The service enforces a fixed reviewer grant. All decisions recheck the active administrator membership under the write lock. Approval, rejection and scoped disablement fail atomically with audit writes. There is no public enrollment or management endpoint.

The private disablement form accepts an exact user ID from the trusted approval record without listing members or disclosing provider subjects. An identifier is not an authorization credential. The server rejects attempts to disable administrators and returns the same unavailable response for absent, disabled and out-of-scope targets within the authorized organization. A mistaken but valid reviewer ID can still revoke the wrong person's access. Verify the grant record and organization before confirming. A compromised administrator can deny access to reviewers in their own organization. Monitor disablement events, restrict audit access and keep request bodies out of logs. Revocation takes effect on subsequent server authorization checks and cannot erase data already rendered in a browser.

## Limitations

Hash chaining detects application-level tampering. Verification against a trusted checkpoint detects database rewrites and truncation through the signed sequence. The signing key, trusted public key, and latest checkpoint must remain outside the database administrator's control. Changes made before a checkpoint is signed or after its signed sequence can escape that checkpoint's coverage. Retaining the latest trusted checkpoint is necessary to detect rollback past it.

The backend supports SQLite and PostgreSQL and dispatches synthetic tools. A production deployment also requires hardened secret storage, network isolation, independent infrastructure controls, and validation of the boundary around external tools. Real external side effects require downstream idempotency and reconciliation.
