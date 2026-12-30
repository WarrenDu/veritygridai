# VerityGrid AI

VerityGrid AI is an AI agent verification and enforcement infrastructure prototype. The core gateway authenticates agents, evaluates deterministic policies, requires approvals for sensitive actions, executes synthetic tools only after an allow decision, and writes tamper-evident audit records.

## Run the local Python examples

Use Python 3.11 or later in a virtual environment. From the repository root, run

```shell
python -m pip install "./backend[test]" ./sdk/python
python examples/read_policy.py
python examples/read_order_status.py
python examples/review_order_status.py
python examples/review_refund.py
python examples/read_refund_holds.py
```

Each script starts the gateway in process with a fresh temporary SQLite database. No running server, API keys or payment provider are needed. The scripts ignore inherited `VERITYGRID_*` settings and discard the database on exit.

1. [Read the evidence contract and simulate order and refund policies](examples/read_policy.py). The refund policy allows $50 and requires approval for $150. A separate reader can request access to `ORDER-1024` while `ORDER-2000` is outside its scope. These simulations create no approvals or audit events.
2. [Review a synthetic refund](examples/review_refund.py). A restricted agent receives `EXPLICIT_TOOL_DENY`. A second agent requests $150 for `ORDER-1024`. Check the displayed request and type `approve`. The script submits the approved action twice with the same key, verifies the recorded outcome and prints one execution.
3. Run `python examples/review_refund.py` again and type `reject`. The retry returns `INVALID_APPROVAL` and the execution count stays at zero.
4. [Inspect unresolved refunds](examples/read_refund_holds.py). Compare two agents’ pending reservations with one agent’s hold. Reading the holds does not trigger another submission or a provider lookup.

The examples combine agent, reviewer and administrator steps for local use. Keep operator credentials in separate trusted processes when integrating your own agents. Only a successful execution confirms a refund.

## Phase 1 demonstration

The MVP demonstrates three refund behaviors:

1. Use a fresh demo database for the walkthrough. Keep the server running and use a second PowerShell session for the requests. Copy the reviewer and admin environment variables into that session from the shell used to start the backend. Keep those values with the operator and out of agent configuration.

```powershell
$base = "http://localhost:8000/api/v1"
function Invoke-DemoRefund($role, $amount, $approvalId) {
  $body = @{
    organization_id = "demo-org"
    agent_id = "agent-$role"
    session_id = "session-demo"
    credential = "demo-$role-key-123456"
    tool_name = "issue_refund"
    parameters = @{order_id = "ORDER-1024"; amount = $amount}
    idempotency_key = "refund-demo-$role"
    approval_id = $approvalId
  } | ConvertTo-Json
  Invoke-RestMethod -Method Post -Uri "$base/execute" -ContentType "application/json" -Body $body
}

Invoke-DemoRefund permitted "50.00"
Invoke-DemoRefund unauthorized "50.00"
$pending = Invoke-DemoRefund approval "150.00"
$pending
Invoke-RestMethod -Method Post -Uri "$base/approvals/$($pending.approval_id)/approve?organization_id=demo-org" `
  -Headers @{Authorization = "Bearer $env:VERITYGRID_DEMO_REVIEWER_TOKEN"}
Invoke-DemoRefund approval "150.00" $pending.approval_id

Invoke-RestMethod "$base/audit/verify?organization_id=demo-org" `
  -Headers @{Authorization = "Bearer $env:VERITYGRID_DEMO_ADMIN_TOKEN"}
```

The expected refund statuses are `SUCCEEDED`, `BLOCKED`, and `BLOCKED` with `REQUIRE_APPROVAL` before review. The last refund retry returns `SUCCEEDED` after review. A completed request can be retried with its original action and idempotency key. The server rejects reuse of that key for a different action.

`POST /api/v1/verify` uses an agent bearer credential and returns an advisory decision. To request approval, submit the action to `POST /api/v1/execute`.

## Simulate a refund policy

Use `POST /api/v1/simulate` to check the active policy without creating a decision, audit event, approval, reservation or refund. It accepts an agent bearer token with `simulate` or `verify` scope and shares the request format and rate limit of `/verify`. Try this against the local demo.

```powershell
$body = @{
  organization_id = "demo-org"
  agent_id = "agent-approval"
  session_id = "session-demo"
  tool_name = "issue_refund"
  parameters = @{order_id = "ORDER-1024"; amount = "150.00"}
} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://localhost:8000/api/v1/simulate" `
  -Headers @{Authorization = "Bearer demo-approval-key-123456"} -ContentType "application/json" -Body $body
```

The default policy returns `mode=SIMULATION` and `decision=REQUIRE_APPROVAL` with reason `HUMAN_APPROVAL_REQUIRED`. Only `/execute` can request approval. An `ALLOW` simulation describes policy eligibility. Execution rechecks policy and separately enforces cumulative budgets, pending reservations, duplicate refunds and adapter availability.

## Check order status access

`get_order_status` v1 accepts exactly one parameter, `order_id`, using the same `ORDER-` prefix and 1–12 digits as refunds. Preview, simulation and advisory verification evaluate permission without checking whether an order exists.

Run `python examples/read_policy.py` to compare policy decisions. The policy's `allow_orders` and `deny_orders` apply to both tools. Use `effect_rules.read_only` for the order status check and `effect_rules.financial` for refunds.

Run [the synthetic order read](examples/read_order_status.py) with `python examples/read_order_status.py`. The example installs an in-memory catalog, tenant registration and reader grant in a disposable gateway. It returns `shipped` for `ORDER-1024`, repeats the same request with the same execution ID, then blocks access to `ORDER-2000`. No customer or payment fields are returned.

The default server has no order status adapter. Only trusted server code can install the fixture. Each read requires an execute-scoped credential and current authorization. If policy requires human review, an ordinary lookup returns `READ_APPROVAL_UNAVAILABLE`. This includes MCP and the default model adapter method `handle()`.

With a configured Python client, use a fresh key for each new lookup and reuse it for retries of that lookup.

```python
result = client.get_order_status(order_id="ORDER-1024", idempotency_key="example-order-read")
if result.execution_status == "SUCCEEDED":
    print(result.order_status, result.execution_id)
else:
    print(result.reason_codes)
```

`OrderStatusResult` carries `processing` or `shipped` on success. A blocked read has no status value or execution ID. The SDK rejects unsupported versions locally and raises `VerityGridError` for unexpected response fields or inconsistent execution evidence.

### Require human approval for one order lookup

Run `python examples/review_order_status.py` and type `approve` or `reject`. The example sets `"effect_rules": {"read_only": "REQUIRE_APPROVAL"}` for the demo reader. The reviewer sees the order ID before the gateway checks whether the order exists.

In a trusted reviewer process, read pending refund and order lookup requests for the client's organization. Keep the reviewer token out of agent and model configuration.

```python
queue = client.list_approvals(reviewer_token=reviewer_token, pending_only=True, limit=25, offset=0)
for request in queue:
    print(request.tool_name, request.agent_id, request.order_id, request.amount, request.expires_at)
```

Omit `pending_only` for the full history, newest first. Pages default to 50 requests and accept up to 100. Each request includes UTC timestamps and a decimal refund amount or `None` for order lookups. Older refunds can have missing contract metadata. An approved request with `consumed_at=None` is still unused. Listing requests never approves, rejects or executes an action.

Upgrade the gateway first. Older versions can ignore the new request flag and perform an ordinary lookup if policy allows it.

1. Call `client.request_order_status_approval(order_id="ORDER-1024", idempotency_key="review-1")`. This sends `request_read_approval: true` to `POST /api/v1/execute`. If policy allows an ordinary read, the request returns `READ_APPROVAL_NOT_REQUIRED` without looking up the order.
2. On `REQUIRE_APPROVAL`, keep the returned `approval_id` in the host. Repeating the same request while review is pending returns the same ID. An authorized reviewer has 15 minutes to approve or reject through the dashboard or the approvals API.
3. After approval, call `client.get_order_status(order_id="ORDER-1024", idempotency_key="review-1", approval_id=pending.approval_id)` with the same agent and session, where `pending` is the result from step 1.

Each approval authorizes one lookup, including an attempt that finds no order. Replaying a consumed approval returns `INVALID_APPROVAL`. If the response is lost after commit, use a fresh key and request another review. Ordinary unreviewed reads and refund retries keep their existing behavior.

## Python SDK

From the repository root, run `python -m pip install ./sdk/python`. With the backend running, set `VERITYGRID_API_KEY` to the demo credential for `agent-permitted`.

```python
import os

from veritygrid import VerityGrid

with VerityGrid(
    api_key=os.environ["VERITYGRID_API_KEY"],
    organization_id="demo-org",
    agent_id="agent-permitted",
    session_id="sdk-demo",
) as client:
    result = client.execute(
        tool="issue_refund",
        parameters={"order_id": "ORDER-1024", "amount": "50.00"},
        idempotency_key="sdk-refund-1024",
    )
    print(result.decision, result.execution_status)
```

`verify()` is advisory. Enforcement requires routing protected actions through `execute()`. If the gateway returns `REQUIRE_APPROVAL`, have an authorized reviewer approve the request, then retry with the returned `approval_id` and the original session, parameters, and idempotency key.

Use `client.shadow(tool="issue_refund", parameters={"order_id": "ORDER-1024", "amount": "50.00"})` to record what the policy would decide without issuing a refund or creating an approval request. Shadow mode uses the same advisory endpoint as `verify()`.

For a dry run that leaves decision history unchanged, use the open SDK client with a gateway that supports `/api/v1/simulate`.

```python
simulation = client.simulate(
    tool="issue_refund",
    tool_version="1",
    parameters={"order_id": "ORDER-1024", "amount": "50.00"},
)
print(simulation.decision, simulation.reason_codes, simulation.policy_version)
```

`SimulationResult` includes the resolved tool version and side effect. Both can be absent when the gateway blocks before resolving a contract. The SDK checks the selected version and side effect against the requested tool, either `issue_refund` v1 or `get_order_status` v1. Unsupported requests raise `ValueError` locally. Unexpected responses and HTTP failures raise `VerityGridError` without falling back to a recorded verification. A policy block returns a normal simulation result.

In an operator process, use an administrator token scoped to the SDK client's organization to check the configured agent's current credential grant.

```python
snapshot = client.credential_status(admin_token=os.environ["VERITYGRID_DEMO_ADMIN_TOKEN"])
print(snapshot.status, snapshot.checked_at)
if snapshot.expires_at is not None:
    print(snapshot.scopes, snapshot.expires_at)
```

Each call returns a fresh `CredentialStatus` with UTC timestamps. Status is `ACTIVE`, `EXPIRED`, `DISABLED` or `LEGACY`. An agent without a stored grant has `None` for both scopes and expiration. The method uses only the administrator token, so it cannot confirm that a locally held agent key still works. Keep the token in operator code.

To find active agents whose credentials expire within 24 hours, request one page of `AgentSummary` objects and check a selected agent in the same organization.

```python
admin_token = os.environ["VERITYGRID_DEMO_ADMIN_TOKEN"]
agents = client.list_agents(admin_token=admin_token, credential_status="expiring", limit=25, offset=0)
for agent in agents:
    current = client.credential_status(admin_token=admin_token, agent_id=agent.id)
    print(agent.name, current.status, current.expires_at)
```

The other filters are `expired` and `legacy`. Omit the filter to include disabled agents. Each request reads current data. Use a limit of 1–100 and increase the offset by the page size for the next page. A status lookup with `agent_id` leaves the client's default agent unchanged.

Use an administrator token to read the organization's decision history and current totals in one request. The default window covers seven UTC days, including today. Pass `days=30` for a longer window.

```python
overview = client.organization_overview(admin_token=admin_token, days=30)
print(overview.active_agents, overview.pending_approvals, overview.execution_paused)
print(overview.budget.as_of, overview.budget.daily.spent)
for day in overview.activity:
    print(day.date, day.allowed, day.blocked, day.review)
