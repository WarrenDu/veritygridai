"""Optional local smoke test. Requires Playwright, Chrome and a running demo."""
import os

from playwright.sync_api import expect, sync_playwright


def exercise_refunds(page):
    # Intercept all writes. Never invalidate an existing approval during a browser check.
    writes = []

    def guard(route):
        if route.request.method == "GET":
            return route.continue_()
        writes.append(route.request.post_data_json)
        route.fulfill(status=409, json={"detail": "Organization settings changed."})

    page.route("**/api/**", guard)
    with page.expect_response("**/overview?days=30") as response:
        page.get_by_role("button", name="Refresh", exact=True).click()
    budget = response.value.json()["budget"]
    target = "125.28" if budget["daily"]["limit"] == "125.27" else "125.27"
    page.get_by_role("button", name="Edit shared limits").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("No daily limit").uncheck()
    dialog.get_by_label("No monthly limit").check()
    amount = dialog.get_by_label("Daily amount")
    amount.fill("0.001")
    dialog.get_by_label("Reason for change").fill("Browser test")
    dialog.get_by_role("button", name="Review changes").click()
    expect(dialog.get_by_role("alert")).to_contain_text("positive USD")
    amount.fill(target)
    dialog.get_by_role("button", name="Review changes").click()
    expect(dialog).to_contain_text("invalidates existing approvals")
    assert not writes
    dialog.get_by_role("button", name="Save limits").click()
    expect(dialog.get_by_role("alert")).to_contain_text("settings changed")
    assert len(writes) == 1 and writes[0]["daily_limit"] == target
    assert writes[0]["monthly_limit"] is None and writes[0]["expected_version"] >= 1
    dialog.get_by_role("button", name="Cancel").click()

    def accept(route):
        assert route.request.method == "PUT"
        budget["version"] += 1
        budget["daily"].update(limit=target, remaining=target, spent="0", reserved="0")
        route.fulfill(json=budget)

    def updated(route):
        snapshot = route.fetch().json()
        snapshot["budget"] = budget
        route.fulfill(json=snapshot)

    page.route("**/organizations/demo-org/budget", accept)
    page.route("**/overview?days=30", updated, times=1)
    page.get_by_role("button", name="Edit shared limits").click()
    dialog.get_by_label("No daily limit").uncheck()
    amount.fill(target)
    dialog.get_by_label("Reason for change").fill("Successful edit")
    dialog.get_by_role("button", name="Review changes").click()
    dialog.get_by_role("button", name="Save limits").click()
    expect(page.locator(".notice")).to_contain_text("Shared limits saved")
    expect(page.locator(".usage").first).to_contain_text("left of $" + target)
    page.get_by_role("button", name="View holds").click()
    expect(page.get_by_role("button", name="Refresh holds")).to_be_visible()

    def mock_holds(route):
        rows = [{"operation_id": f"operation-{i}", "order_id": f"ORDER-{i}", "agent_id": "agent",
                 "reserved_at": "2026-01-01T00:00:00Z", "amount": "5.00"} for i in range(11)]
        route.fulfill(json=rows[10:] if "offset=10" in route.request.url else rows)

    page.route("**/refund-holds?*", mock_holds)
    page.get_by_role("button", name="Refresh holds").click()
    expect(page.locator(".holds tbody tr")).to_have_count(10)
    page.get_by_role("button", name="Next", exact=True).click()
    expect(page.locator(".holds tbody tr")).to_have_count(1)
    expect(page.get_by_role("button", name="Next", exact=True)).to_be_disabled()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def exercise(browser, width):
    page = browser.new_page(viewport={"width": width, "height": 850})
    page.set_default_timeout(8000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("http://127.0.0.1:3000/overview")
    field = page.get_by_label("Admin token")
    submit = page.get_by_role("button", name="View overview")
    field.fill("invalid")
    submit.click()
    alert = page.get_by_role("main").get_by_role("alert")
    expect(alert).to_contain_text("rejected")
    field.fill(os.environ["VERITYGRID_DEMO_ADMIN_TOKEN"])
    submit.click()
    expect(page.get_by_text("Shared refund budget")).to_be_visible()
    page.get_by_role("button", name="30 days").click()
    expect(page.get_by_text("Last 30 UTC days").first).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    exercise_refunds(page)

    def populate(route):
        response = route.fetch()
        data = response.json()
        data["activity"][-1].update(allowed=8, blocked=1, review=2)
        route.fulfill(response=response, json=data)

    # Exercise the chart without changing the gateway or writing any audit data.
    page.route("**/overview?days=*", populate)
    page.get_by_role("button", name="Refresh", exact=True).click()
    days = page.get_by_role("toolbar", name="Daily counts").get_by_role("button")
    expect(days).to_have_count(30)
    expect(page.locator(".days button[tabindex='0']")).to_have_count(1)
    days.last.focus()
    for key, index in [("Home", 0), ("ArrowLeft", 0), ("ArrowRight", 1), ("End", 29), ("ArrowRight", 29)]:
        page.keyboard.press(key)
        expect(days.nth(index)).to_be_focused()
        expect(days.nth(index)).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Tab")
    expect(page.get_by_role("button", name="Edit shared limits")).to_be_focused()
    page.locator(".days button").first.click()
    expect(page.locator(".days button").first).to_have_attribute("aria-pressed", "true")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.route("**/overview?days=*", lambda route: route.fulfill(status=503, json={}))
    page.get_by_role("button", name="Refresh", exact=True).click()
    expect(alert).to_contain_text("last successful update")
    page.get_by_role("button", name="Disconnect").click()
    expect(field).to_have_value("")
    expect(page.locator(".metrics")).to_have_count(0)
    assert not errors, errors
    page.close()
    print(f"Overview browser checks passed at {width}px")


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        for width in (1440, 375):
            exercise(browser, width)
        browser.close()
