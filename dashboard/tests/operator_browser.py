"""Read-only local checks for operator onboarding, navigation and role isolation."""
import json
import os

from playwright.sync_api import expect, sync_playwright


def exercise_credentials(page):
    access = page.get_by_label("Credential access")
    hours = page.get_by_label("Lifetime in hours")
    rotate = page.get_by_role("button", name="Rotate credential")
    rotate.click()
    expect(access).to_have_value("")
    assert not access.evaluate("field => field.checkValidity()")
    access.select_option("verify")
    page.get_by_role("button", name="Cancel", exact=True).click()
    rotate.click()
    expect(access).to_have_value("")
    access.select_option("simulate")
    for invalid in ("0", "721", "1.5"):
        hours.fill(invalid)
        assert not hours.evaluate("field => field.checkValidity()")
    hours.fill("1")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    prompts = []

    def confirm(dialog):
        prompts.append(dialog.message)
        dialog.accept()

    def replacement(route):
        assert route.request.method == "POST"
        assert route.request.post_data_json == {"scopes": ["simulate"], "expires_in_hours": 1}
        route.fulfill(json={"id": "agent-permitted", "name": "Permitted Refund Agent", "active": True,
                            "credential": "fixture-replacement-key", "scopes": ["simulate"]})

    page.route("**/agents/agent-permitted/rotate?*", replacement, times=1)
    page.once("dialog", confirm)
    page.get_by_role("button", name="Confirm rotation").click()
    expect(page.get_by_label("New credential")).to_have_value("fixture-replacement-key")
    assert len(prompts) == 1 and all(part in prompts[0] for part in ("agent-permitted", "simulate", "1 h"))
    page.get_by_role("button", name="Register agent").click()
    expect(page.get_by_label("New credential")).to_have_count(0)
    expect(access).to_have_value("verify,execute")
    expect(hours).to_have_value("24")
    page.get_by_label("Agent name").fill("Lookup tester")
    page.get_by_label("Initial credential").fill("fixture-registration-key")
    access.select_option("simulate,execute")
    hours.fill("720")

    def registration(route):
        assert route.request.method == "POST"
        assert route.request.post_data_json == {
            "organization_id": "demo-org", "name": "Lookup tester", "credential": "fixture-registration-key",
            "credential_options": {"scopes": ["simulate", "execute"], "expires_in_hours": 720},
        }
        route.fulfill(status=409, json={"detail": "Registration fixture rejected"})

    page.route("**/api/agents?*", registration, times=1)
    page.get_by_role("button", name="Register", exact=True).click()
    expect(page.get_by_role("main").get_by_role("alert")).to_contain_text("Registration fixture rejected")
    expect(access).to_have_value("simulate,execute")


