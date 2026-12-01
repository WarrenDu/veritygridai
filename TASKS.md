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

## Remaining work

- [ ] Build the dedicated verification playground UI. Policy preview is available in interactive OpenAPI docs.
- [ ] Add agent credential expiration, scoped issuance, and per-agent activity history.
- [ ] Expand the Python SDK with shadow mode, task verification, and evaluation calls as those backend capabilities land.
- [ ] Add PostgreSQL, Alembic migrations, Redis-backed rate limiting, and deployment identity management.
- [ ] Expand policies for monthly budgets, resource permissions, and organization-wide emergency controls.
- [ ] Add task verification, evaluation datasets and benchmarks, dashboard, and MCP and model adapters.
- [ ] Add external audit checkpoints and reconciliation for downstream side effects.
