"""Chrome driver. Exchange only phase markers with the trusted host over pipes."""
import sys
import traceback
from time import time
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ORIGIN = "https://127.0.0.1:18444"


def start(browser, org, role):
    page = browser.new_page()
    page.set_default_timeout(15000)
    document = page.goto(ORIGIN + "/sign-in")
    assert document.headers["cache-control"] == "no-store"
    assert document.headers["referrer-policy"] == "same-origin"
    assert document.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in document.headers["content-security-policy"]
    page.get_by_label("Organization ID").fill(org)
    page.get_by_label("Role").select_option(role)
    page.get_by_text("Continue to sign in").click()
    page.locator("#username").wait_for()
    if urlsplit(page.url).netloc != "localhost:18443" or urlsplit(page.url).scheme != "https":
        raise RuntimeError("Unexpected provider")
    assert not any(c["name"].startswith("__Host-vg-") for c in page.context.cookies(page.url))
    flow, = [c for c in page.context.cookies(ORIGIN) if c["name"] == "__Host-vg-flow"]
    assert flow["secure"] and flow["httpOnly"] and flow["sameSite"] == "Lax" and flow["path"] == "/"
    return page


def complete(page, password, username="operator"):
    page.locator("#username").fill(username)
    page.locator("#password").fill(password)
    page.locator("#kc-login").click()


def complete_first_login(page, password):
    # Diagnose failed callbacks without logging the query string or response body.
    with page.expect_response(lambda r: r.url.startswith(ORIGIN + "/auth/callback?")) as callback:
        complete(page, password)
    if callback.value.status != 303:
        print(f"Initial callback returned HTTP {callback.value.status}", file=sys.stderr)
        raise RuntimeError("Initial callback failed")


def check_cookies(page):
    cookies = {c["name"]: c for c in page.context.cookies(ORIGIN)}
    assert "__Host-vg-flow" not in cookies
    for name in ("__Host-vg-session", "__Host-vg-csrf"):
        cookie = cookies[name]
        assert cookie["secure"] and cookie["sameSite"] == "Lax"
        assert cookie["domain"] == "127.0.0.1" and cookie["path"] == "/"
        assert cookie["httpOnly"] == (name == "__Host-vg-session")
        assert abs(cookie["expires"] - time() - 8 * 3600) < 60


def check_expired_copy(browser, cookies, replica):
    # Each worker must receive the original cookies, independent of earlier deletions.
    copy = browser.new_context(storage_state={"cookies": cookies, "origins": []})
    try:
        response = copy.new_page().goto(ORIGIN + f"/auth/session?replica={replica}")
        assert response.status == 200 and response.headers["cache-control"] == "no-store"
        assert response.json() == {"authenticated": False, "expired": True}
        assert not any(c["name"].startswith("__Host-vg-") for c in copy.cookies())
    finally:
        copy.close()


def check_logout(page):
    check_cookies(page)
    cookies = page.context.cookies(ORIGIN)
    with page.expect_response(ORIGIN + "/auth/logout") as logout:
        page.get_by_text("Sign out", exact=True).click()
    assert logout.value.status == 204
    expect(page.get_by_text("Signed out.")).to_be_visible()
    assert not any(c["name"].startswith("__Host-vg-") for c in page.context.cookies(ORIGIN))
    for replica in (1, 2):
        check_expired_copy(page.context.browser, cookies, replica)


def expect_revoked(page):
    check_expired_copy(page.context.browser, page.context.cookies(ORIGIN), 2)
    with page.expect_response(ORIGIN + "/auth/session") as check:
        page.reload()
    assert check.value.json() == {"authenticated": False, "expired": True}
    expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible()
    assert not any(c["name"].startswith("__Host-vg-") for c in page.context.cookies(ORIGIN))


