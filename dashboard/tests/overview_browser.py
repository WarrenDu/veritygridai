"""Optional local smoke test. Requires Playwright, Chrome and a running demo."""
import os

from playwright.sync_api import expect, sync_playwright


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

    def populate(route):
        response = route.fetch()
        data = response.json()
        data["activity"][-1].update(allowed=8, blocked=1, review=2)
        route.fulfill(response=response, json=data)

    # Exercise the chart without changing the gateway or writing any audit data.
    page.route("**/overview?days=*", populate)
    page.get_by_role("button", name="Refresh").click()
    expect(page.locator(".days button")).to_have_count(30)
    page.locator(".days button").first.click()
    expect(page.locator(".days button").first).to_have_attribute("aria-pressed", "true")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.route("**/overview?days=*", lambda route: route.fulfill(status=503, json={}))
    page.get_by_role("button", name="Refresh").click()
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
