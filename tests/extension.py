"""Uses the real extension in a real browser window, with real key presses. Usage: python tests/extension.py <url> <setup code>
Certificate checks stay on, as they are for the owner. Needs a display, xdotool and an AI stand-in (tests/fake_ai.py)."""
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from playwright.sync_api import Error, expect, sync_playwright

url, code = sys.argv[1:]
shots, work = Path("screenshots"), Path(tempfile.mkdtemp())
shots.mkdir(exist_ok=True)
AD = "<h1>Help Desk Technician</h1><p>Acme Clinics</p>" + "<p>Answer tickets from clinic staff and support Microsoft 365 and Active Directory.</p>" * 6
LOCKED = {"Content-Security-Policy": "default-src 'none'; form-action 'none'; connect-src 'none'", "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Embedder-Policy": "require-corp"}


def sign_in(page, *fields):
    for field, value in fields:
        page.fill(f"#{field}", value)
    page.click("main button >> visible=true >> nth=-1")
    page.wait_for_selector("h1:has-text('Dashboard')")


def job_page(route):
    route.fulfill(content_type="text/html; charset=utf-8", headers=LOCKED, body=AD + ("<p>Work Location: In person</p>" if "office" in route.request.url else "<p>This is a fully remote position.</p>"))


def press_icon(page, worker):
    """Alt+J is the icon's shortcut. The browser itself handles it, just as it handles a click on the icon."""
    before = worker.evaluate("chrome.storage.session.get('app').then(s => s.app || 0)")
    page.bring_to_front()
    page.wait_for_timeout(800)
    subprocess.run(["xdotool", "key", "alt+j"], check=True)
    for _ in range(40):
        time.sleep(0.5)
        if worker.evaluate("chrome.storage.session.get('app').then(s => s.app || 0)") != before:
            return
    page.screenshot(path=shots / "5-failed.png")
    subprocess.run(["import", "-window", "root", str(shots / "5-window-failed.png")])
    sys.exit(f"The panel did not take the job. Panels open: {worker.evaluate('chrome.runtime.getContexts({}).then(c => c.map(x => x.contextType))')}, stored: {worker.evaluate('chrome.storage.session.get()')}")


with sync_playwright() as p:
    # Set up the account and download the owner's copy
    first = p.chromium.launch().new_context(ignore_https_errors=True)
    page = first.new_page()
    page.goto(url)
    sign_in(page, ("code", code), ("username", "owner"), ("password", "a long test password"), ("again", "a long test password"))
    page.goto(f"{url}/extension")
    page.screenshot(path=shots / "5-setup.png", full_page=True)
    with page.expect_download() as download:
        page.click("text=Download the extension")
    zipfile.ZipFile(download.value.path()).extractall(work)
    folder = work / "jobhunter-extension"

    browser = p.chromium.launch_persistent_context(work / "profile", channel="chromium", headless=False, viewport={"width": 1100, "height": 800}, args=[f"--disable-extensions-except={folder}", f"--load-extension={folder}"])
    worker = browser.service_workers[0] if browser.service_workers else browser.wait_for_event("serviceworker")
    home = f"chrome-extension://{worker.url.split('/')[2]}/panel.html"
    browser.route("https://jobs.example/**", job_page)
    problems = []

    # Before the certificate is accepted, the panel says what to do
    panel = browser.new_page()
    panel.goto(home)
    expect(panel.locator("main")).to_contain_text("Tailor your application")
    worker.evaluate("chrome.storage.session.set({page: {text: 'x', url: 'https://jobs.example/0', at: 1}})")
    expect(panel.locator("main")).to_contain_text("Cannot reach JobHunter")
    panel.close()
    site = browser.new_page()
    try:
        site.goto(url)
        sys.exit("The browser should have warned about the certificate")
    except Error as exc:
        assert "ERR_CERT" in str(exc), exc
    site.wait_for_timeout(500)
    site.keyboard.type("thisisunsafe")  # Chrome's own way past the warning, the same as Advanced > Proceed
    site.wait_for_selector("h1:has-text('Sign in')", timeout=15000)

    # A remote job, from the shortcut to the files
    job = browser.new_page()
    job.goto("https://jobs.example/view/1")
    press_icon(job, worker)
    assert "SIDE_PANEL" in worker.evaluate("chrome.runtime.getContexts({}).then(c => c.map(x => x.contextType))"), "the panel opens beside the job"
    panel = browser.new_page()
    panel.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    panel.set_viewport_size({"width": 380, "height": 800})
    panel.goto(home)
    body = panel.locator("main")
    expect(body).to_contain_text("Use it", timeout=60000)
    for words in ("Help Desk Technician", "Acme Clinics", "Patient help for clinic staff", "ServiceNow", "Cut unplanned downtime", "Was: ", "I would like to support your staff"):
        expect(body).to_contain_text(words)
    panel.screenshot(path=shots / "5-panel-ready.png", full_page=True)
    job.bring_to_front()
    job.wait_for_timeout(1500)
    subprocess.run(["import", "-window", "root", str(shots / "5-window.png")], check=True)
    panel.bring_to_front()
    for words, name in (("Resume (PDF)", "Resume"), ("Cover letter (PDF)", "Cover_Letter")):
        with panel.expect_download() as download:
            panel.click(f"button:has-text('{words}')")
        assert name in download.value.suggested_filename and download.value.suggested_filename.endswith(".pdf"), download.value.suggested_filename
        assert Path(download.value.path()).read_bytes().startswith(b"%PDF")
    panel.click("text=I applied")
    expect(body).to_contain_text("You applied to this job")
    panel.close()

    # A job in an office stops before anything is written, and the owner decides
    job.goto("https://jobs.example/office/2")
    press_icon(job, worker)
    panel = browser.new_page()
    panel.set_viewport_size({"width": 380, "height": 800})
    panel.goto(home)
    body = panel.locator("main")
    expect(body).to_contain_text("This job is on-site", timeout=60000)
    panel.screenshot(path=shots / "5-panel-not-remote.png", full_page=True)
    panel.click("text=Tailor it anyway")
    expect(body).to_contain_text("Use it", timeout=60000)

    # A newer copy, or turning it off, stops this one
    page.goto(f"{url}/extension")
    page.click("text=Disconnect it")
    panel.reload()
    expect(body).to_contain_text("no longer connected")
    browser.close()
if problems:
    sys.exit("Browser errors: " + "; ".join(problems))
print("Extension test passed")