```

Each day's `review` counts decisions that required approval. The current `pending_approvals` count includes only unexpired requests still awaiting review. The [refund example](examples/review_refund.py) shows how this count changes when a reviewer approves or rejects a request.

Read agent and shared refund budgets in operator code. Pass an optional `agent_id` to `agent_refund_budget` to inspect another agent in the configured organization.

```python
agent_budget = client.agent_refund_budget(admin_token=admin_token)
shared_budget = client.organization_refund_budget(admin_token=admin_token)
print(agent_budget.policy_status, agent_budget.policy_version)
for budget in (agent_budget, shared_budget):
    for period in (budget.daily, budget.monthly):
        print(period.spent, period.reserved, period.limit, period.remaining, period.resets_at)
```

Amounts are USD `Decimal` values. Each period accounts for pending reservations and floors remaining funds at zero. A missing limit and remaining amount appear as `None`. Check the agent's `policy_status` first because a missing, ambiguous or invalid policy also leaves limits unavailable. Each call has its own UTC `as_of` time. Reading a budget neither reserves funds nor authorizes a refund.

Use `agent_activity` to read recent activity for the configured agent. Pass `agent_id` to inspect another agent in the same organization for one call.

```python
history = client.agent_activity(admin_token=admin_token, limit=10, offset=0)
for item in history:
    print(item.created_at, item.kind, item.outcome, item.tool_name, item.id)
```

Each page contains up to 100 `AgentActivity` records, newest first. The default limit is 50. Times are UTC. Credential changes have no tool name. Approval rows show the stored status when you read the page, alongside the original request creation time. New records can shift offsets between requests.

To inspect refund approvals, call `client.agent_activity(admin_token=admin_token, kind="approval", tool_name="issue_refund")`. The gateway applies both filters before pagination. You can also pass either filter alone. Supported kinds are `verification`, `approval`, `execution` and `credential`. Tool names match exactly, so combining a tool with `kind="credential"` returns an empty page.

Use a gateway that supports activity filters. If a returned record falls outside the requested filters, the SDK raises `VerityGridError` and discards the page. It cannot detect an older gateway ignoring a filter when every returned record happens to match.

After a successful `execute()` call, pass the execution ID from its result and the intended outcome. The client uses its configured agent ID to scope the evidence lookup.

```python
admin_token = os.environ["VERITYGRID_DEMO_ADMIN_TOKEN"]
contract = {"admin_token": admin_token, "contract_id": "synthetic-refund", "version": 1}
schema = client.get_task_contract(**contract)
verification = client.verify_task(
    **contract,
    expected_outcome={"order_id": "ORDER-1024", "amount": "50.00"},
    execution_id=result.data["execution_id"],
)
report = client.run_evaluation(admin_token=admin_token)
```

The evaluation call runs the same 50 synthetic scenarios as the CLI. It uses a temporary ledger and returns expected and actual results for each case.

The SDK raises `VerityGridError` for transport errors, HTTP errors, and invalid responses. The timeout is configurable in seconds. After an ambiguous transport failure, retry the same action with its original idempotency key. [HTTPX timeouts](https://www.python-httpx.org/advanced/timeouts/)

Run `python -m pytest -q sdk/python/tests` from the repository root after installing the SDK and backend test dependencies.

The Phase 2 management and SDK milestone passed 27 backend and SDK tests on Windows with Python 3.12. Run both suites from the repository root with `python -m pytest -q backend/tests sdk/python/tests`. Starlette emitted one test transport deprecation warning.

## Operator dashboard

Start the backend on port 8000 with a configured reviewer token. From the repository root, run the following with Node.js 20.9 or newer.

```powershell
cd dashboard
npm ci
npm run dev
```

Open the approval queue and connect with your organization ID and reviewer token. For the demo, use `demo-org` and the value of `VERITYGRID_DEMO_REVIEWER_TOKEN` configured for the backend. In the Phase 1 example, run the function definition and `$pending = Invoke-DemoRefund approval "150.00"`, then switch to the dashboard to review the request. Select it to see the order, amount, agent, and policy, then approve or reject it with an optional comment. The agent still submits its own execution retry after approval. [Open the local operator dashboard](http://localhost:3000)

For an **Order lookup**, check the order ID, agent, session and policy before selecting **Approve one lookup** or **Reject**. Approval lets the agent attempt a single lookup. The dashboard never fetches the order status. Under **All requests**, **Approved** means the reviewer granted permission. **Used** and the **Used at** timestamp show when the gateway consumed that permission, even if the lookup found no order. Refresh the queue to see recent changes.

To use a different backend address, set `VERITYGRID_GATEWAY_URL` before starting or building the dashboard. Its default is `http://127.0.0.1:8000`.

Open **Agents & policies** and connect with an organization admin token to register agents, rotate credentials, or disable agents. Select an agent to inspect its policy versions, preview draft rules, or publish a new version. The credential returned after rotation is shown until you hide it, switch agents, or leave the page.

Use **Credential filter** to find active agents with expired credentials, credentials expiring within 24 hours, or legacy credentials without a stored grant. **All agents** includes disabled agents. Filters apply across all pages and preserve the open agent's details. Use **Refresh agents** to recheck the time window. Rotation and disablement refresh a filtered list automatically.

The admin endpoint `GET /api/v1/agents` accepts `credential_status=expired`, `expiring` or `legacy` alongside `organization_id`. The gateway counts credentials expiring exactly now as expired and includes the full 24-hour endpoint in the upcoming window.

Use the visual builder to edit the selected agent's draft.

1. Under **Tool permissions**, set order lookup and refund access independently. **No grant** removes the tool from both general lists, so an agent-specific grant can still allow it. **Explicit deny** overrides any grant.
2. Choose **Standard checks**, **Require review** or **Block** for each action category. These restrictions apply across the entire category and never grant access. Standard checks still enforce refund limits and the approval threshold.
3. Under **Order access**, expand **Shared** to restrict both actions or expand **Order lookup** or **Refund** to narrow one action. Choose **Only listed orders** and add individual IDs such as `ORDER-1024`. Use **Add denied order** to exclude an ID even if it appears on an allow list.
4. Set **Refund limits (USD)**. Daily and monthly limits must be positive. Leave the monthly limit blank to remove it. Set **Review above** to zero to require review for every permitted refund.
5. Preview the draft, enter a new version name and select **Publish policy** to activate it.

**Removing the last allowed order blocks every order in that list's scope.** To remove the allow list, choose **All orders** under Shared or **Use shared rules** under an individual action. Existing denials still apply. For example, leave Shared unrestricted and list only `ORDER-1024` under Refund to let a permitted agent look up other orders without refunding them.

Under **Agent-specific permissions**, choose **Allow** to grant the selected agent a tool that has **No grant** in the general rules. **Explicit deny** in either set of rules wins. **Use general rules** removes both agent-specific entries for that tool. The combined permission reflects only tool grants and denials. Preview a scenario to check the remaining policy rules.

The **Advanced JSON editor** shares the same draft. Use it for other tools or to inspect rules for other agents. Editing a visual field preserves unrelated rules. If incomplete JSON prevents the builder from displaying the controls, correct the draft in the JSON editor.

