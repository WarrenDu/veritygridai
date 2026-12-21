"""Check the ordinary local release with synthetic tokens and no browser adapter."""
import os
from http.client import HTTPConnection

from playwright.sync_api import expect, sync_playwright


def check(port, method, path, expected, token=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        headers = {"Authorization": "Bearer " + token} if token else {}
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        if response.status != expected or "location" in response.headers or "set-cookie" in response.headers:
            raise RuntimeError(f"Unexpected response on port {port} for {method} {path} (HTTP {response.status})")
    finally:
        connection.close()


def main():
    admin = os.environ["VERITYGRID_DEMO_ADMIN_TOKEN"]
    reviewer = os.environ["VERITYGRID_DEMO_REVIEWER_TOKEN"]
    if admin == reviewer or min(len(admin), len(reviewer)) < 32:
        raise ValueError("Provide distinct synthetic operator tokens")
    for port, prefix in ((8000, "/api/v1"), (3000, "/api")):
        for method, path in (
            ("GET", "/auth/session"), ("POST", "/auth/login"), ("GET", "/auth/callback"),
            ("POST", "/auth/logout"), ("POST", "/auth/reviewers/decision"), ("POST", "/auth/reviewers/disable"),
        ):
            check(port, method, path, 404)
        for path, allowed, denied in (
            ("/organizations/demo-org/overview", admin, reviewer),
            ("/approvals?organization_id=demo-org", reviewer, admin),
        ):
            check(port, "GET", prefix + path, 401)
            check(port, "GET", prefix + path, 401, denied)
            check(port, "GET", prefix + path, 200, allowed)
            check(port, "GET", prefix + path.replace("demo-org", "other-org"), 401, allowed)

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome")
        page = browser.new_page()
        page.goto("http://127.0.0.1:3000/sign-in")
        expect(page.get_by_role("heading", name="Organization sign-in unavailable")).to_be_visible()
        expect(page.get_by_role("link", name="Admin token sign-in")).to_have_attribute("href", "/overview")
        expect(page.get_by_role("link", name="Reviewer token sign-in")).to_have_attribute("href", "/")
        expect(page.get_by_text("Continue to sign in")).to_have_count(0)
        browser.close()
    print("PASS - private browser routes absent, token roles isolated and dashboard fallback available")


if __name__ == "__main__":
    main()
