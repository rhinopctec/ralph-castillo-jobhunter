"""Drives the real containers through a browser and takes screenshots. Usage: python tests/smoke.py <url> <setup code>"""
import sys
from pathlib import Path
from urllib.parse import unquote

from playwright.sync_api import Error, sync_playwright

url, code = sys.argv[1:]
shots = Path("screenshots")
shots.mkdir(exist_ok=True)
with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_context(ignore_https_errors=True, viewport={"width": 1200, "height": 900}).new_page()
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" and "ERR_NETWORK_CHANGED" not in m.text else None)

    def visit(address):
        for attempt in range(5):  # the browser drops a page while containers are still joining the network
            try:
                return page.goto(address)
            except Error as exc:
                if "ERR_NETWORK_CHANGED" not in str(exc) or attempt == 4:
                    raise
                page.wait_for_timeout(2000)
    visit(url)
    problems.clear()  # a first load that was retried also logs an error; everything after this counts
    page.screenshot(path=shots / "1-setup.png")
    for field, value in (("code", code), ("username", "owner"), ("password", "a long test password"), ("again", "a long test password")):
        page.fill(f"#{field}", value)
    page.click("text=Create account >> visible=true >> nth=-1")
    page.wait_for_selector("h1:has-text('Dashboard')")
    page.click("text=Run scan now")
    page.wait_for_selector("text=Scan queued")
    for _ in range(20):
        visit(url)
        if page.locator("text=Last scan").count():
            break
        page.wait_for_timeout(1000)
    else:
        sys.exit("The worker never finished a scan")
    for n, (title, text) in enumerate((("Overnight Service Desk Analyst", "Tier 1 help desk, Active Directory, Microsoft 365, overnight shift, $20 - $24 per hour"),
                                       ("Senior Security Engineer", "Microsoft Sentinel, Defender XDR, SIEM, incident response, Entra ID, Zero Trust"))):
        page.goto(f"{url}/add-job")
        for field, value in (("title", title), ("company", f"Example {n}"), ("url", f"https://example.com/{n}"), ("location", "Remote, US"), ("description", text)):
            page.fill(f"#{field}", value)
        page.click("button.primary")
        page.click("text=Prepare application")
        page.wait_for_selector("#cover")
        page.screenshot(path=shots / f"2-draft-{n}.png", full_page=True)
        page.click("text=Save and approve")
        page.wait_for_selector("h2:has-text('Send it')")
        page.check("input[name=confirm]")
        page.click("text=Record as sent")
        page.wait_for_selector("h2:has-text('What happened next?')")
        if n:
            page.click("button:has-text('Interview')")
    page.goto(f"{url}/add-job")
    for field, value in (("title", "Desktop Support Specialist"), ("company", "Example 2"), ("url", "https://example.com/2"), ("location", "Remote, US")):
        page.fill(f"#{field}", value)
    page.click("button.primary")
    page.click("button:has-text('I applied')")
    page.wait_for_selector("text=You marked it as sent")
    page.goto(f"{url}/answers")
    page.fill("#sheet", "Sponsorship needed?\nNo\n\nPay")
    page.click("text=Save answers")
    page.click("dd:has-text('No') >> nth=0")
    assert page.evaluate("getSelection().toString()").strip() == "No", "one click selects the whole answer"
    # The bookmark, clicked on a page as locked down as a job site can be
    page.goto(f"{url}/clip")
    bookmark = page.get_attribute("a:has-text('Send to JobHunter')", "href")
    page.context.route("https://jobs.example/**", lambda r: r.fulfill(content_type="text/html; charset=utf-8", body="<h1>Help Desk</h1><p>100% remote & more + \u00e9</p>", headers={
        "Content-Security-Policy": "default-src 'none'; form-action 'none'; connect-src 'none'", "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Embedder-Policy": "require-corp"}))
    site = page.context.new_page()
    site.goto("https://jobs.example/view?id=7&x=a+b")
    with page.context.expect_page() as opened:
        site.evaluate(unquote(bookmark.removeprefix("javascript:")))
    clip = opened.value
    clip.wait_for_function("document.getElementById('text').value")
    assert "100% remote & more + \u00e9" in clip.input_value("#text") and clip.input_value("#url") == "https://jobs.example/view?id=7&x=a+b", (clip.input_value("#text"), clip.input_value("#url"))
    assert clip.url == f"{url}/clip" and not clip.is_visible("#setup")
    clip.screenshot(path=shots / "3-clip-filled.png", full_page=True)
    clip.close()
    site.close()
    for name in ("clip", "extension", "", "jobs?show=all", "sources", "applications", "analytics", "answers", "profile", "authorizations", "settings"):
        page.goto(f"{url}/{name}")
        page.screenshot(path=shots / f"3-{name.split('?')[0] or 'dashboard'}.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 800})
    for name in ("", "job/1", "analytics", "answers", "settings"):
        page.goto(f"{url}/{name}")
        assert page.evaluate("document.documentElement.scrollWidth") <= 390, f"/{name} scrolls sideways on a phone"
        page.screenshot(path=shots / f"4-phone-{name.replace('/', '-') or 'dashboard'}.png")
    browser.close()
if problems:
    sys.exit("Browser errors: " + "; ".join(problems))
print("Smoke test passed")