def exercise(browser, width):
    page = browser.new_page(viewport={"width": width, "height": 850})
    page.set_default_timeout(8000)
    admin = os.environ["VERITYGRID_DEMO_ADMIN_TOKEN"]
    reviewer = os.environ["VERITYGRID_DEMO_REVIEWER_TOKEN"]
    if len(admin) < 32 or len(reviewer) < 32 or admin == reviewer:
        raise ValueError("Configure distinct local demo admin and reviewer tokens")
    errors, requests = [], []
    page.on("pageerror", lambda error: errors.append(type(error).__name__))

    def read_only(route):
        if route.request.method != "GET":
            errors.append("unexpected write")
            return route.abort()
        if admin in route.request.url or reviewer in route.request.url:
            errors.append("credential in request URL")
            return route.abort()
        requests.append(route.request.method)
        route.continue_()

    page.route("**/api/**", read_only)
    page.goto("http://127.0.0.1:3000/overview")
    page.keyboard.press("Tab")
    expect(page.get_by_text("Skip to main content")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_role("main")).to_be_focused()
    organization = page.get_by_label("Organization ID")
    token = page.locator('input[name="token"]')
    submit = page.locator(".connection button")
    alert = page.locator(".connection [role=alert]")
    token.fill("pk_test_example")
    submit.click()
    expect(alert).to_contain_text("Stripe keys")
    expect(alert).to_be_focused()
    expect(token).to_have_value("")
    organization.fill("a" * 64)
    token.fill("invalid")
    submit.click()
    expect(alert).to_contain_text("credential")
    expect(organization).to_have_value("")
    assert not requests
    organization.fill("demo-org")
    token.fill(reviewer)
    submit.click()
    expect(alert).to_contain_text("rejected")
    expect(alert).to_be_focused()
    expect(alert).to_contain_text("fresh admin token")
    assert token.input_value() == ""
    token.fill(admin)
    submit.click()
    expect(page.locator(".metrics")).to_be_visible()
    expect(page.get_by_role("main")).to_be_focused()
    page.get_by_role("link", name="Review queue").click()
    expect(page.get_by_label("Reviewer token")).to_be_visible()
    assert token.input_value() == ""
    token.fill(admin)
    submit.click()
    expect(alert).to_contain_text("rejected")
    expect(alert).to_contain_text("fresh reviewer token")
    assert token.input_value() == ""
    token.fill(reviewer)
    submit.click()
    disconnect = page.get_by_role("button", name="Disconnect")
    expect(disconnect).to_be_visible()
    # Keep the live token checks above. Use synthetic details without creating refunds.
    row = {"id": "example", "agent_id": "fixture", "tool_name": "issue_refund", "status": "PENDING",
           "parameters": {"order_id": "ORDER-1", "amount": "5.00"}, "policy_version": "review",
           "created_at": "2026-01-01T00:00:00Z", "expires_at": "2026-01-01T00:15:00Z"}
    lookup = {**row, "id": "lookup", "tool_name": "get_order_status", "tool_version": "1",
              "parameters": {"order_id": "ORDER-1"}, "session_id": "lookup-session",
              "side_effect": "read_only", "approval_reason": "EFFECT_APPROVAL_REQUIRED"}
    page.route("**/api/approvals?*", lambda route: route.fulfill(json=[row, lookup]), times=1)
    page.get_by_role("button", name="Refresh", exact=True).click()
    details = page.get_by_role("region", name="Request details")
    for context, message in [
        ({"approval_reason": "EFFECT_APPROVAL_REQUIRED", "tool_version": "1", "side_effect": "financial"},
         "The policy requires approval for every financial action."),
        ({"approval_reason": "HUMAN_APPROVAL_REQUIRED", "tool_version": "1", "side_effect": "financial"},
         "This refund exceeded the policy’s $100.00 approval threshold."),
        ({}, "The gateway required human approval for this request."),
    ]:
        response = {**row, **context, "policy_rules": {"approval_threshold": "100.00"}}
        if context.get("approval_reason") == "HUMAN_APPROVAL_REQUIRED":
            response["parameters"] = {**row["parameters"], "amount": "150.00"}
        page.route("**/api/approvals/example?*", lambda route: route.fulfill(json=response), times=1)
        page.get_by_role("button", name="Review ORDER-1, fixture, example").click()
        expect(details.locator(".reason")).to_have_text(message)
        expect(details).to_contain_text("financial" if context else "Not recorded")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    expect(page.get_by_role("cell", name="Refund $5.00", exact=True)).to_be_visible()
    lookup_button = page.get_by_role("button", name="Review ORDER-1, fixture, lookup, Order lookup")
    page.route("**/api/approvals/lookup?*", lambda route: route.fulfill(json=lookup), times=1)
    lookup_button.click()
    expect(details).to_contain_text("Read-only access")
    expect(details).to_contain_text("lookup-session")
    expect(details).to_contain_text("Approval permits one lookup attempt.")
    expect(details).not_to_contain_text("Refund amount")
    expect(details).not_to_contain_text("financial")
    expect(details.get_by_role("button", name="Approve one lookup")).to_be_enabled()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    choice = "approve" if width >= 768 else "reject"

    def decide(route):
        assert route.request.method == "POST"
        assert route.request.headers["authorization"] == f"Bearer {reviewer}"
        assert route.request.post_data_json == {"comment": "Verified session"}
        route.fulfill(json={**lookup, "status": "APPROVED" if choice == "approve" else "REJECTED"})

    page.route(f"**/api/approvals/lookup/{choice}?*", decide, times=1)
    page.route("**/api/approvals?*", lambda route: route.fulfill(json=[row]), times=1)
    details.get_by_label("Review comment").fill("Verified session")
    details.get_by_role("button", name="Approve one lookup" if choice == "approve" else "Reject").click()
    expect(page.get_by_role("status")).to_have_text("Request approved." if choice == "approve" else "Request rejected.")
    expect(lookup_button).to_have_count(0)
    used = {**lookup, "status": "APPROVED", "consumed_at": "2026-01-01T00:03:00Z"}
    page.route("**/api/approvals?*", lambda route: route.fulfill(json=[used]), times=1)
    page.get_by_role("button", name="All requests").click()
    expect(page.get_by_role("cell", name="Used")).to_be_visible()
    page.route("**/api/approvals/lookup?*", lambda route: route.fulfill(json=used), times=1)
    lookup_button.click()
    expect(details).to_contain_text("Used at")
    expect(details.get_by_role("button")).to_have_count(0)
    if width == 320:
        # Exercise wider button labels even on systems with narrow default fonts.
        spacing = page.add_style_tag(content=".toolbar button { letter-spacing: 2px; }")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        spacing.evaluate("style => style.remove()")
    disconnect.click()
    expect(organization).to_be_focused()
    assert token.input_value() == ""
    page.get_by_role("link", name="Open the admin overview").click()
    expect(page.get_by_label("Admin token")).to_be_visible()
    assert token.input_value() == ""
    nav = page.get_by_role("navigation", name="Operator console")
    for title in ["Overview", "Agents & policies", "Tools", "Security center", "Audit history", "Emergency controls", "Evaluations", "Approvals"]:
        nav.get_by_role("link", name=title, exact=True).click()
        expect(page).to_have_title(title + " | VerityGrid")
        expect(nav.locator('[aria-current="page"]')).to_have_text(title)
        expect(page.get_by_role("complementary", name="Access guide")).to_be_visible()
        assert token.input_value() == ""
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), title
        if title == "Evaluations":
            # Exercise the explicit run action without sending a POST to the demo.
            def simulate(route):
                assert route.request.method == "POST"
                route.fulfill(json={"dataset": "demo", "contract_id": "refund", "contract_version": 1,
                                    "total": 0, "passed": 0, "failed": 0, "scenarios": []})

            page.route("**/api/evaluations/synthetic-refund*", simulate, times=1)
        if title != "Approvals":
            token.fill(admin)
            submit.click()
            expect(disconnect).to_be_visible()
            if title == "Agents & policies":
                credential_filter = page.get_by_label("Credential filter")
                expect(credential_filter).to_have_value("")
                credential_filter.select_option("expired")
                expect(page.get_by_text("No matching agents")).to_be_visible()
                credential_filter.select_option("legacy")
                expect(credential_filter).to_have_value("legacy")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                page.get_by_role("button", name="Permitted Refund Agent").click()
                status = page.get_by_role("region", name="Credential status")
                expect(status).to_contain_text("No scope or expiration record")
                credential_filter.select_option("expiring")
                expect(page.get_by_text("No matching agents")).to_be_visible()
                expect(status).to_be_visible()
                credential_filter.select_option(value="")
                expect(credential_filter).to_have_value("")
                refresh = status.get_by_role("button", name="Refresh status")
                endpoint = "**/agents/agent-permitted/credential-status?*"
                snapshot = {"status": "ACTIVE", "scopes": ["simulate"],
                            "checked_at": "2026-01-02T03:04:05Z", "expires_at": "2026-01-02T04:04:05Z"}
                page.route(endpoint, lambda route: route.fulfill(json=snapshot), times=1)
                refresh.click()
                expect(status).to_contain_text("Granted scopes: simulate")
                expect(status).to_contain_text("Expiration:")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                page.route(endpoint, lambda route: route.fulfill(status=503, json={}), times=1)
                refresh.click()
                expect(status.get_by_role("alert")).to_be_visible()
                expect(status).not_to_contain_text("Granted scopes")
                refresh.click()
                expect(status).to_contain_text("No scope or expiration record")
                activity = page.locator(".agent-activity")
                activity.locator("summary").click()
                expect(activity).to_contain_text("No activity on this page")
                history = "**/agents/agent-permitted/activity?*"
                rows = [
                    {"id": f"activity-{index}", "kind": kind, "outcome": outcome,
                     "tool_name": None if kind == "credential" else "issue_refund",
                     "created_at": "2026-12-01T12:30:00"}
                    for index, (kind, outcome) in enumerate([
                        ("credential", "agent_credential_rotated"), ("execution", "SUCCEEDED"),
                        ("approval", "APPROVED"), ("verification", "ALLOW"),
                        ("verification", "BLOCK"), ("credential", "agent_registered"),
                    ])
                ]
                page.route(history, lambda route: route.fulfill(json=rows), times=1)
                activity.get_by_text("Refresh activity").click()
                expect(activity).to_contain_text("Credential rotated")
                expect(activity).to_contain_text("SUCCEEDED")
                expect(activity).not_to_contain_text("Agent registered")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                page.route(history, lambda route: route.fulfill(json=rows[5:]), times=1)
                activity.get_by_text("Older").click()
                expect(activity).to_contain_text("Agent registered")
                expect(activity.get_by_text("Older")).to_be_disabled()
                page.route(history, lambda route: route.fulfill(status=503, json={}), times=1)
                activity.get_by_text("Newer").click()
                expect(activity.get_by_role("alert")).to_be_visible()
                expect(activity).not_to_contain_text("Agent registered")
                activity.get_by_text("Refresh activity").click()
                expect(activity).to_contain_text("No activity on this page")
                kind = activity.get_by_label("Activity type")
                tool = activity.get_by_label("Activity tool")
                page.route(history + "offset=0&kind=approval", lambda route: route.fulfill(json=[rows[2]]), times=1)
                kind.select_option("approval")
                expect(activity).to_contain_text("APPROVED")
                tool.select_option("get_order_status")
                expect(activity).to_contain_text("No matching activity")
                page.route(history + "offset=0&kind=credential", lambda route: route.fulfill(json=[rows[0]]), times=1)
                kind.select_option("credential")
                expect(tool).to_be_disabled()
                expect(tool).to_have_value("")
                expect(activity).to_contain_text("Credential rotated")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                holds = page.get_by_role("region", name="Refund holds")
                holds.get_by_text("View holds").click()
                expect(holds).to_contain_text("No open refund holds.")
                pending = [{"operation_id": f"reservation-{i}", "order_id": f"ORDER-{i}",
                            "agent_id": "agent-permitted", "amount": "5.25",
                            "reserved_at": "2026-12-01T12:00:00Z"} for i in range(11)]
                page.route("**/refund-holds?*offset=0&agent_id=agent-permitted",
                           lambda route: route.fulfill(json=pending), times=1)
                holds.get_by_text("Refresh holds").click()
                expect(holds.locator("tbody tr")).to_have_count(10)
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                page.route("**/refund-holds?*offset=10&agent_id=agent-permitted",
                           lambda route: route.fulfill(json=pending[10:]), times=1)
                holds.get_by_text("Next").click()
                expect(holds).to_contain_text("reservation-10")
                expect(holds.get_by_text("Next")).to_be_disabled()
                page.get_by_role("button", name="Approval Refund Agent").click()
                expect(holds.get_by_text("View holds")).to_be_visible()
                expect(holds).not_to_contain_text("reservation-10")
                expect(activity.locator("summary")).to_be_visible()
                expect(activity.get_by_text("Refresh activity")).to_have_count(0)
                page.get_by_role("button", name="Permitted Refund Agent").click()
                editor = page.locator(".policy-editor")
                mode = editor.get_by_role("combobox", name="Action", exact=True)
                expect(mode).to_have_value("issue_refund")
                mode.select_option("get_order_status")
                expect(editor.get_by_label("Refund amount")).to_be_hidden()
                draft = {"allow_tools": ["get_order_status", "issue_refund"], "deny_tools": [],
                         "daily_limit": "200", "approval_threshold": "100",
                         "tool_order_scopes": {"issue_refund": {"allow_orders": ["ORDER-2000"]}}}
                editor.get_by_text("Advanced JSON editor").click()
                source = editor.get_by_label("Policy rules (JSON)")
                source.fill("{")
                expect(editor.get_by_label("Order lookup access")).to_have_count(0)
                source.fill(json.dumps({**draft, "allow_tools": ["get_order_status"]}))
                expect(editor.get_by_label("Refund access")).to_have_value("unset")
                editor.get_by_label("Refund access").select_option("allow")
                lookup_rule = editor.get_by_label("Order lookup rule for this agent")
                editor.get_by_label("Order lookup access").select_option("unset")
                lookup_rule.select_option("allow")
                draft.update(allow_tools=["issue_refund"], agent_allows={"agent-permitted": ["get_order_status"]})
                editor.get_by_label("Order lookup access").select_option("deny")
                expect(editor.get_by_text("Combined permission: Explicit deny")).to_be_visible()
                editor.get_by_label("Order lookup access").select_option("unset")
                expect(editor.get_by_text("Combined permission: Granted", exact=False)).to_have_count(2)
                editor.get_by_label("Monthly limit").fill("850.50")
                editor.get_by_label("Read-only actions").select_option("REQUIRE_APPROVAL")
                draft.update(monthly_limit="850.50", effect_rules={"read_only": "REQUIRE_APPROVAL"})
                assert json.loads(source.input_value()) == draft
                editor.get_by_label("Read-only actions").select_option(value="")
                del draft["effect_rules"]
                shared = editor.locator(".order-scope").filter(has_text="Shared allow list")
                shared.locator("summary").click()
                shared.get_by_label("Shared allow list").select_option("listed")
                expect(shared).to_contain_text("This empty list blocks every order.")
                shared.get_by_role("button", name="Add allowed order").click()
                shared.get_by_role("textbox", name="allowed order 1").fill("ORDER-1024")
                draft["allow_orders"] = ["ORDER-1024"]
                lookup_scope = editor.locator(".order-scope").filter(has_text="Order lookup allow list")
                lookup_scope.locator("summary").click()
                lookup_scope.get_by_role("button", name="Add denied order").click()
                lookup_scope.get_by_role("textbox", name="denied order 1").fill("ORDER-2000")
                draft["tool_order_scopes"]["get_order_status"] = {"deny_orders": ["ORDER-2000"]}
                assert json.loads(source.input_value()) == draft
                editor.get_by_text("Advanced JSON editor").click()
                seen = []

                def preview(route):
                    body = route.request.post_data_json
                    assert route.request.method == "POST" and body["rules"] == draft
                    assert route.request.headers["authorization"] == f"Bearer {admin}"
                    lookup = body["tool"] == "get_order_status"
                    assert body["parameters"] == ({"order_id": "ORDER-1024"} if lookup else
                                                  {"order_id": "ORDER-1024", "amount": "150.00"})
                    seen.append(body["tool"])
                    route.fulfill(json={"mode": "POLICY_PREVIEW", "decision": "ALLOW" if lookup else "BLOCK",
                                        "reason_codes": ["POLICY_ALLOW" if lookup else "UNAUTHORIZED_RESOURCE"],
                                        "explanation": "Allowed" if lookup else "Outside refund scope"})

                page.route("**/policies/preview?*", preview, times=3)
                run_preview = editor.get_by_role("button", name="Preview policy")
                results = editor.locator(".preview-results")
                run_preview.click()
                expect(results).to_contain_text("POLICY_ALLOW")
                assert seen == ["get_order_status"]
                lookup_rule.select_option("unset")
                expect(results).to_have_count(0)
                assert "agent_allows" not in json.loads(source.input_value())
                lookup_rule.select_option("allow")
                mode.select_option("both")
                expect(results).to_have_count(0)
                run_preview.click()
                expect(results).to_contain_text("UNAUTHORIZED_RESOURCE")
                expect(results).to_contain_text("POLICY_ALLOW")
                assert sorted(seen[1:]) == ["get_order_status", "issue_refund"]
                first = editor.get_by_role("group", name="Scenario 1", exact=True)
                first.get_by_role("button", name="Duplicate").click()
                expect(results).to_have_count(0)
                second = editor.get_by_role("group", name="Scenario 2", exact=True)
                expect(second.get_by_label("Refund amount")).to_have_value("150.00")
                second.get_by_label("Action").select_option("get_order_status")
                second.get_by_label("Order ID").fill("ORDER-2000")

                def multiple(route):
                    body = route.request.post_data_json
                    if body["parameters"]["order_id"] == "ORDER-1024":
                        return preview(route)
                    assert body == {"tool": "get_order_status", "parameters": {"order_id": "ORDER-2000"}, "rules": draft}
                    route.fulfill(json={"mode": "POLICY_PREVIEW", "decision": "BLOCK",
                                        "reason_codes": ["EXPLICIT_RESOURCE_DENY"], "explanation": "Denied"})

                page.route("**/policies/preview?*", multiple, times=3)
                run_preview.click()
                expect(results).to_contain_text("1 allowed · 2 blocked · 0 for review")
                expect(results).to_contain_text("EXPLICIT_RESOURCE_DENY")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                first.get_by_role("button", name="Remove", exact=True).click()
                expect(results).to_have_count(0)
                expect(first.get_by_label("Order ID")).to_have_value("ORDER-2000")
                shared.get_by_role("button", name="Remove allowed order 1").click()
                expect(results).to_have_count(0)
                assert json.loads(source.input_value())["allow_orders"] == []
                shared.get_by_label("Shared allow list").select_option("all")
                assert json.loads(source.input_value())["allow_orders"] is None
                exercise_credentials(page)
            if title == "Tools":
                card = page.get_by_role("region", name="issue_refund")
                expect(card).to_contain_text("financial")
                card.get_by_role("button", name="Disable tool").click()
                confirm = card.get_by_role("button", name="Confirm disable")
                expect(confirm).to_be_disabled()
                card.get_by_label("Reason for change").fill("Review refunds")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

                def stale_edit(route):
                    assert route.request.method == "PUT"
                    body = route.request.post_data_json
                    assert body["tool_version"] == "1" and body["active"] is False
                    assert body["reason"] == "Review refunds" and body["expected_version"] >= 1
                    route.fulfill(status=409, json={"detail": "Settings changed."})

                page.route("**/organizations/demo-org/tools", stale_edit, times=1)
                confirm.click()
                expect(page.get_by_role("main").get_by_role("alert")).to_contain_text("Settings changed")
                expect(confirm).to_be_disabled()
                page.get_by_role("button", name="Refresh").click()
                expect(card.get_by_role("button", name="Disable tool")).to_be_enabled()
            if title == "Security center":
                expect(page.get_by_role("heading", name="Stored audit chain")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), title
                export = page.get_by_role("button", name="Download JSON")
                with page.expect_download() as download:
                    export.click()
                raw = download.value.path().read_text(encoding="utf8")
                report = json.loads(raw)
                assert admin not in raw and reviewer not in raw
                assert report["organization_id"] == "demo-org"
                assert report["audit_status"] in ("verified", "empty")
                expect(page.get_by_role("heading", name="Independent signed checkpoint")).to_be_visible()
                assert report["checkpoint"]["status"] in ("not_configured", "verified")
                retry = page.get_by_role("button", name="Check again")
                page.route("**/api/audit/verify?*", lambda route: route.fulfill(json={
                    "organization_id": "demo-org", "valid": True, "verified_records": 8,
                    "checkpoint": {"status": "verified", "sequence": 5, "signed_at": "2026-01-02T00:00:00Z"},
                }), times=1)
                retry.click()
                expect(page.locator(".checkpoint")).to_contain_text("Verified through record 5")
                expect(page.locator(".checkpoint")).to_contain_text("Records after the signed checkpoint: 3")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                page.route("**/api/audit/verify?*", lambda route: route.fulfill(json={
                    "organization_id": "demo-org", "valid": False, "verified_records": None,
                    "checkpoint": {"status": "unavailable"},
                }), times=1)
                retry.click()
                expect(page.locator(".integrity.failed").first).to_contain_text("Verification failed")
                expect(page.locator(".checkpoint")).to_contain_text("Checkpoint unavailable")
                page.route("**/api/audit/verify?*", lambda route: route.fulfill(status=503, json={}), times=1)
                retry.click()
                expect(alert).to_contain_text("503")
                expect(export).to_have_count(0)
                expect(page.locator(".integrity")).to_have_count(0)
                assert token.input_value() == ""
                token.fill(admin)
                submit.click()
                expect(disconnect).to_be_visible()
            if title == "Audit history":
                event = {"event": "agent_credential_rotated", "agent_id": "agent-permitted"}
                previous = {"scopes": ["simulate"], "expires_at": "2026-01-01T12:00:00+00:00"}
                grant = {"scopes": ["execute", "verify"], "expires_at": "2026-01-02T12:00:00+00:00"}
                records = [
                    {"id": str(i), "sequence": i, "created_at": "2026-01-01T11:00:00Z", "payload": payload}
                    for i, payload in enumerate((event, {**event, "previous_grant": None, "grant": previous},
                                                 {**event, "previous_grant": previous, "grant": grant}), 1)
                ]
                page.route("**/audit/records?*event=agent_credential_rotated",
                           lambda route: route.fulfill(json=records), times=1)
                page.get_by_label("Event type").select_option("agent_credential_rotated")
                change = page.get_by_role("region", name="Credential change")
                page.get_by_role("button", name="Inspect event 1, Credential rotated").click()
                expect(change).to_contain_text("Grant details unavailable")
                page.get_by_role("button", name="Inspect event 2, Credential rotated").click()
                expect(change).to_contain_text("Legacy credential with no stored grant")
                page.get_by_role("button", name="Inspect event 3, Credential rotated").click()
                expect(change).to_contain_text("simulate")
                expect(change).to_contain_text("execute, verify")
                expect(change.locator("time")).to_have_count(2)
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                with page.expect_response("**/audit/records?*event=approval_consumed") as result:
                    page.get_by_label("Event type").select_option(label="Approval consumed")
                assert result.value.ok
                with page.expect_response("**/audit/records?*event=organization_refund_budget_changed") as result:
                    page.get_by_label("Event type").select_option(label="Shared refund budget changed")
                assert result.value.ok
                page.get_by_role("button", name="Verify audit chain").click()
                expect(page.get_by_role("status")).to_contain_text("Stored audit chain verified.")
            if title == "Evaluations":
                expect(page.get_by_label("Evaluation result")).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), title
            disconnect.click()
            expect(organization).to_be_focused()
    for secret in (admin, reviewer):
        if secret in page.url or page.evaluate(
            "value => [localStorage, sessionStorage].some(store => JSON.stringify(store).includes(value))",
            secret,
        ):
            raise AssertionError("An operator credential persisted after disconnect")
    assert not errors, errors
    page.close()
    print(f"Operator onboarding and role checks passed at {width}px")


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        for width in (1440, 768, 375, 320):
            exercise(browser, width)
        browser.close()