def main():
    if not __debug__:
        raise RuntimeError("Rehearsal requires Python assertions")
    password = sys.stdin.readline().strip()
    subject = sys.stdin.readline().strip()
    candidate_password = sys.stdin.readline().strip()
    if not password or not subject or not candidate_password:
        raise RuntimeError("Missing synthetic password")
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", args=[
            "--ignore-certificate-errors-spki-list=" + sys.argv[1],
        ])
        admin = start(browser, "alpha", "ADMIN")
        with admin.expect_response(ORIGIN + "/auth/session") as admin_status:
            complete_first_login(admin, password)
        expect(admin.get_by_text("Active agents")).to_be_visible()
        queue = admin.get_by_role("region", name="Pending reviewer requests")
        expect(queue.get_by_role("listitem")).to_have_count(1)
        expect(queue.locator("time")).to_have_count(1)
        assert len(admin_status.value.json()["reviewer_requests"]["items"]) == 1
        assert subject not in admin_status.value.text()
        queue.get_by_text("Approve", exact=True).click()
        queue.get_by_label("Provider subject").fill(subject)
        print("REVIEW_OPEN", flush=True)
        if sys.stdin.readline().strip() != "REQUEST_EXPIRED":
            raise RuntimeError("Request aging failed")
        with admin.expect_response(ORIGIN + "/auth/reviewers/decision") as expired:
            queue.get_by_text("Confirm approval").click()
        assert expired.value.status == 404
        expect(queue.get_by_text("No pending requests.")).to_be_visible()
        print("EXPIRY_DENIED", flush=True)
        if sys.stdin.readline().strip() != "RESTAGED":
            raise RuntimeError("Reviewer cleanup failed")
        admin.get_by_text("Refresh", exact=True).click()
        queue.get_by_text("Approve", exact=True).click()
        queue.get_by_label("Provider subject").fill("mismatch-" + subject)
        with admin.expect_response(ORIGIN + "/auth/reviewers/decision") as mismatch:
            queue.get_by_text("Confirm approval").click()
        assert mismatch.value.status == 404
        expect(admin.get_by_text("Request unavailable", exact=False)).to_be_visible()
        queue.get_by_text("Approve", exact=True).click()
        expect(queue.get_by_label("Provider subject")).to_have_value("")
        queue.get_by_label("Provider subject").fill(subject)
        queue.get_by_text("Confirm approval").click()
        expect(admin.get_by_text("Reviewer access granted.")).to_be_visible()
        expect(queue.get_by_text("No pending requests.")).to_be_visible()
        candidate = start(browser, "alpha", "REVIEWER")
        complete(candidate, candidate_password, "candidate")
        expect(candidate.get_by_text("Pending approvals")).to_be_visible()
        expect(candidate.get_by_label("Reviewer user ID")).to_have_count(0)
        print("GRANTED", flush=True)
        user_id = sys.stdin.readline().strip()
        admin.get_by_label("Reviewer user ID").fill(user_id)
        admin.get_by_text("Review disablement", exact=True).click()
        admin.get_by_text("Confirm disablement", exact=True).click()
        expect(admin.get_by_text("Reviewer disabled.", exact=False)).to_be_visible()
        expect_revoked(candidate)
        denied_candidate = start(browser, "alpha", "REVIEWER")
        with denied_candidate.expect_response(lambda r: r.url.startswith(ORIGIN + "/auth/callback?")) as denied_login:
            complete(denied_candidate, candidate_password, "candidate")
        assert denied_login.value.status == 403
        check_cookies(admin)
        assert "__Host-vg-session" not in admin.evaluate("document.cookie")
        reviewer = start(browser, "beta", "REVIEWER")
        with reviewer.expect_response(ORIGIN + "/auth/session") as reviewer_status:
            complete(reviewer, password)
        expect(reviewer.get_by_text("Pending approvals")).to_be_visible()
        expect(reviewer.get_by_text("Active agents")).to_have_count(0)
        expect(reviewer.get_by_role("region", name="Pending reviewer requests")).to_have_count(0)
        assert reviewer_status.value.json()["role"] == "REVIEWER"
        assert "reviewer_requests" not in reviewer_status.value.json()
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
        check_logout(fresh)
        denied = start(browser, "beta", "ADMIN")
        with denied.expect_response(lambda r: r.url.startswith(ORIGIN + "/auth/callback?")) as denied_result:
            complete(denied, password)
        assert denied_result.value.status == 403
        assert "__Host-vg-session" not in {c["name"] for c in denied.context.cookies()}
        idle = start(browser, "alpha", "ADMIN")
        complete(idle, password)
        expect(idle.get_by_text("Active agents")).to_be_visible()
        check_cookies(idle)
        check_cookies(reviewer)
        print("AGE", flush=True)
        if sys.stdin.readline().strip() != "AGED":
            raise RuntimeError("Session aging failed")
        expect_revoked(idle)
        expect_revoked(reviewer)
        print("SWITCH", flush=True)
        if sys.stdin.readline().strip() != "STANDBY":
            raise RuntimeError("Standby provider unavailable")
        overlap = start(browser, "beta", "REVIEWER")
        complete(overlap, password)
        expect(overlap.get_by_text("Pending approvals")).to_be_visible()
        check_logout(overlap)
        print("RETIRE", flush=True)
        if sys.stdin.readline().strip() != "ORIGINAL":
            raise RuntimeError("Signing key retirement failed")
        old = start(browser, "alpha", "ADMIN")
        with old.expect_response(lambda r: r.url.startswith(ORIGIN + "/auth/callback?")) as rejected:
            complete(old, password)
        assert rejected.value.status == 401
        assert rejected.value.json()["detail"] == "Provider authentication failed"
        assert "__Host-vg-session" not in {c["name"] for c in old.context.cookies()}
        print("RESTORE", flush=True)
        if sys.stdin.readline().strip() != "STANDBY":
            raise RuntimeError("Standby provider unavailable")
        replacement = start(browser, "beta", "REVIEWER")
        complete(replacement, password)
        expect(replacement.get_by_text("Pending approvals")).to_be_visible()
        print("RESET_ALL", flush=True)
        if sys.stdin.readline().strip() != "RECOVERED":
            raise RuntimeError("Deployment recovery did not complete")
        expect_revoked(replacement)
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
