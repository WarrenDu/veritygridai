"""Chrome driver. Exchange only phase markers with the trusted host over pipes."""
import sys
import traceback
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ORIGIN = "https://127.0.0.1:18444"


def start(browser, org, role):
    page = browser.new_page()
    page.set_default_timeout(15000)
    page.goto(ORIGIN + "/sign-in")
    page.get_by_label("Organization ID").fill(org)
    page.get_by_label("Role").select_option(role)
    page.get_by_text("Continue to sign in").click()
    page.locator("#username").wait_for()
    if urlsplit(page.url).netloc != "localhost:18443" or urlsplit(page.url).scheme != "https":
        raise RuntimeError("Unexpected provider")
    return page


def complete(page, password):
    page.locator("#username").fill("operator")
    page.locator("#password").fill(password)
    page.locator("#kc-login").click()


def expect_revoked(page):
    with page.expect_response(ORIGIN + "/auth/session") as check:
        page.reload()
    assert check.value.json() == {"authenticated": False, "expired": True}
    expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible()
    assert "__Host-vg-session" not in {c["name"] for c in page.context.cookies()}


def main():
    if not __debug__:
        raise RuntimeError("Rehearsal requires Python assertions")
    password = sys.stdin.readline().strip()
    if not password:
        raise RuntimeError("Missing synthetic password")
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", args=[
            "--ignore-certificate-errors-spki-list=" + sys.argv[1],
        ])
        admin = start(browser, "alpha", "ADMIN")
        complete(admin, password)
        expect(admin.get_by_text("Active agents")).to_be_visible()
        assert "__Host-vg-session" not in admin.evaluate("document.cookie")
        reviewer = start(browser, "beta", "REVIEWER")
        complete(reviewer, password)
        expect(reviewer.get_by_text("Pending approvals")).to_be_visible()
        expect(reviewer.get_by_text("Active agents")).to_have_count(0)
        pending = start(browser, "alpha", "ADMIN")
        print("READY", flush=True)
        if sys.stdin.readline().strip() != "RECOVERED":
            raise RuntimeError("Recovery did not complete")
        expect_revoked(admin)
        reviewer.reload()
        expect(reviewer.get_by_text("Pending approvals")).to_be_visible()
        with pending.expect_response(lambda r: r.url.startswith(ORIGIN + "/auth/callback?")) as result:
            complete(pending, password)
        assert result.value.status == 401
        assert "__Host-vg-session" not in {c["name"] for c in pending.context.cookies()}
        fresh = start(browser, "alpha", "ADMIN")
        complete(fresh, password)
        expect(fresh.get_by_text("Active agents")).to_be_visible()
        fresh.get_by_text("Sign out", exact=True).click()
        expect(fresh.get_by_text("Signed out.")).to_be_visible()
        denied = start(browser, "beta", "ADMIN")
        with denied.expect_response(lambda r: r.url.startswith(ORIGIN + "/auth/callback?")) as denied_result:
            complete(denied, password)
        assert denied_result.value.status == 403
        assert "__Host-vg-session" not in {c["name"] for c in denied.context.cookies()}
        print("RESET_ALL", flush=True)
        if sys.stdin.readline().strip() != "RECOVERED":
            raise RuntimeError("Deployment recovery did not complete")
        expect_revoked(reviewer)
        browser.close()
        print("PASSED", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Browser errors can include callback URLs, cookies and form values.
        frames = traceback.extract_tb(exc.__traceback__)
        line = next(frame.lineno for frame in reversed(frames) if frame.filename == __file__)
        sys.exit(f"Rehearsal failed at line {line} ({type(exc).__name__})")
