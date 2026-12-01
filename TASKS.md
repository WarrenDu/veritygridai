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

## Remaining work

- [ ] Expand the Python SDK with shadow mode, task verification, and evaluation calls as those backend capabilities land.
- [ ] Expand policies for monthly budgets, resource permissions, and organization-wide emergency controls.
- [ ] Add task verification, evaluation datasets and benchmarks, dashboard, and MCP and model adapters.
- [ ] Add external audit checkpoints and reconciliation for downstream side effects.