Under **Preview draft policy**, choose **Refund**, **Order lookup** or **Compare both**. Enter an order ID and, for refunds, a decimal amount. Select **Preview policy** to see each decision, explanation and reason code. For example, the [tool-specific order rules](#allow-status-checks-on-more-orders-than-refunds) allow a lookup for `ORDER-2000` while blocking a refund for that order.

Use **Duplicate** to copy a scenario and change the action, order or amount. Test up to 10 scenarios at once. For example, with a $100 review threshold and a $500 daily limit, try refunds of $100, $100.01 and $501 on a permitted order. With no other restrictions, the first is allowed, the second requires review and the third is blocked. The totals count individual actions, so **Compare both** contributes two results. **Remove** drops a scenario. Editing the draft or scenarios clears previous results.

Each action checks current tool registration independently against the same draft. An unavailable registration returns `UNREGISTERED_TOOL`. Scenarios do not accumulate spending across the run. Preview does not publish rules, retrieve order data, request approval or execute a tool. Execution rechecks access and spending. If a preview request fails, the dashboard identifies the scenario and withholds partial totals.

The **Credential status** panel shows the selected agent's stored scopes, UTC expiration and the time the gateway checked them. Use **Refresh status** after an external change or when the expiration time passes. **Legacy** means the agent has no stored grant or expiration. **Agent disabled** takes precedence over expiration. An active credential still requires policy authorization for each action.

The selected agent's **Refund budgets** panel shows successful refund spending, the active daily and monthly policy limits, and how much remains until each UTC reset. It includes successful refunds recorded earlier in the same period, including before a policy change. Use **Refresh budget** to read the latest figures. Organization admins can also read the same summary through `GET /api/v1/agents/{agent_id}/budget?organization_id=demo-org`.

Under **Open refund holds**, choose **View holds** to inspect the selected agent's pending reservations, oldest first. This list includes all dates, so older holds can fall outside the daily or monthly budget period. Switching agents clears the list. Viewing holds does not contact the payment provider or retry a refund.

For the same filtered list, call `GET /api/v1/refund-holds?organization_id=demo-org&agent_id=agent-permitted` with an administrator token. The gateway applies the optional exact agent ID before pagination. Omit it to see all open holds in the organization.

Open [Tools](http://localhost:3000/tools) with an organization admin token to inspect registered tools, versions, permission keys and side effects. Select **Disable tool** or **Enable tool**, enter a reason and confirm. Enabling a registration still requires an agent policy grant before use. The gateway blocks unsupported versions and prevents administrators from enabling them.

In a trusted Python operator process, read the same settings without changing any registration. Try the [local registry example](examples/read_tool_registry.py) with `python examples/read_tool_registry.py`.

```python
registry = client.organization_tools(admin_token=admin_token)
print(registry.version, registry.execution_paused)
for tool in registry.tools:
    print(tool.name, tool.tool_version, tool.active, tool.supported, tool.permission, tool.side_effect)
```

`registry.version` tracks organization settings. Each `tool_version` identifies a contract. Unsupported registrations remain visible with `None` for permission and side effect. The snapshot does not establish whether a specific agent can execute a tool.

**Changing a registration invalidates all unused approvals in the organization.** Existing reservations remain in place. If another administrator changes a registration, shared budget or pause state, refresh and review the latest settings before submitting again. In **Audit history**, filter by **Tool registration changed** to see the operator, reason and state transition.

Open **Emergency controls** with an organization admin token to see whether protected execution is paused. Enter a reason and confirm to pause or resume execution. The dashboard shows the latest control version, update time, operator, and reason returned by the gateway.

Open **Audit history** with an organization admin token to browse records in sequence order, filter by event type, and inspect stored payloads and hashes. **Verify audit chain** checks the full stored chain for the organization, regardless of the active filter.

Filter by **Agent registered** to see the original credential scopes and expiration. **Credential rotated** shows both the previous and replacement settings. These snapshots describe the grants at issuance. Check **Credential status** on the agent for current access. **Legacy credential with no stored grant** means the gateway found no previous grant at rotation. **Grant details unavailable** means the record lacks that information. Earlier records remain unchanged.

New refund requests show reviewers the tool version, side effect and reason for approval. Older requests show **Not recorded** for missing contract details. To trace an approved refund, filter audit history by **Approval consumed** and match the approval ID. Use that event’s decision ID to find the reservation or execution result. A reviewer’s approval alone does not mean the refund ran.

Open **Evaluations** with an organization admin token to run the 50-scenario synthetic refund suite. The report shows the dataset and contract, pass and fail counts, and expected and actual outcomes for each scenario. **Failed only** shows mismatches in status or reason code. The suite uses a temporary ledger, and the dashboard keeps the result for the current session.

Run `npm test` from `dashboard` to test the budget, emergency-control, audit, and evaluation features.

## Developer operations

Use the [trusted-host approval report](deploy/refund-monitor/README.md#pending-approval-monitoring) to monitor queue age, requests due within five minutes and missed checks without exposing request IDs or adding a gateway endpoint.

The [interactive API docs](http://localhost:8000/docs) expose these endpoints under **Developer infrastructure**. For the local demo, send `organization_id=demo-org` and authorize with the role's bearer token.

| Role | Endpoint | Operation |
| --- | --- | --- |
| Admin | `GET /api/v1/agents` | List agents and their active status |
| Admin | `GET /api/v1/agents/{agent_id}/credential-status` | Check credential status, assigned scopes and expiration without exposing the key or hash |
| Admin | `GET /api/v1/organizations/{organization_id}/tools` | Read the settings version, pause status and registered tool contracts |
| Admin | `PUT /api/v1/organizations/{organization_id}/tools` | Submit `registration_id`, `tool_version`, `expected_version` (the settings version), `active` and `reason` |
| Admin | `GET /api/v1/agents/{agent_id}/activity` | Page through an agent's verification, approval, execution, and credential activity |
| Admin | `POST /api/v1/agents/{agent_id}/rotate` | Replace the credential immediately and return the new secret once |
| Admin | `POST /api/v1/agents/{agent_id}/disable` | Revoke gateway access for an agent |
| Admin | `GET /api/v1/agents/{agent_id}/policies` | Inspect active and historical policy versions |
| Admin | `POST /api/v1/agents/{agent_id}/policies` | Publish a new version for one agent and retire its previous version |
| Admin | `POST /api/v1/agents/{agent_id}/policies/preview` | Try proposed rules against a synthetic action |
| Reviewer | `GET /api/v1/approvals` | List approval history |
| Reviewer | `GET /api/v1/approvals/{approval_id}` | Inspect the action and the policy version used to request approval |
| Reviewer | `POST /api/v1/approvals/{approval_id}/{review_action}` | Choose `approve` or `reject` with an optional `{"comment":"..."}` body |
| Admin | `GET /api/v1/audit/records` | Read redacted audit records ordered by sequence |

Call `client.audit_records(admin_token=..., after_sequence=0, limit=50)` from operator code. Pass the last returned sequence to fetch the next page. Keep the admin token in operator code, outside agent configuration.

Under **Agents & policies**, select an agent and expand **Agent activity** to see policy decisions, approvals, executions and credential changes. Use **Older** and **Newer** to move five records at a time. **Refresh activity** returns to the newest page. Rotating the credential or disabling the agent from this panel also reloads the newest page. Selecting another agent closes the history.

Use **Activity type** and **Activity tool** together to find, for example, refund approvals. Changing a filter returns to the newest matching page. Choosing **Credential changes** clears and disables the tool filter because these events have no tool. Refresh keeps the selected filters.

The activity endpoint returns newest records first and accepts `limit` (1–100) and `offset`. Optional `kind` values are `verification`, `approval`, `execution` and `credential`. The optional `tool_name` matches an exact tool name. The gateway applies both filters before pagination. Each entry includes its source record ID, type, timestamp, and outcome. Tool-related entries also include the tool name. Approval entries show the stored status at the time the page is read. Activity summaries omit request parameters and credentials.

Newly registered and rotated credentials default to a 24-hour lifetime and both `verify` and `execute` scopes. To issue a one-hour advisory credential, send `{"scopes":["verify"],"expires_in_hours":1}` as the rotation body or as `credential_options` in the registration body. Lifetimes range from 1 to 720 hours. Agent policies still control which tools and actions the agent can use. Existing credentials retain their previous behavior until an admin rotates or disables them.

For a **simulation-only credential**, send `{"scopes":["simulate"],"expires_in_hours":1}` as the rotation body or as `credential_options` at registration. This allows policy dry runs for orders and refunds. The gateway rejects recorded verification, order reads, approval requests, refunds and retrieval of cached execution results with that key.

In **Agents & policies**, choose **Register agent** or select an agent and choose **Rotate credential**. Set **Credential access** and a lifetime of 1–720 whole hours. Registration defaults to **Verify and execute** for 24 hours. Rotation requires a fresh access choice and starts at 24 hours. Check the agent, scopes and lifetime in the confirmation before replacing the key.

Choose **Simulation only** for dry runs, **Verify only** to also record advisory decisions, or **Execute only** for protected actions without either policy check endpoint. **Simulate and execute** permits dry runs and protected actions without advisory verification. Execution always rechecks policy. Deploy the gateway with `simulate` scope support before selecting either option that explicitly requests it.

When rotating through the API, specify the restricted scope on every rotation. Omitting options restores the default `verify` and `execute` scopes.

### Check credential expiration from a trusted host

From `backend`, set `VERITYGRID_DATABASE_URL` to the intended database and run the read-only check for one organization.

```sh
python -m app.credential_report --organization example-org --confirm-organization example-org
```

The JSON report counts active agents, expired credentials, credentials expiring within 24 hours and legacy agents with no stored grant. Disabled agents are excluded. The gateway counts an expiration exactly at check time as expired and includes the full 24-hour endpoint in `expiring_24h`.

Exit code 3 means at least one credential has expired or expires within 24 hours. Exit code 0 means neither condition applies. Legacy agents alone do not trigger code 3. Other exit codes indicate a failed check. No credentials are changed.

Optionally add `--metrics-dir /var/lib/veritygrid/credential-metrics` to publish `veritygrid_credentials.prom` for the Prometheus node exporter textfile collector. Use an existing restricted directory and a dedicated scrape target per organization. The five gauges use the prefix `veritygrid_credentials_` followed by `active_agents`, `expired`, `expiring_24h`, `legacy` and `last_check_timestamp_seconds`. Neither output includes agent or organization IDs. Successful checks, including code 3, replace the snapshot atomically. Monitor snapshot age because a failed check leaves the previous file in place.

See the [credential alert rules and local delivery rehearsal](deploy/refund-monitor/README.md#credential-expiration-alerts) to check upcoming expirations, expired credentials and missed reports.

### Try a proposed policy

With the backend running, open the verification playground and enter the configured demo admin token. Run the prefilled refund example for an `ALLOW` decision, then try `150.00` for `REQUIRE_APPROVAL` or `501.00` for `BLOCK`. The results show the policy engine's explanation and reason codes. [Verification Playground](http://localhost:8000/playground)

In **Developer infrastructure**, open the policy preview route and choose **Try it out**. Use `agent-permitted` as the agent ID and this request body.

```json
{
  "tool": "issue_refund",
  "parameters": {"order_id": "ORDER-1024", "amount": "50.00"},
  "rules": {
    "allow_tools": ["issue_refund"],
    "deny_tools": [],
    "daily_limit": "200.00",
    "approval_threshold": "100.00"
  }
}
```

The example returns `ALLOW`. Change the amount to `150.00` for `REQUIRE_APPROVAL` or `201.00` for `BLOCK`. Preview evaluates the proposed rules without changing them, creating approval or audit records, or dispatching a tool. Preview and advisory verification check the proposed amount against the policy ceilings. Protected execution also checks accumulated spending and current order state.

To apply the rules, send `{"version":"refund-v2","rules":{...}}` to the policy publication endpoint. Use a unique version per organization. Later versions apply to new executions, and prior approvals require a new request after a policy or credential change.

### Restrict tools by side effect

Add `"effect_rules": {"financial": "REQUIRE_APPROVAL"}` to the rules above to require review even for the `50.00` refund. Preview returns `EFFECT_APPROVAL_REQUIRED` when the ordinary evaluator would allow it. Only execution opens a request. Change the rule to `"BLOCK"` to stop new financial actions, including approved actions awaiting execution.

The keys `read_only`, `write` and `financial` match the exact class assigned by the server registry. A `write` rule does not cover `financial`. The only accepted values are `BLOCK` and `REQUIRE_APPROVAL`. Omitting a class leaves its existing checks intact. An effect rule cannot grant tool access, make invalid inputs valid, bypass limits or authorize an unsupported version.

Upgrade every gateway before publishing a policy with these rules. Older gateways reject unknown policy fields. Completed retries still return recorded results, and existing reservations retain their recovery path.

### Restrict access to specific orders

Add `"allow_orders": ["ORDER-1024"]` to the proposed rules above. Preview with `ORDER-1024` to test the normal refund policy, then try `ORDER-2000` to see `UNAUTHORIZED_RESOURCE`. Publish the rules to apply the restriction to advisory verification and new executions for that agent.

Use `deny_orders` to explicitly block orders. An order in both lists returns `EXPLICIT_RESOURCE_DENY`. Omitting `allow_orders` or setting it to `null` preserves the existing unrestricted order scope, while an empty list permits no orders. Both lists accept exact, case-sensitive identifiers in the form `ORDER-` followed by 1 to 12 ASCII digits. Tool permissions, emergency controls, budgets, and approval requirements still apply.

### Allow status checks on more orders than refunds

Use this `rules` object in policy preview for an agent with both tools registered. It permits status checks on both orders. Only `ORDER-1024` is eligible for refunds, subject to the normal spending and approval checks.

```json
{
  "allow_tools": ["get_order_status", "issue_refund"],
  "deny_tools": [],
  "allow_orders": ["ORDER-1024", "ORDER-2000"],
  "tool_order_scopes": {
    "issue_refund": {"allow_orders": ["ORDER-1024"]}
  },
  "daily_limit": "200.00",
  "approval_threshold": "100.00"
}
```

Run `python examples/read_policy.py` to preview both tools on `ORDER-2000` without changing the active policy. The proposed policy returns `ALLOW` for the lookup and `BLOCK` for a $5 refund.

Each entry under `tool_order_scopes` accepts `allow_orders` and `deny_orders`. An order must appear in every applicable non-null allow list. A denial in either list wins. Omitting a tool leaves its shared order rules intact. Only `get_order_status` and `issue_refund` are valid keys. A scope never grants tool access.

Upgrade every gateway before publishing these rules. Older versions reject the new field. Order reads recheck the current scope on every attempt. Exact retries of completed refunds return the recorded result.

### Set a monthly refund limit

Add `"monthly_limit": "750.00"` to the refund policy and publish it for the agent. The monthly limit applies across all orders for that agent within its organization. The gateway adds the proposed refund to successful refunds in the current UTC calendar month and returns `MONTHLY_LIMIT_EXCEEDED` if the total would exceed the limit. An exact total of `750.00` is permitted when the other checks pass. Successful refunds already recorded for the month count when the limit is introduced or changed.

Monthly spending resets at midnight UTC on the first day of each month. Failed or blocked refunds add no spending. An exact retry of a completed refund returns its stored result without consuming the budget again. The daily limit still applies, and human approval cannot override either budget. Omit `monthly_limit` or set it to `null` to leave the monthly limit disabled.

### Organization-wide refund budgets

An organization admin can use `GET /api/v1/organizations/{organization_id}/budget` to inspect shared daily and monthly spending, reservations, remaining amounts and UTC reset times. Use `PUT` on the same endpoint to replace both limits. For example, this body caps all agents together at $500 per day and $2,000 per month.

```json
{"daily_limit":"500.00","monthly_limit":"2000.00","reason":"Set team refund allowance"}
```

Both fields are required. Set either to `null` to disable that cap. Both start disabled. Changes are audited and invalidate prior approvals through the organization control version. Existing successful refunds and open holds count in their original UTC periods. The gateway enforces agent limits first, then returns `ORGANIZATION_DAILY_LIMIT_EXCEEDED` or `ORGANIZATION_MONTHLY_LIMIT_EXCEEDED` if the proposed total exceeds a shared cap. Apply Alembic revision `0007` before starting the updated backend on PostgreSQL. SQLite upgrades at startup.


## Organization emergency controls

An administrator can stop new protected tool actions for their organization. Use the admin bearer token for that organization.

| Method and route | Operation |
| --- | --- |
| `GET /api/v1/organizations/{organization_id}/controls` | Read the pause status, control version, last update, operator ID, and reason |
| `POST /api/v1/organizations/{organization_id}/pause` | Pause new protected execution |
| `POST /api/v1/organizations/{organization_id}/resume` | Restore normal policy evaluation |

Both POST routes require a JSON body with a nonblank `reason` of up to 1,000 characters. The reason is stored in the audit trail, so keep passwords, tokens, and sensitive incident details out of it. A state change increments the version and appends an audit event in the same transaction. Repeating the current state returns the existing control without changing its metadata or adding an event.

While paused, new protected executions and advisory verification return `BLOCK` with `ORGANIZATION_PAUSED`. An authenticated agent with execution scope can still retrieve an exactly matching stored execution result using the original idempotency key. The gateway does not dispatch the tool on that retry. Any pause or resume invalidates outstanding approvals issued under the previous version. Approvals created before this feature also require a new request and review. Historical approval records remain visible.

Missing or unreadable control state blocks new actions with `ORGANIZATION_CONTROL_UNAVAILABLE` when the rest of the database is available. Control endpoints return HTTP 503 for an existing organization with unavailable state. Policy preview still evaluates proposed rules independently and makes no changes.

### Run the emergency pause demo locally

From the repository root, use a development shell with the deployment identity, database, and Redis settings unset. Run on loopback with a fresh SQLite file.

```powershell
Set-Location backend
python -m pip install ".[test]"
$dbPath = (Join-Path ([System.IO.Path]::GetTempPath()) "veritygrid-pause-$([guid]::NewGuid()).db").Replace('\', '/')
$env:VERITYGRID_DATABASE_URL = "sqlite:///$dbPath"
$env:VERITYGRID_DEMO_ADMIN_TOKEN = "synthetic-admin-pause-demo-123456789"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In a second PowerShell window, use the same demo admin token. The first refund succeeds. The pause blocks a different refund while the completed retry returns its original result. Resuming lets the second refund proceed under its existing policy.

```powershell
$base = "http://127.0.0.1:8000/api/v1"
$controls = "$base/organizations/demo-org"
$admin = @{ Authorization = "Bearer synthetic-admin-pause-demo-123456789" }
$action = @{
  organization_id = "demo-org"
  agent_id = "agent-permitted"
  session_id = "pause-demo"
  credential = "demo-permitted-key-123456"
  tool_name = "issue_refund"
  parameters = @{ order_id = "ORDER-1024"; amount = "50.00" }
  idempotency_key = "pause-demo-first"
}
$first = $action | ConvertTo-Json -Depth 4
Invoke-RestMethod $base/execute -Method Post -ContentType application/json -Body $first
Invoke-RestMethod $controls/controls -Headers $admin
Invoke-RestMethod $controls/pause -Method Post -Headers $admin -ContentType application/json -Body '{"reason":"Synthetic pause drill"}'
$action.parameters.amount = "75.00"
$action.idempotency_key = "pause-demo-second"
$second = $action | ConvertTo-Json -Depth 4
Invoke-RestMethod $base/execute -Method Post -ContentType application/json -Body $second
Invoke-RestMethod $base/execute -Method Post -ContentType application/json -Body $first
Invoke-RestMethod $controls/resume -Method Post -Headers $admin -ContentType application/json -Body '{"reason":"Synthetic drill complete"}'
Invoke-RestMethod $base/execute -Method Post -ContentType application/json -Body $second
Invoke-RestMethod "$base/audit/verify?organization_id=demo-org" -Headers $admin
```

### How refund controls interact

For protected execution, the gateway authenticates the agent, checks its execution scope, and applies configured rate limits before looking up the idempotency key. An exactly matching completed request returns its stored result without dispatch or additional spending. Reusing a key with a different action or agent returns `IDEMPOTENCY_CONFLICT`.

For a new action, emergency controls are checked before tool and order policy. Explicit tool and order denies take precedence over their corresponding allow lists. A policy block takes precedence over an approval, and a pause or resume invalidates approvals issued under an earlier control version.

The policy also checks the refund amount against the daily ceiling and then the monthly ceiling before deciding if human approval is required. For protected execution, after any required approval is validated, the gateway checks cumulative daily spending before cumulative monthly spending. A budget block leaves the approval unconsumed and prevents tool dispatch.

## Tool registry

The gateway resolves the organization's active `RegisteredTool` by exact tool name and version against the server-owned [tool registry](backend/app/tool_registry.py). The only supported contract is `issue_refund` version `1`. It declares a financial side effect and binds to the existing refund gateway. Its inputs are exactly `order_id` and a positive decimal string `amount`. The original strings remain part of approval and retry matching.

The tool name is the permission key in organization and agent policies. A registration alone grants no access. Explicit denials take precedence. Preview, verification and new execution decisions return `UNREGISTERED_TOOL` for disabled, unknown or unsupported registrations. Before upgrading, check that active refund registrations use the exact version string `1`. Investigate any other version before changing it. A tool version change affects pending approvals.

No migration or client change is required for existing version 1 refunds. Contracts are defined in server code. Callers cannot register adapters or select executable code. Completed retries and outstanding downstream reservations retain their existing recovery paths.

## Versioned task contracts

Use an organization admin token to read the first task contract through `GET /api/v1/task-contracts/synthetic-refund/versions/1?organization_id=demo-org`. The response includes the expected outcome schema, evidence reference schema, and checks defined for that version. Unknown versions return HTTP 404.

Version 1 describes a successful synthetic refund. The expected outcome contains an `order_id` and a positive decimal-string `amount`. The evidence reference contains the UUID of a gateway execution record. The contract requires a successful `issue_refund` record for the same organization, agent, order, and decimal amount. A caller-supplied success flag is insufficient evidence.

To verify a completed refund, copy the `execution_id` returned by `POST /api/v1/execute`. An exactly matching execution retry returns the same ID. In Swagger, use the organization admin token and call `POST /api/v1/task-contracts/synthetic-refund/versions/1/verify?organization_id=demo-org` with the agent and expected outcome.

```json
{
  "agent_id": "agent-permitted",
  "expected_outcome": {"order_id": "ORDER-1024", "amount": "50.00"},
  "evidence_reference": {"execution_id": "00000000-0000-0000-0000-000000000000"}
}
```

Replace the example UUID with the returned ID. A match returns `VERIFIED` with `EVIDENCE_MATCHED`. Valid requests with missing, unsuccessful, malformed, or conflicting evidence return `NOT_VERIFIED` with a reason code. Evidence for a different organization or agent is treated as missing. Verification reads the ledger without dispatching a tool or changing spending or approvals. A match establishes that the referenced record satisfies the expected outcome. Version 1 allows the same record to be checked again.

### Run the refund evaluation

From the `backend` directory, run `python -m app.evaluation`. The runner uses an isolated, in-memory SQLite ledger with 50 synthetic scenarios. It calls the same verifier as the API without starting Uvicorn or connecting to your application database.

The JSON report includes the dataset identifier (`synthetic-refund-expanded-v1`), the contract version, pass and fail counts, and each scenario's expected and actual status and reason code. The command exits with status 1 if either field differs. Scenarios cover amount and order ID boundaries, outcome mismatches, tenant and agent scoping, execution status, and malformed ledger evidence.

### Benchmark refund policy decisions

From the `backend` directory, run `python -m app.benchmark`. It runs 22 synthetic policy scenarios with one warm-up call and 100 timed calls per scenario. Latency measures the policy engine call, including policy validation. Gateway authentication, database access, accumulated spending, and the approval lifecycle are outside this benchmark.

The JSON report counts an `ALLOW` on any other expected decision as a false allow, and a `BLOCK` on any other expected decision as a false block. Approval accuracy is the share of calls that correctly required approval or correctly did not require it. The report also counts missed and unnecessary approvals, shows expected versus observed decision counts, and gives median, p95, and maximum latency in milliseconds. The command exits with status 1 if any decision differs from the expected result.

### Local gateway load baseline

From `backend`, run one command at a time in a fresh Python process with the backend dependencies installed.

```shell
python -m benchmarks.local_load metrics --rows 10000 --rounds 20
python -m benchmarks.local_load simulate --agents 10
python -m benchmarks.local_load verify --agents 10
```

The harness clears inherited VerityGrid settings in its process and uses a temporary SQLite database. HTTPX calls the application in process. No remote target, external adapter or real payment is involved. Start at 10 agents and increase to 50 and 100 only if the previous run succeeds and local capacity permits. Use `--rounds` for repeated bursts. A nonzero exit means a request or evidence check failed.

The [baseline results](IMPLEMENTATION_PLAN.md#phase-144-local-performance-baseline) include the workload limits, unexpected errors and latency distribution. Do not interpret these short bursts as sustained production throughput.

## Durable execution intents

The gateway commits a tenant-scoped intent for an authenticated request before attempting a synthetic refund. The intent binds the idempotency key to the agent and a fingerprint of the action. After reacquiring the write lock, the gateway rechecks the credential, current policy, emergency controls, approval, and budget. It links the intent to the execution result in the same transaction that commits the refund ledger and audit record.

If that second transaction fails, retry with the same idempotency key, session, tool, and parameters. An identical completed retry returns the stored execution ID and current result, including any confirmed late failure. A different action cannot reuse a key with a pending intent or stored result. A normally blocked request releases its intent. If concurrent requests race with that release, the gateway can return `EXECUTION_INTENT_UNAVAILABLE` and the caller can retry the original request.

Revision `0003` creates the intent table. Apply the migration on PostgreSQL before starting the updated gateway. SQLite applies the upgrade at startup and preserves existing audit data, execution results, and emergency state. Upgrade all gateway replicas before relying on intent tracking. This flow applies to the synthetic refund tool, whose result is committed in the local ledger.

### Downstream refund reconciliation

The gateway's `RefundAdapter` interface lets a test supply a simulated downstream service through `app.state.downstream_refunds`. The default application continues to use its local synthetic refund tool. Apply revision `0004` before using the new gateway with PostgreSQL. SQLite creates the reservation table on startup.

Before contacting an adapter, the gateway commits a reservation and a stable operation ID. The adapter must use that ID as its downstream idempotency key and support looking up the outcome. It must return a terminal failure only if it can confirm no refund occurred. Use a distinct adapter ID per downstream account and preserve that ID across restarts.

### Trusted refund adapter configuration

Server code binds a refund adapter to the exact `REFUND_V1` contract. Set `contract = REFUND_V1`, provide callable `submit` and `lookup` methods and declare both of the following capabilities. Use an account identifier of 1–100 ASCII letters, digits or `_.:-`, beginning with a letter or digit. Keep credentials out of the identifier.

| Deduplication declaration | `supports_recovery_replay` | Behavior |
| --- | --- | --- |
| `Idempotency.BOUNDED` | `False` | Initial submission and lookup only, as in the Stripe test fixture |
| `Idempotency.HOLD_LIFETIME` | `False` | Initial submission and lookup only |
| `Idempotency.HOLD_LIFETIME` | `True` | Also permits an authorized manual replay with the original operation ID, as in the local sandbox |

Update injected test adapters before upgrading the gateway. Missing or inconsistent write configuration returns `INVALID_ADAPTER_BINDING` before approval consumption or reservation. Once the hold is committed, an unavailable adapter or ambiguous outcome leaves it pending. Restore the matching account and contract for lookup. Never change accounts or deduplication semantics under an existing adapter ID. An ordinary agent retry only looks up an existing hold.

An ambiguous result returns `PENDING`. Retry the exact request with the original idempotency key to look up the outcome. A lookup that returns no terminal result leaves the reservation open. It never triggers another submission. A confirmed success converts the reservation to ledger spending, and a confirmed failure releases the hold. The budget panel includes unresolved holds in remaining budget and shows them separately from posted spending.

A pause blocks new reservations. Requests admitted before the pause may already be in flight, and the gateway can still reconcile them while paused.

### Run the external refund sandbox locally

The optional adapter sends authorized synthetic refunds to a separate process on `127.0.0.1:8765`. It uses a dedicated SQLite ledger and never contacts a payment provider. With both sandbox variables unset, the gateway continues to use its built-in simulator. Partial configuration or sandbox settings alongside deployment operator identities stop startup.

Use two PowerShell windows on a trusted development machine. In each, start in `backend` with the backend installed and the same fresh 64-character hexadecimal token in `VERITYGRID_SANDBOX_TOKEN`. Generate the token once with a password manager or Python's `secrets.token_hex(32)`. Keep it out of agent environments. Use separate files for the gateway and sandbox databases.

In the first window, start the service and note the printed ledger UUID.

```powershell
python -m app.refund_sandbox --database refund-sandbox.db
```

In the second window, configure the gateway with that UUID. Use a fresh demo gateway database for the first run. Set your demo admin token before startup if you want to test operator recovery.

```powershell
$env:VERITYGRID_SANDBOX_LEDGER_ID = Read-Host "Sandbox ledger UUID"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Use the Python SDK example above with `agent-permitted`. The first `50.00` refund for `ORDER-1024` should succeed. Try `5.00` for `ORDER-2000` with a new key to exercise a terminal `SANDBOX_DECLINED` failure. An exact retry of either completed action returns the original execution.

To exercise recovery, stop the sandbox and submit a new eligible refund. The gateway returns `PENDING` and reserves the amount. Restart the sandbox with its original file and token. An exact agent retry only looks up the operation. If the sandbox never received it, an admin can replay it using the hold workflow below. Preserve both databases across restarts. A new sandbox file gets a different ledger ID and cannot resolve the old holds.

### Check Stripe test-mode refund behavior

The Stripe check runs separately from the server. The HTTP gateway never enables Stripe from environment variables. Offline tests inject `StripeTestRefundAdapter` for the single fixture `demo-org` / `ORDER-1024`. From `backend`, run `python -m pytest -q tests/test_stripe_test_refunds.py tests/test_refund_gateway.py -k stripe`. These tests simulate Stripe responses and need no keys.

To check the provider itself, use a dedicated [Stripe sandbox](https://docs.stripe.com/keys) and a fresh, captured USD payment made with Stripe's standard [Visa test card ending in 4242](https://docs.stripe.com/testing). Use a separate shell with the backend installed and supply these variables through your local secret manager.

| Variable | Value |
| --- | --- |
| `VERITYGRID_STRIPE_TEST_KEY` | A test key with charge read and refund read/write access. Only `sk_test_` and `rk_test_` keys are accepted. |
| `VERITYGRID_STRIPE_TEST_CHARGE` | The payment's `ch_` charge ID. Reserve that charge exclusively for this check. |

Run the following once from `backend`. **This creates a test refund in Stripe.** It submits two identical one-cent refund requests with the same operation ID. The check requires the same refund ID from both requests, one matching refund in the [charge's refund list](https://docs.stripe.com/api/refunds/list), and exactly one cent refunded on the charge.

```powershell
python -m app.stripe_test_refunds --submit-test-cent --json
```

Save the JSON output in your private test log. It includes the check name, Unix timestamp, refund ID, amount and currency. All probe modes accept `--json`. A failed check exits nonzero without a success record. Compare the refund ID from `idempotency` with the later `aged_lookup` record. The delayed failure lookup verifies provider status only. Signed webhook delivery requires separate evidence.

After a timeout or for later verification, use the read-only command with the same test charge. It looks up the operation and checks the amount. It cannot prove that Stripe returned the same ID to both submissions if either response was lost. Use a fresh charge for a new submission experiment.

```powershell
python -m app.stripe_test_refunds
```

The adapter keeps operator replay disabled because [Stripe v1 idempotency keys can expire after 24 hours](https://docs.stripe.com/api/idempotent_requests). Missing, incomplete, ambiguous, or pending results leave the gateway hold open. A passing sandbox check covers immediate retries on this fixture only. [Stripe documents asynchronous failures](https://docs.stripe.com/testing#refunds) that can follow initial success. Live payments remain disabled.

#### Check an older refund or a delayed failure

If you used the payment helper, run the following from `backend`. **Keep the flag on each command.** Running the helper without a flag can create a new payment.

```powershell
python -m app.stripe_sandbox_check --status
```

This reads `~/.veritygrid/sandbox/visa4242.json` locally and displays the 24-hour eligibility time or the first successful aged lookup. It never requests credentials or contacts Stripe. Restore the original record if it is missing.

Once eligible, verify the original refund in a private terminal.

```powershell
python -m app.stripe_sandbox_check --check-aged
```

This checks eligibility again before prompting for a test key if `VERITYGRID_STRIPE_TEST_KEY` is unset. It uses only GET requests. The one-cent refund must match the saved charge, operation, receipt ID and creation timestamp. A successful check records `aged_lookup` in the private file. Keep this file out of source control.

For a manually configured charge, once the 4242 refund is at least 24 hours old, run `python -m app.stripe_test_refunds --check-aged` with the same charge configured. This uses only GET requests and checks the provider's creation timestamp against the local clock. A pass demonstrates lookup after 24 hours. It cannot establish whether Stripe has deleted a particular idempotency key.

For a delayed failure, set `VERITYGRID_STRIPE_TEST_CHARGE` to a separate, fresh, captured USD charge made with Stripe's [asynchronous failure fixture](https://docs.stripe.com/testing#refunds) ending in 5126. **The first command creates one test refund.** Keep the printed refund ID. After a few minutes, use the second command with that ID.

```powershell
python -m app.stripe_test_refunds --submit-failure-cent
python -m app.stripe_test_refunds --check-failure re_REPLACE_WITH_PRINTED_ID
```

The read-only check requires the same charge, refund ID, operation metadata, and one-cent amount with status `failed`. If the transition has not occurred, repeat only the check. If the submission response was lost, inspect the test charge in Stripe before taking further action. These commands run independently of the gateway ledger.

#### Receive signed Stripe test failures

The optional receiver stores failure notifications for manual or monitored review. It is disabled by default and refuses deployment mode. SQLite initializes the inbox on startup. Apply Alembic revision `0007` before using it on PostgreSQL. Use the same gateway database for the server, processing command, and monitor.

1. Prepare a fresh test charge ending in 5126 as described above. Before submitting the test refund, use the [Stripe CLI](https://docs.stripe.com/cli) in your sandbox to forward snapshot events to the local backend.

   ```powershell
   stripe listen --events=refund.failed,refund.updated --forward-to http://127.0.0.1:8000/api/v1/webhooks/stripe-test
   ```

2. In the backend shell, set `VERITYGRID_STRIPE_TEST_WEBHOOK_SECRET` to the listener's signing secret and `VERITYGRID_STRIPE_TEST_CHARGE` to the charge ID. Keep the Stripe API key out of this process. From `backend`, run `python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`.
3. In an operator shell, configure the same charge and a test API key. Run `python -m app.stripe_test_refunds --submit-failure-cent` **once** on the unused charge. Skip submission if a refund is already in progress.
4. After the failure notification arrives, list pending event IDs and process the relevant ID from `backend`.

   ```powershell
   python -m app.process_stripe_events --pending
   python -m app.process_stripe_events --process evt_REPLACE_WITH_EVENT_ID
   ```

The receiver checks the [Stripe signature](https://docs.stripe.com/webhooks#verify-webhook-signatures) against the original request bytes and accepts deliveries within five minutes of the local clock. A 204 response acknowledges a queued, duplicate, or unrelated notification. It does not confirm a refund failure.

The processing command uses read-only Stripe calls. `PROBE_CONFIRMED` verifies the standalone 5126 test without changing spending. `FAILURE_RECORDED` means a matching gateway execution has a recorded failure. Only injected tests currently create gateway Stripe executions. `PENDING` (exit code 2) means local or provider evidence was insufficient. Check the configured charge and retry processing later. Provider or configuration errors return exit code 1. Never resubmit a refund to process a notification.

For an offline check, run `python -m pytest -q tests/test_stripe_events.py tests/test_refund_gateway.py -k "stripe or sqlite_upgrade"` from `backend`.

### Recheck a posted refund

An organization admin can recheck a completed refund when its execution has a stored provider receipt. Send `POST /api/v1/refund-executions/{execution_id}/reconcile?organization_id=<organization>` with an admin bearer token and a body such as `{"reason":"Investigate a delayed decline"}`. The gateway takes the receipt ID from the original execution. It never submits funds during this check and can check while execution is paused.

| `reconciliation_status` | Effect |
| --- | --- |
| `CONFIRMED` | The provider still reports success. |
| `UNCONFIRMED` | The receipt is unavailable, ambiguous, or mismatched. Existing spending stays posted. |
| `CORRECTED` | A matching failure changes the existing execution to `FAILED`. Spending, remaining order value, and task verification reflect that change. The gateway preserves the original result and appends an audit event in the same transaction. |
| `ALREADY_FAILED` | The execution already failed. A stale success cannot reverse that failure. |

The route returns 404 for missing or out-of-scope receipts, including older executions without stored receipt IDs, and 409 if the original adapter is unavailable. The local HTTP sandbox supports rechecks. Stripe remains confined to standalone checks and injected tests. Use the hold workflow below for a pending operation without a posted execution.

### Monitor unresolved refunds and signed events

From `backend`, point `VERITYGRID_DATABASE_URL` at the same demo ledger as the gateway. Start the updated gateway once to upgrade SQLite, or run `python -m alembic upgrade head` for PostgreSQL. Run the monitor in a trusted operator shell. It refuses deployment mode and never submits or replays a refund.

```powershell
python -m app.refund_monitor --status
python -m app.refund_monitor --run-once sandbox --limit 10
python -m app.refund_monitor --watch stripe-test --review-after-hours 24
```

| Mode | Scope |
| --- | --- |
| `--status` (default) | All open demo holds and pending test events. Reads the database without provider calls or retry changes. |
| `--run-once sandbox` | Checks due holds for the configured local sandbox token and ledger UUID. |
| `--run-once stripe-test` | Checks due holds and signed events for the configured Stripe test key and charge. Only receipt lookups are allowed. |
| `--watch sandbox` or `--watch stripe-test` | Repeats the selected pass, waiting 60 seconds between passes. Stop with Ctrl+C. |

Each pass prints one JSON report with counts, checked IDs and outcomes, and a sample of the oldest items. The default limit is 20 and the allowed range is 1–100. A worker report covers only its configured ledger or charge. Run `--status` to find work left behind by a configuration change.

The monitor checks the earliest due items first. An unresolved item becomes eligible again after 5, 10, 20, 40, then 60 minutes on successive attempts. The gateway stores the next check time before contacting the provider, so restarting the worker does not reset the schedule. A crash can postpone a check until that time. Manual lookups remain available.

The report shows `CLEAR` for an empty queue, `PENDING` for younger items, or `REVIEW` if any item is at least 24 hours old by default. Single passes exit with code 2 for review, 1 for configuration or database errors, and 0 otherwise. Watch mode continues reporting review items. No external alert service is configured.

Each sampled item in `oldest` has a `review_action`. It stays `null` until the review age. The action identifies which records to investigate. A timeout or missing record alone cannot establish that a refund failed.

| Review action | Operator procedure |
| --- | --- |
| `CHECK_STRIPE_OPERATION` | Match the hold ID to the original test charge and operation metadata. Use [hold reconciliation](#recover-an-unresolved-refund-hold) for a fresh lookup. If the operation remains missing or ambiguous, escalate to the Stripe sandbox owner with the operation ID and audit history. Never replay a Stripe hold. |
| `VERIFY_STRIPE_EVENT` | Locate the signed event by ID and check its charge, receipt, operation and amount against the original execution or test probe. Run the [signed event processor](#receive-signed-stripe-test-failures) for that ID. If verification still fails, leave the event pending and ask the integration owner to investigate the mismatch. |
| `CHECK_SANDBOX_LEDGER` | Have the sandbox owner confirm the original ledger identity and continuity, then reconcile the operation. If the ledger was replaced or lost, restore it before considering [manual recovery](#recover-an-unresolved-refund-hold). |
| `IDENTIFY_ADAPTER` | Ask the gateway owner to identify the original adapter and its recovery guarantees from the hold and audit records before attempting recovery. |

If the provider cannot confirm an outcome, keep the reservation and original operation ID open for review. Never issue a replacement refund under another key. The monitor continues scheduled lookups and never performs these escalation steps automatically.

### Supervise demo refund checks on Linux

For a fresh, isolated Ubuntu VM with a synthetic ledger and a persistent Alertmanager inbox, use the [demo VM instructions](deploy/refund-monitor/README.md). The manual instructions below are for a demo host with an existing gateway database and monitoring stack.

The optional [systemd units and Prometheus rules](deploy/refund-monitor/) run one worker per host. The timer starts a pass at boot and waits one minute after each completed or failed pass. The service limits each pass to five lookups and stops it after three minutes. Exit code 2 is an expected review outcome. The timer retries on the next interval. The monitor still refuses deployment mode.

1. Install the project in `/opt/veritygrid` with backend dependencies in `/opt/veritygrid/.venv`. Use a dedicated `veritygrid` account with access to the upgraded gateway database. Keep the database outside home and temporary directories. For SQLite the account needs write access to the database directory.
2. Create root-only `/etc/veritygrid/refund-monitor.env` with the same explicit `VERITYGRID_DATABASE_URL` as the gateway. Set `REFUND_ADAPTER=stripe-test` and the matching `VERITYGRID_STRIPE_TEST_KEY` and `VERITYGRID_STRIPE_TEST_CHARGE`, or set `REFUND_ADAPTER=sandbox` and the local sandbox ledger ID and token. Use a dedicated demo database only.
3. Run these commands from the repository root on the demo host.

```sh
sudo install -m 0644 deploy/refund-monitor/veritygrid-refund.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now veritygrid-refund.timer
systemctl list-timers veritygrid-refund.timer
sudo journalctl -u veritygrid-refund.service -n 20
```

4. Configure node exporter's `--collector.textfile.directory=/var/lib/veritygrid-metrics` and scrape it under the Prometheus job name `veritygrid-refunds`. Add `alerts.yml` to Prometheus `rule_files` and route the two alerts through your Alertmanager receiver. Run `promtool test rules alerts.test.yml` from `deploy/refund-monitor` to test locally.

The worker atomically replaces `veritygrid_refund.prom` after each pass. The file contains only counts and a completion timestamp. Counts cover the entire demo database, including older charges and ledgers. The JSON worker report remains adapter-specific and the service discards it to keep item IDs out of the journal. Use `--status` for investigation. Give only one worker write access to the metrics directory so a healthy worker cannot mask a stopped one.

- **VerityGridRefundReviewRequired** fires when any item reaches the review threshold. Follow the review actions above.
- **VerityGridRefundMonitorStale** fires after two minutes of missing metrics or a missing scrape job, or when the last completed pass exceeds five minutes of age for two minutes. Check the timer, service logs, database and exporter. A completed pass can still have unresolved provider lookups.

Before relying on notifications, stop the timer on an isolated demo host, confirm alert delivery, restart the timer and verify recovery. Disable the timer with `sudo systemctl disable --now veritygrid-refund.timer` and remove its scrape and alert configuration when retiring the demo.

#### Test alert delivery locally

On Ubuntu with Python 3.11+ and the `prometheus`, `prometheus-node-exporter` and `prometheus-alertmanager` packages available, run this from the repository root.

```sh
python3 deploy/refund-monitor/check_delivery.py
```

The drill uses the worker's metrics writer and the repository's alert rules. It starts temporary processes on loopback ports with separate storage and a local webhook. It needs no Stripe key, gateway database or configured notification receiver.

The first snapshot contains one overdue hold and a ten-minute-old heartbeat. After both alerts reach the webhook, the drill publishes a fresh snapshot with no holds. Expect a `firing` and a `resolved` line for each alert. Allow about three minutes for the real two-minute stale check and notification delivery. A missing notification or failed process produces a nonzero exit code.

This exercises the path from snapshot publication through Alertmanager. Test the deployed timer and actual notification receiver separately using the procedure above.

### Recover an unresolved refund hold

Use an organization admin bearer token and pass `?organization_id=<organization>` on each request. List open holds with `GET /api/v1/refund-holds`. The gateway applies the optional `agent_id` filter before `limit` and `offset`.

In a trusted operator process, use the Python SDK to read one page across the configured organization. The agent configured on the client does not narrow this list.

```python
holds = client.list_refund_holds(admin_token=admin_token, limit=25, offset=0)
for hold in holds:
    print(hold.agent_id, hold.amount, hold.reserved_at)

agent_holds = client.list_refund_holds(admin_token=admin_token, agent_id="agent-permitted")
```

Use a gateway that supports agent filtering for the second call. Older gateways may ignore the filter. The SDK raises `VerityGridError` if any hold on a filtered page belongs to another agent.

The gateway returns the oldest reservations first. The default page size is 50 and the maximum is 100. Each `RefundHold` includes the operation, agent, adapter, order and decision IDs, a USD `Decimal` amount and a UTC reservation time. Holds may disappear between requests as operations settle. A reservation alone cannot confirm the refund outcome. Listing holds never triggers reconciliation or replay.

1. Send `POST /api/v1/refund-holds/{operation_id}/reconcile` with a JSON body such as `{"reason":"Check outcome after adapter timeout"}`. This only looks up the existing operation and works while execution is paused. If the adapter confirms a matching terminal outcome, the gateway posts the execution and removes the hold. An unknown outcome returns `PENDING` and keeps the reservation.
2. For a hold that may have been interrupted before submission, send `POST /api/v1/refund-holds/{operation_id}/replay` with an operator reason. Replay sends the original order and amount under the original operation ID. It requires execution to be active and the original adapter to explicitly set `supports_recovery_replay = True`. Enable that capability only if the adapter deduplicates concurrent and repeated submissions for the entire lifetime of a hold, including across restarts. An adapter whose idempotency keys may expire while a hold is open must leave replay disabled.

The audit records the operator, operation ID, action, and reason for each admitted recovery request. Once a hold is resolved, recovery requests for that ID return `404`, and the original agent's exact retry returns the recorded execution. Run the simulated adapter tests with `python -m pytest -q tests/test_refund_gateway.py -k downstream` from `backend`.

## Local MCP gateway

From the repository root, install the Python SDK with `python -m pip install "./sdk/python[mcp]"`. Start the VerityGrid backend, then configure a local MCP client to launch `python -m veritygrid.mcp_gateway` over stdio. Set these environment variables for the MCP process.

| Variable | Value |
| --- | --- |
| `VERITYGRID_BASE_URL` | Backend URL, defaults to `http://localhost:8000` |
| `VERITYGRID_ORGANIZATION_ID` | Organization that owns the agent |
| `VERITYGRID_AGENT_ID` | Registered agent ID |
| `VERITYGRID_AGENT_KEY` | Agent credential, supplied through the MCP client's secret environment |
| `VERITYGRID_SESSION_ID` | Stable session ID for the operation, including approval and retries |
| `VERITYGRID_MCP_READ_REVIEWS` | Optional. Set to `1` to expose the two reviewed order lookup tools. Disabled by default. |
| `VERITYGRID_MCP_SIMULATION_ONLY` | Optional. Set to `1` for policy dry runs only. Omit or set to `0` for standard operation. Any other value stops startup. |

For **simulation-only access**, set `VERITYGRID_MCP_SIMULATION_ONLY=1` in the MCP process environment and restart it. Check that the client lists only `simulate_order_status` and `simulate_refund`. This setting takes precedence over `VERITYGRID_MCP_READ_REVIEWS`. Neither simulation reads an order, records a verification, opens an approval or issues a refund. The setting limits this MCP process only. Keep the agent key private because its gateway permissions remain unchanged.

All tools use the configured agent identity. For refunds, pass the amount as a positive decimal string.

| MCP tool | Behavior |
| --- | --- |
| `simulate_order_status` | Checks access to one `order_id` without looking up the order. Optional `tool_version` defaults to `"1"`. |
| `get_order_status` | Reads a synthetic order using `order_id`, `idempotency_key` and optional `tool_version` (defaults to `"1"`). Every retry rechecks access. |
| `simulate_refund` | Checks active policy without recording a decision. Accepts `order_id`, `amount` and optional `tool_version` (defaults to `"1"`). |
| `verify_refund` | Records an advisory policy decision without opening an approval. |
| `execute_refund` | Submits through the backend's policy, approval and idempotency checks. |

For an exact refund retry, reuse the order, amount and idempotency key. When a refund requests approval, have an operator review the request, then retry with the approved ID.

### Human review through MCP

Upgrade the gateway to a version that supports [single-use order approvals](#require-human-approval-for-one-order-lookup) before enabling this option. Use a separate stdio process and session ID for each trusted client. The server only needs the agent credential. Keep reviewer credentials in a separate operator process.

1. Call `request_order_status_approval` with `{"order_id":"ORDER-1024","idempotency_key":"review-1"}`. A `REQUIRE_APPROVAL` response means the order has not been retrieved. A `BLOCK` response ends this workflow.
2. Have a reviewer decide through the dashboard approval queue or approvals API. The MCP server keeps the approval ID private. The agent has no tool to approve its own request.
3. After approval, call `get_reviewed_order_status` with the same arguments. Only `SUCCEEDED` returns an order status. Rejected, expired or consumed approvals cannot authorize another lookup.

Both tools accept optional `tool_version` (defaults to `"1"`). Ordinary `get_order_status` calls stay unchanged. The MCP server remembers up to 128 review references in memory and checks a 15-minute local timeout. A restart, timeout, eviction or successful lookup can produce `READ_REVIEW_NOT_FOUND`. For a still-pending review, repeat the request with the original key to recover the reference. This does not extend the gateway's approval deadline. After an ambiguous execution timeout, check the audit records before requesting a new review.

## Model tool adapters

The Python SDK translates tool calls from OpenAI Responses, Anthropic Messages, and local Ollama Chat models. Your application runs the model conversation and supplies the VerityGrid client. The adapters need no model SDK, provider API key, or MCP process.

Pass `adapter.tools()` as the model request's `tools`. For each completed call, pass its JSON object to `adapter.handle()`. With a Python provider SDK, convert the call with `call.model_dump(exclude_none=True)` first. Wait for streamed calls to finish before handling them.

| Provider | Pass one item from | Where to send `reply.output` |
| --- | --- | --- |
| [`openai`](https://developers.openai.com/api/docs/guides/function-calling) | Responses `output` with type `function_call` | Next Responses input as a `function_call_output` item |
| [`anthropic`](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls) | Messages `content` with type `tool_use` | Next user message as a `tool_result` content block |
| [`ollama`](https://docs.ollama.com/capabilities/tool-calling) | Chat `message.tool_calls` | Append the returned tool message to `messages` |

Try an advisory call with the demo backend running and the same `VERITYGRID_API_KEY` as in the Python SDK example. This uses a sample model response and makes no provider request.

```python
import os

from veritygrid import VerityGrid
from veritygrid.model_adapters import ModelAdapter

with VerityGrid(
    os.environ["VERITYGRID_API_KEY"],
    organization_id="demo-org", agent_id="agent-permitted", session_id="model-demo",
) as client:
    adapter = ModelAdapter(client, "openai")
    call = {
        "type": "function_call", "call_id": "call_1", "name": "verify_refund",
        "arguments": '{"order_id":"ORDER-1024","amount":"50.00"}',
    }
    reply = adapter.handle(call)
    print(reply.output)
```

By default, the adapter exposes `verify_refund` and `execute_refund`. Both accept only `order_id` and `amount` as strings. The host chooses a stable key for each intended refund and calls `adapter.handle(call, idempotency_key=key)` for `execute_refund`. Keep the original call, key, and session for retries. Provider call IDs only correlate messages.

If execution returns `REQUIRE_APPROVAL`, keep `reply.result.approval_id` in the host. After operator approval, call `adapter.handle(call, idempotency_key=key, approval_id=approved_id)`. Only `reply.result.execution_status == "SUCCEEDED"` confirms a refund. A `PENDING` outcome or transport timeout requires reconciliation with the same key and inputs. The adapter never retries automatically.

Send only `reply.output` back to the model. It includes the decision, reason codes, and execution status when available. The host retains the full SDK result in `reply.result`. Malformed calls raise `ValueError` before dispatch. Gateway failures raise `VerityGridError`.

### Give a model simulation-only access

For OpenAI, Anthropic or Ollama, enable only the dry runs to check active policy without reading an order, issuing a refund or opening an approval. The host selects the v1 contracts. Pass no execution key or approval ID.

```python
adapter = ModelAdapter(client, "openai", allowed_tools=("simulate_order_status", "simulate_refund"))
reply = adapter.handle({
    "type": "function_call", "call_id": "preview_1", "name": "simulate_refund",
    "arguments": '{"order_id":"ORDER-1024","amount":"150.00"}',
})
assert reply.result.mode == "SIMULATION"
```

`simulate_order_status` accepts only `order_id`. Both tools return the mode, decision and reason codes to the model. The host retains the full `SimulationResult`. An `ALLOW` describes the current policy and cannot authorize a later execution.

### Give a model read-only order access

Set `allowed_tools` in the host application to select the complete set of tools the adapter advertises and accepts. For example, with the `reader` client in [the synthetic order example](examples/read_order_status.py), this sample call allows only order lookups.

```python
adapter = ModelAdapter(reader, "openai", allowed_tools=("get_order_status",))
call = {
    "type": "function_call", "call_id": "call_2", "name": "get_order_status",
    "arguments": '{"order_id":"ORDER-1024"}',
}
reply = adapter.handle(call, idempotency_key="model-order-read")
print(reply.output)
```

The same selection works with `anthropic` and `ollama`. The model supplies only the order ID. The host chooses a fresh key per lookup and reuses it for retries. Each attempt checks current gateway access. A successful reply shares the order status with the model and keeps the execution ID in `reply.result`. A blocked reply gives reason codes without an order status. Selecting the tool grants no gateway permissions and does not install the synthetic fixture.

### Pause a model call for human review

Use `handle_reviewed_read()` for an order lookup that needs [human approval](#require-human-approval-for-one-order-lookup). Upgrade the gateway first. The host selects this workflow, and the model still supplies only `order_id`. This works with all three providers using the adapter and completed call from the preceding example.

```python
key = "reviewed-lookup-1"  # Use a fresh key for each new lookup.
reply = adapter.handle_reviewed_read(call, idempotency_key=key)
if reply.result.decision == "REQUIRE_APPROVAL":
    # The host pauses here until a reviewer decides through the approvals API.
    approval_id = reply.result.approval_id
    wait_for_reviewer(approval_id)  # Application-provided callback
    reply = adapter.handle_reviewed_read(call, idempotency_key=key, approval_id=approval_id)
print(reply.output)
```

Keep the original call, session, key and approval ID in the host while waiting. Send only the final `reply.output` to the provider. A rejection, expired approval or replay returns a block without order data. The adapter never switches to an ordinary lookup or retries a timeout automatically.

## Signed audit checkpoints

An operator can save a signed copy of an organization's audit chain head and later compare the database with that independent record. The checkpoint contains the organization ID, record sequence, record hash, and signing time. It uses an Ed25519 signature and contains no audit payloads.

Run the commands from `backend` on an operator host with read access to the audit database configured by `VERITYGRID_DATABASE_URL`. Generate the keys on that host using OpenSSL, or supply existing Ed25519 PEM keys. The example creates an encrypted signing key. Keep it outside the repository and the gateway host.

```powershell
openssl genpkey -algorithm ED25519 -aes-256-cbc -out signing.pem
openssl pkey -in signing.pem -pubout -out verification.pem
python -m app.audit_checkpoints create demo-org --private-key signing.pem --output X:/audit-checkpoints/demo-org-001.json
python -m app.audit_checkpoints verify demo-org --public-key verification.pem --checkpoint X:/audit-checkpoints/demo-org-001.json
```

Replace the example output path with a new file on a separately administered filesystem that supports hard links, or export to a staging path and transfer the completed file to independently controlled immutable storage. Keep the trusted public key and the latest checkpoint for each organization under independent control. The CLI publishes a complete file without overwriting an existing checkpoint and exits with status 1 if creation or verification fails.

Checkpoint verification detects truncation or changes through the signed sequence, including a rewritten chain with internally consistent hashes. Later records can be checked with the existing audit-chain verifier. Protect the latest checkpoint from replacement with an older valid one, and create checkpoints periodically to cover newer records.

## Architecture

- `app/policies.py`: deterministic policy evaluation
- `app/gateway.py`: authentication, verification, approvals, idempotency, and dispatch
- `app/environment.py`: isolated synthetic refund system
- `app/audit.py`: SHA-256 application audit chain
- `app/models.py`: SQLAlchemy persistence models

Verification-only calls do not prevent execution by an external caller. Only `execute` routes operations through the gateway.

## Security boundaries

The MVP is fail-closed for unknown identities, tools, and policies. Model output is not trusted for authorization. Approvals are bound to exact action parameters and expire. Credentials are bcrypt-hashed. The SQLite demonstration uses a single writer transaction for policy evaluation, approval consumption, synthetic spending, and the audit append. Agent and organization daily limits use UTC calendar days. The order balance is tenant scoped. Existing execution records contribute to spending and reject cached retries when they lack the new action binding. Startup rotates the original shared demo credential to the three documented fixtures.

## Local Docker deployment

### Production gateway configuration

Set `VERITYGRID_MODE=production` before importing the application. The default mode is development. Production omits Swagger UI, ReDoc, the OpenAPI document, the verification playground and the localhost CORS exception. Serve the dashboard through its same-origin API proxy. Restrict direct gateway access at ingress. CORS does not authenticate requests.

Production requires an explicit PostgreSQL user and database, a Redis service and distinct random 32–128 character hexadecimal passwords. Place credentials in the URL authority. Use the Redis path to select the database. Repeated or unknown query options, URL fragments and malformed ports fail startup. Review these options before upgrading.

| Service | Accepted query options |
| --- | --- |
| `postgresql+psycopg` | `sslmode` (require, verify-ca or verify-full), `sslrootcert`, `sslcert`, `sslkey`, `application_name`, positive integer `connect_timeout` |
| `redis` | None |
| `rediss` | `ssl_ca_certs`, `ssl_certfile`, `ssl_keyfile`, `ssl_cert_reqs=required` |

For the private Compose rehearsal, use the [production override and separate credentials](infrastructure/README.md). The override uses private container networking. For a network deployment, verify TLS and server identity separately. Never print resolved environment variables or connection URLs when diagnosing startup.

### Liveness and readiness

Use `GET /health` for process liveness. Use `GET /ready` on the backend's private address for traffic routing after startup. The [Phase 14 baseline](IMPLEMENTATION_PLAN.md#authentication-and-readiness-baseline) tracks the separate requirements for browser authentication and release approval.

| Request | Healthy | Dependency unavailable |
| --- | --- | --- |
| `GET /health` | 200 | 200 while the process is responsive |
| `GET /ready` | 200 with `{"status":"ready"}` | 503 with `{"status":"unavailable"}` |

Readiness runs `SELECT 1` through the gateway's database pool and `PING` through its configured Redis client. Production requires both PostgreSQL and Redis. Local development can use SQLite without Redis. Responses are uncached and omit dependency details. The two-second deadline limits how long callers wait. A slow driver call can continue in one worker per process. Further checks share that work and fail closed after the deadline until a new check can run.

Keep these endpoints private. A successful probe does not test migrations, write privileges, rate-limit scripts, operator access or provider availability. Browser login and reviewer administration remain isolated from the release gateway.

### Running the stack

Run `docker compose up --build -d --wait` from the repository root with Compose v2. The dashboard listens on [localhost:3000](http://localhost:3000) and the gateway on [127.0.0.1:8000](http://127.0.0.1:8000/health). PostgreSQL and Redis use private networking and persistent volumes. Alembic must finish before the backend starts. The standalone backend image still defaults to SQLite under `/data`.

The default stack uses public synthetic fixtures. Operator actions require the corresponding demo tokens. Use a fresh project and the hardened override for deployment identities. See the [Phase 9 guide](infrastructure/README.md) for local setup, credentials, tests, architecture, costs and future teardown. AWS is disabled and has not been deployed.

## PostgreSQL

The backend uses SQLite by default. For PostgreSQL, set `VERITYGRID_DATABASE_URL` to its SQLAlchemy connection URL with the `postgresql+psycopg` driver. Run `alembic upgrade head` against a fresh database or an existing migrated database before starting the updated backend. Use the same database URL for the migration and application.

```powershell
Set-Location backend
python -m pip install ".[test]"
$env:VERITYGRID_DATABASE_URL = "postgresql+psycopg://USER:PASSWORD@127.0.0.1:5432/veritygrid"
python -m alembic upgrade head
python -m uvicorn app.main:app
```

Revision `0002` adds `organization_controls` and initializes existing organizations as unpaused at version 1. At first startup with this release, existing SQLite files are upgraded in place under the SQLite write lock. VerityGrid uses SQLite's `user_version` field to mark this upgrade so later startups never silently recreate missing controls. New organizations receive a control row in the same transaction that creates the organization.

Deploy the updated gateway to all replicas before relying on emergency controls. Older gateway replicas do not enforce the control. Transferring records between SQLite and PostgreSQL is a separate operation.

PostgreSQL serializes gateway writes with a transaction-scoped advisory lock to preserve spending limits, approval consumption, idempotency, and audit ordering. For local PostgreSQL integration tests, set `VERITYGRID_TEST_POSTGRES_URL` to a dedicated test database where the test role can create schemas, then run `python -m pytest -q tests/test_refund_gateway.py` from `backend`. The test suite creates and removes an isolated schema for each test.

## Human identity foundations (12.1)

Human accounts are dormant infrastructure. No route accepts a user ID, provider subject or browser session as authentication. Existing operator tokens and agent credentials continue to work independently. An account can have one exact role per organization. An admin cannot approve a refund using the admin role.

Back up the database before upgrading. Run `alembic upgrade head` from `backend` before starting the application on PostgreSQL or an Alembic-managed SQLite database. Revision `0008` adds identities and memberships. Revision `0009` adds an empty server-side session table. Revision `0010` adds emergency login generation counters. Revision `0011` adds pending reviewer requests. Downgrading to `0010` discards unresolved requests and retains approved memberships. Downgrading to `0009` discards those counters. Drain old workers and expire pending OIDC transactions before rolling back. Downgrading to `0008` discards all human sessions. Downgrading to `0007` drops human identities and memberships. For a local SQLite database managed by the app, start the backend to upgrade its schema to version 10. Do not mix schema management methods.

### Initial human administrator

Only a trusted database operator should run this optional command from `backend`. First confirm the database target and existing organization. Independently verify the exact HTTPS issuer and stable subject from an approved identity provider for this application. Use the provider subject, never an email address, token or password. The following values are examples.

```powershell
python -m app.identities --organization example-org --confirm-organization example-org --issuer https://login.example.org --subject verified-subject
```

This creates an active identity, its first admin membership and an audit event together. It never creates an organization, sets a password or issues a credential. The command rejects an existing identity or any previous admin membership, including a disabled one. It cannot promote a reviewer, add an existing user to another organization or recover a disabled administrator. No automatic provisioning occurs on startup. Login and account recovery remain outside 12.1.

## OIDC deployment preflight (12.2)

From `backend` with the `oidc` extra installed, run `python -m app.oidc_preflight review.json` to validate an operator-approved configuration offline. Add `--check-provider` to compare discovery metadata and public keys over HTTPS. See the [configuration format and review procedure](IMPLEMENTATION_PLAN.md#oidc-deployment-preflight). Keep credentials out of this file. Neither command enables browser login.

After signing key rotation, run `python -m app.oidc_preflight review.json --check-provider --require-exact-pins` to fail the check if the file still trusts an RS256 key the provider no longer advertises. Use the ordinary provider check during planned overlap. Both checks reject unapproved provider signing keys.

## Emergency browser session recovery (12.2)

Administrator bootstrap, initial account activation and reviewer approval invalidate pending sign-ins for each affected organization. Restart sign-in after a grant. These changes leave already issued sessions intact. Verify any emergency recovery receipt before changing access, since a new grant changes the login generation and makes an earlier receipt stale.

The public gateway keeps browser sign-in disabled. To preview human session recovery on a trusted host, set `VERITYGRID_DATABASE_URL` securely and run `python -m app.session_recovery --organization example-org` from backend. Review the [incident procedure](IMPLEMENTATION_PLAN.md#phase-122---emergency-browser-session-recovery) before applying. Recovery invalidates pending logins and revokes existing browser sessions. It leaves operator tokens and agent credentials unchanged.

The gateway container uses `python -m app.server` to omit query strings from access logs. Use the same launcher locally for these protections. Forwarded headers are ignored by default. Review the [gateway settings](IMPLEMENTATION_PLAN.md#gateway-launch-settings) before enabling proxy trust.

After an emergency revocation, save the printed recovery ID. While sign-in remains suspended, repeat the same scope with `--verify-recovery ID` in place of `--confirm-revoke` and its argument. This checks the stored audit chains, login counters and session records without revoking anything. Verify old cookies and pending callbacks separately before reopening sign-in.

For an isolated browser preview, run `python -m app.oidc_preflight review.json --check-dashboard` from `backend` through the intended HTTPS proxy. This checks the sign-in page headers and anonymous session response without starting a login. See [OIDC deployment preflight](IMPLEMENTATION_PLAN.md#oidc-deployment-preflight) for configuration, private CA support and remaining deployment checks.

## Reviewer onboarding preview (12.3)

### Check reviewer onboarding before staging

From `backend` on a trusted host, explicitly set `VERITYGRID_DATABASE_URL` and run this read-only check under the account that will stage requests. Use the exact issuer configured for browser sign-in.

```powershell
python -m app.reviewers --organization example-org --confirm-organization example-org --preflight-issuer https://login.example.org
```

Exit code 0 means the local checks passed. Exit code 3 means the JSON report has findings. Check for an active administrator with the selected issuer, expired requests awaiting cleanup, future timestamps and unexpired requests staged for another issuer. The single-provider preview cannot approve those mismatched requests. Investigate the issuer and staging record before taking action. Other exit codes mean the check failed.

The report contains the local host account and review window. Keep it with restricted operational records. The command does not contact the provider, verify a person's identity, schedule cleanup or enable routes. Complete the [deployment review](IMPLEMENTATION_PLAN.md#reviewer-onboarding-deployment-review) separately.

### Stage a reviewer

On a trusted host with an explicitly configured `VERITYGRID_DATABASE_URL`, a database operator can stage an independently verified, previously unenrolled identity. The organization must have an active human administrator with the exact issuer supplied to the command. If this check fails, the command creates no pending request. From `backend`, replace the example values and enter the exact provider subject at the hidden prompt.

```powershell
python -m app.reviewers --organization example-org --confirm-organization example-org --issuer https://login.example.org
```

Staging grants no access. Retain the request ID for an independent review. The isolated administrator preview shows up to five request IDs and deadlines, earliest first. A request becomes ineligible exactly 24 hours after staging. This applies to existing rows as well. Expired records still reserve the identity until cleanup.

In the private sign-in preview, match the organization and request ID against a trusted record. Independently verify the candidate with the configured identity provider. Choose **Approve**, enter the exact provider subject and confirm. Never enter a password, token or email alias in this field. A successful approval creates reviewer access and requires a fresh login. **Reject** requires confirmation and consumes the request without granting access. If the result is uncertain, refresh and check the audit trail before retrying. A missing request alone does not prove approval.

### Check a reviewer decision after a lost response

On the trusted backend host, use the same explicit database selection as staging. Replace the example organization and request UUID with the values from the staging record.

```sh
python -m app.reviewers --organization example-org --confirm-organization example-org --request-outcome 11111111-1111-4111-8111-111111111111
```

The read-only lookup verifies the organization's stored audit chain. It prints JSON with the recorded `outcome`, its `event_sequence` and the last sequence checked in `verified_through`. A result of `staged` means no decision or cleanup was recorded through that sequence. The 24-hour deadline may already have passed. Cleanup records `expired`. Rejection records `rejected`.

An `approved` result includes the local `user_id` and, if recorded, a later `disabled_sequence`. Approval history alone cannot confirm current access. If the lookup fails, investigate the organization, request ID and audit history before retrying a decision.

For a restricted attribution review, append `--include-actors` to the request lookup. The `actors` list gives the sequence, event and recorded `operator_id` for staging, decision or cleanup, and any later disablement of the granted reviewer. Older events without an actor show `null`. Compare host accounts against independent login records and administrator IDs against the expected local accounts. Keep the output private. A shared host account alone cannot identify the person who staged a request.

By default the lookup checks only the stored chain. For independent verification, configure `VERITYGRID_AUDIT_CHECKPOINTS` on the trusted host as described in [the implementation plan](IMPLEMENTATION_PLAN.md) and append `--require-checkpoint` to the command above. This option requires a valid signature for the organization, the configured minimum sequence and an exact match to the last sequence and record hash read by the lookup. Success includes `checkpoint_sequence` equal to `verified_through`. Any later event, even an unrelated one, requires a refreshed checkpoint. If the checkpoint is missing, stale or invalid, the command exits with an error and prints no outcome.

### Disable a reviewer in the private preview

1. Verify the organization and the original request against the trusted audit trail. Copy the local `user_id` from the corresponding `reviewer_approved` event. The request ID and provider subject identify different things.
2. In **Disable reviewer**, enter that user ID and select **Review disablement**. Check the full ID and organization again before choosing **Confirm disablement**. Cancel to leave access unchanged.
3. Check for a `reviewer_disabled` audit event with the expected actor, user ID and revoked session count. If the response is lost, check the audit trail before taking further action.

Disablement immediately blocks those VerityGrid sessions on the server and prevents new reviewer sign-ins for that organization. An open tab can still show an old summary until it rechecks the session. Other organizations and the external identity provider account are unaffected. The dashboard has no reactivation control.

The normal application exposes no browser management routes. Use only an isolated review database while validating this workflow. Run `python -m pytest -q tests/test_reviewers.py tests/test_oidc.py` for the service and browser adapter tests.

### Expired reviewer requests

From the trusted backend host, use the same explicit database selection as staging. To monitor one organization's entire expired backlog without changing records, run

```sh
python -m app.reviewers --organization example-org --confirm-organization example-org --cleanup-status
```

The command prints JSON with `expired_count`, `oldest_overdue_seconds` (whole seconds since the oldest deadline, or `null` for an empty backlog) and `batch_limit`. It omits request IDs and provider identities. Exit code 0 means clear. Exit code 3 means expired requests still reserve identities. Treat any other exit code as a failed check. If monitoring periodically, alert on missed checks and on backlogs that persist beyond your cleanup interval.

To publish a snapshot for the Prometheus node exporter textfile collector, add `--metrics-dir` to the read-only check. Use an existing restricted directory and a dedicated scrape target for each organization. Each run replaces the same filename and the gauges contain no organization label. Sharing a target would mix results.

```sh
python -m app.reviewers --organization example-org --confirm-organization example-org --cleanup-status --metrics-dir /var/lib/veritygrid/reviewer-metrics
```

Both clear and backlog results atomically replace `veritygrid_reviewer_cleanup.prom`. A failed read or publication leaves the previous snapshot in place. The timestamp records a successful **check**. It says nothing about when someone last removed expired requests. No cleanup or scheduling is enabled by this option.

Before rollout, name a primary operator and backup for each organization. Record the expected targets, approved schedule, escalation contact and last successful cleanup separately from the status snapshot. Rehearse a missed check, a missed cleanup and a backlog larger than 100 requests. Confirm alert delivery, verify audited removals against the host log and check that the backlog returns to zero. Keep a separate operator responsible for confirming the candidate's issuer and subject against the organization's identity records.

For a target scraped as `job="reviewer-cleanup", instance="example"`, these example PromQL conditions assume checks every minute and a 15-minute cleanup interval. Adjust both thresholds to the approved schedule and monitor scrape failures separately.

| Alert condition | PromQL |
| --- | --- |
| Missing check or snapshot older than five minutes | `absent(veritygrid_reviewer_cleanup_last_check_timestamp_seconds{job="reviewer-cleanup",instance="example"}) or (time() - veritygrid_reviewer_cleanup_last_check_timestamp_seconds{job="reviewer-cleanup",instance="example"} > 300)` |
| Oldest request overdue by at least 15 minutes | `veritygrid_reviewer_cleanup_oldest_overdue_seconds{job="reviewer-cleanup",instance="example"} >= 900` |
| More than one batch waiting | `veritygrid_reviewer_cleanup_expired_count{job="reviewer-cleanup",instance="example"} > veritygrid_reviewer_cleanup_batch_limit{job="reviewer-cleanup",instance="example"}` |

An empty queue reports zero overdue seconds in the metrics file. Check the count to distinguish it from a request exactly at its deadline.

To clear a backlog, preview one organization's expired batch and then remove it if appropriate.

```powershell
python -m app.reviewers --organization example-org --confirm-organization example-org --preview-expired
python -m app.reviewers --organization example-org --confirm-organization example-org --expire
```

Each run handles at most 100 records. The preview makes no changes. Cleanup rechecks expiry under the write lock and records one audit event per removed request. Repeat the preview until the remaining count is zero. No automatic cleanup job is installed. Independently verify the identity again before restaging.

## Deployment operator identities

Set `VERITYGRID_OPERATOR_IDENTITIES` to a JSON array of named operator identities. Each entry has a unique `id`, an `organization_id`, a `role` of `ADMIN` or `REVIEWER`, a unique lowercase `token_sha256`, and an `expires_at` timestamp with a time zone. Each token grants its assigned role for its assigned organization. Operator writes record the identity ID in the audit log.

This PowerShell example generates one admin identity for a fresh deployment database. Use a separate token and entry for a reviewer.

```powershell
$operatorToken, $operatorHash = python -c "import hashlib, secrets; token = secrets.token_urlsafe(32); print(token); print(hashlib.sha256(token.encode()).hexdigest())"
$identity = @{
  id = "ops-admin"
  organization_id = "deployment-org"
  role = "ADMIN"
  token_sha256 = $operatorHash
  expires_at = [DateTime]::UtcNow.AddDays(30).ToString("o")
}
$env:VERITYGRID_OPERATOR_IDENTITIES = ConvertTo-Json -InputObject @($identity) -Compress
```

Store the generated token in your secret store and use its value as the bearer credential. Supply the same identity configuration to every backend replica. To rotate a token, replace its hash and expiration, then restart the replicas. To revoke a token, remove its entry and restart. A configuration of `[]` disables operator authentication and demo seeding.

With this variable set, startup creates any missing organizations listed in the identities and leaves existing organizations intact. It disables demo operator tokens and skips synthetic demo seeding. Use a fresh database or rotate or disable active public demo agent credentials before switching an existing demo database to deployment mode. Existing tools and policies are managed independently of operator identities.

## Redis rate limiting

Set `VERITYGRID_REDIS_URL` before starting the backend to enable rate limiting. By default each organization and agent gets 60 authenticated requests per 60-second window for each of `/api/v1/verify` and `/api/v1/execute`. Set `VERITYGRID_RATE_LIMIT_REQUESTS` and `VERITYGRID_RATE_LIMIT_WINDOW_SECONDS` to change those values. Use the same settings and Redis database across replicas, and a separate Redis database for each deployment.

The first request starts the window. Authenticated execution retries count toward the quota. A request over the limit receives HTTP 429 with a `Retry-After` header in seconds. If the configured Redis server is unavailable, authenticated requests to those two endpoints receive HTTP 503. Health, operator routes, and policy preview keep their existing behavior.

Rate limiting is disabled when the Redis URL is unset. To run Redis integration tests, set `VERITYGRID_TEST_REDIS_URL` to a test Redis database and run `python -m pytest -q tests/test_rate_limit.py tests/test_refund_gateway.py` from `backend`.

## Verification result

The Phase 1 suite passed all 10 tests on Windows with Python 3.12. It checks all three refund paths, reviewer authorization, replay and idempotency, approval expiry, tenant scoping, concurrent spending, audit integrity, and rollback on audit failure. A Hypothesis test checks deny precedence across generated refund amounts. Starlette emitted one deprecation warning for its HTTPX test transport.

The write dependency commits before FastAPI sends the response. [FastAPI dependency scopes](https://fastapi.tiangolo.com/advanced/advanced-dependencies/#dependencies-with-yield-and-scope)

## GitHub CI/CD

The [manual foundation checks](.github/workflows/foundations.yml) add dashboard tests, Compose smoke tests, Trivy scans and backend-disabled Terraform validation. The AWS release job is disabled in source. Verify runner and package allowances before using hosted CI under a zero-cost budget.

The [Backend CI/CD workflow](https://github.com/WarrenDu/veritygridai/actions/workflows/backend.yml) runs the backend and SDK tests on pushes and pull requests. After tests pass on a push to `main`, it builds the backend image, smoke-tests `/health` in a local container, and publishes that image to GitHub Container Registry.

Each image uses the commit-specific tag `ghcr.io/warrendu/veritygridai:sha-<full-commit-sha>`. The publish job uses GitHub's built-in workflow token. Access to pull a private image requires GitHub Packages authorization. The workflow delivers a local-demo container to the registry. Deployment to a running environment remains a separate step. [GitHub Container Registry publishing](https://docs.github.com/en/actions/tutorials/publish-packages/publish-docker-images)
