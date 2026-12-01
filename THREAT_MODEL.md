# Threat Model

## Assets

- Agent identities and credentials
- Organization and tenant boundaries
- Protected tool actions
- Policy versions and approval decisions
- Financial records and budget reservations
- Append-only audit records

## Trust boundaries

1. **Agent to gateway**: Agent credentials and tool requests must be authenticated and validated. Model output is untrusted.
2. **Gateway to policy engine**: Policies are organization-controlled configuration, never executable code.
3. **Gateway to downstream tools**: Credentials and side-effecting implementations are isolated behind the gateway.
4. **Reviewers to approvals**: Approval is bound to exact identity, action, parameters, resource, policy version, and expiration.
5. **Application to audit storage**: Records are append-oriented and chained with SHA-256 hashes.

## Phase 1 enforcement design

The local demonstration serializes SQLite writes with an immediate transaction. Policy evaluation, approval consumption, the synthetic financial ledger, and the audit record commit together. The synthetic tool computes a result from ledger state and has no external side effects. Future external adapters need downstream idempotency and reconciliation for ambiguous outcomes.

A deployment-configured bearer token authorizes a reviewer for the synthetic tenant. Reviewer access defaults to disabled. The seeded agent credentials are public demonstration fixtures, so the service must bind to loopback.

The separate demo admin token authorizes agent credential rotation, disablement, and policy publication. A policy publication replaces the active per-agent version atomically. Approval fingerprints incorporate the policy and credential state, so old approvals cannot authorize new executions after either changes. Management changes and review decisions append audit events in the same transaction. The policy preview evaluates a hypothetical action without tool dispatch or a database write.

Newly issued credentials carry an expiration and operation scopes. The gateway checks them before advisory verification, protected dispatch, and cached execution retrieval. Existing demo credentials retain their original behavior until rotation. Credential metadata, the replacement hash, and its audit event commit together.

Deployment identities bind high-entropy bearer tokens to one organization, one operator role, and an expiry. The deployment configuration stores token hashes and management audit events carry named operator IDs. Deployment mode disables demo operator tokens and refuses startup when the database still contains active public demo agent credentials. Rotation and revocation take effect as replicas restart with the updated configuration.

## Protected security properties

- Unknown tools and invalid identities fail closed.
- Explicit deny rules override allow rules.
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
| Overspending | Daily spending and remaining order value checked in the same transaction as the synthetic ledger |
| Audit tampering | SHA-256 chain and independent chain verification |
| Tenant access | Tenant-scoped agent, tool, policy, and audit lookups |

## Limitations

Hash chaining detects application-level tampering only; it does not prevent a privileged attacker from rewriting or truncating storage. External checkpointing and independently controlled storage are required for stronger non-repudiation. Prompt-injection and AI-classifier decisions are not claimed to be perfectly reliable. The MVP uses a local SQLite database and synthetic tools; it is not a production security boundary until PostgreSQL, hardened secret storage, network isolation, and independent infrastructure controls are deployed.
