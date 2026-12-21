"""Covers the alert mailbox. A small mail server on this machine stands in for the real one; the emails follow the sites' usual layout."""
import imaplib
import re
import socketserver
import threading
from datetime import timedelta

import pytest

from app import alerts, tasks
from app.alerts import Mailbox, MailboxError, parse_jobs
from app.models import Application, Job, ScanRun, Setting, now_utc

INDEED = """<html><head><style>.x{color:red}</style></head><body><p>30+ new help desk jobs in Remote</p>
<table><tr><td><a href="https://www.indeed.com/rc/clk/dl?jk=0123456789abcdef&amp;from=ja"><b>Help Desk Technician</b></a></td></tr><tr><td>Acme Health</td><td>3.9</td></tr><tr><td>Remote</td></tr>
<tr><td>$20 - $24 an hour</td></tr><tr><td>Easily apply</td></tr><tr><td>Tier 1 support with Active Directory for end users.</td></tr><tr><td>2 days ago</td></tr></table>
<a href="https://cts.indeed.com/v3/AAA"><table><tr><td>Service Desk Analyst</td></tr><tr><td>Beta Corp - Remote in Texas</td></tr></table></a>
<a href="https://cts.indeed.com/v3/BBB">Desktop Support Specialist</a><div>Gamma</div><div>Houston, TX 77002</div>
<a href="https://cts.indeed.com/v3/CCC">View all help desk jobs</a><a href="https://evil.example/viewjob?jk=ffffffffffffffff">Help Desk Lead</a><p>Evil</p><p>Remote</p>
<p><a href="https://cts.indeed.com/v3/DDD">Unsubscribe</a> Indeed privacy policy</p><p>Remote</p></body></html>"""
LINKEDIN = """<table><tr><td><a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=secret"><img src="x"></a></td>
<td><a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=other">Senior Security Engineer</a><p>Delta · United States (Remote)</p><p>Actively recruiting</p></td></tr></table>
<a href="https://www.linkedin.com/comm/jobs/search?x=1">See all jobs</a>"""
ZIP = """<a href="https://www.ziprecruiter.com/ekm/AAA">IT Support Specialist</a><br><a href="https://www.ziprecruiter.com/ekm/BBB">Epsilon LLC</a> &bull; Remote<br>$22/hr<br><a href="https://www.ziprecruiter.com/ekm/CCC">1-Click Apply</a>"""


def test_indeed_alert():
    one, two, three = parse_jobs("indeed_alert", INDEED)
    assert (one["title"], one["company"], one["location"], one["salary"]) == ("Help Desk Technician", "Acme Health", "Remote", "$20 - $24 an hour")
    assert one["url"] == "https://www.indeed.com/viewjob?jk=0123456789abcdef" and one["description"] == "Tier 1 support with Active Directory for end users."
    assert (two["title"], two["company"], two["location"], two["url"]) == ("Service Desk Analyst", "Beta Corp", "Remote in Texas", "https://cts.indeed.com/v3/AAA")
    assert (three["company"], three["location"]) == ("Gamma", "Houston, TX 77002"), "the link to another site is not taken as a job"
    again = parse_jobs("indeed_alert", INDEED.replace("v3/AAA", "v3/ZZZ"))
    assert again[1]["external_id"] == two["external_id"], "tracking links change with every email, the job does not"


def test_linkedin_and_ziprecruiter_alerts():
    (job,) = parse_jobs("linkedin_alert", LINKEDIN)
    assert (job["title"], job["company"], job["location"], job["url"]) == ("Senior Security Engineer", "Delta", "United States (Remote)", "https://www.linkedin.com/jobs/view/4012345678/")
    (job,) = parse_jobs("ziprecruiter_alert", ZIP)
    assert (job["title"], job["company"], job["location"], job["salary"]) == ("IT Support Specialist", "Epsilon LLC", "Remote", "$22/hr")


@pytest.mark.parametrize("link", ["http://www.indeed.com/viewjob?jk=0123456789abcdef", "https://indeed.com.evil.example/viewjob?jk=0123456789abcdef", "javascript:alert(1)//indeed.com/viewjob?jk=0123456789abcdef",
                                  "https://www.indeed.com@evil.example/viewjob?jk=0123456789abcdef", "https://[bad/viewjob?jk=0123456789abcdef", ""])
def test_unsafe_links_are_ignored(link):
    assert parse_jobs("indeed_alert", f'<a href="{link}">Help Desk Technician</a><p>Acme</p><p>Remote</p>') == []


def message(sender, subject, markup):
    return f"From: {sender}\r\nSubject: {subject}\r\nMIME-Version: 1.0\r\nContent-Type: text/html; charset=utf-8\r\n\r\n{markup}".encode()


@pytest.fixture
def server(monkeypatch):
    """A tiny mail server: a list of messages (number = place in the list), and a record of what was asked."""
    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = daemon_threads = True
        mail, asked, password, validity = [], [], "app password", 7

    class Session(socketserver.StreamRequestHandler):
        def handle(self):
            say = lambda text: self.wfile.write(text.encode() + b"\r\n")  # noqa: E731
            say("* OK ready")
            for line in self.rfile:
                tag, command, *rest = line.decode().strip().split(" ", 2)
                rest, box = rest[0] if rest else "", self.server
                box.asked.append(f"{command} {rest}")
                if command == "CAPABILITY":
                    say("* CAPABILITY IMAP4rev1")
                elif command == "LOGIN" and rest != f'jobs@example.com "{box.password}"':
                    say(f"{tag} NO wrong")
                    continue
                elif command == "EXAMINE":
                    say(f"* {len(box.mail)} EXISTS\r\n* OK [UIDVALIDITY {box.validity}] ok")
                elif command == "UID" and rest.startswith("SEARCH"):
                    start = re.search(r"UID (\d+):", rest)  # like real servers, "n:*" always includes the newest message
                    say("* SEARCH " + " ".join(str(n + 1) for n in range(len(box.mail)) if not start or n + 1 >= int(start[1]) or n + 1 == len(box.mail)))
                elif command == "UID":
                    n = int(rest.split()[1])
                    raw = box.mail[n - 1]
                    raw = raw.split(b"\r\n\r\n")[0] + b"\r\n\r\n" if "HEADER" in rest else raw
                    self.wfile.write(f"* {n} FETCH (UID {n} BODY[] {{{len(raw)}}}\r\n".encode() + raw + b")\r\n")
                say(f"{tag} OK done")
    with Server(("127.0.0.1", 0), Session) as box:
        box.mail, box.asked = [], []
        threading.Thread(target=box.serve_forever, daemon=True).start()
        monkeypatch.setattr(alerts.imaplib, "IMAP4_SSL", lambda host, port, ssl_context, timeout: imaplib.IMAP4("127.0.0.1", box.server_address[1], timeout))
        yield box
        box.shutdown()


def test_only_alerts_are_opened_and_only_once(server):
    server.mail += [message("Friend <me@friend.example>", "Private", "secret"), message("Indeed <alert@indeed.com>", "30 new jobs", INDEED), message("x@notindeed.com", "jobs", INDEED),
                    message("Indeed Apply <indeedapply@indeed.com>", "Indeed Application: Help Desk Technician", INDEED)]
    with Mailbox("mail.example.com", "jobs@example.com", "app password") as box:
        mail, seen = box.new_alerts({})
    assert list(mail) == ["indeed_alert"] and len(mail["indeed_alert"]) == 1 and seen == {"validity": "7", "uid": 4}
    assert [a.split()[2] for a in server.asked if "BODY.PEEK[]" in a] == ["2"], "other mail is never opened"
    assert not any(a.startswith(("SELECT", "STORE", "UID STORE", "UID COPY")) for a in server.asked), "the mailbox is never changed"
    with Mailbox("mail.example.com", "jobs@example.com", "app password") as box:
        assert box.new_alerts(seen)[0] == {}
        server.mail.append(message("jobalerts-noreply@linkedin.com", "New jobs", LINKEDIN))
        assert list(box.new_alerts(seen)[0]) == ["linkedin_alert"]
        assert set(box.new_alerts({"validity": "6", "uid": 99})[0]) == {"indeed_alert", "linkedin_alert"}, "a rebuilt mailbox is read again"


def test_mailbox_problems_are_explained_without_the_password(server):
    for host, user, password, words in (("mail.example.com", "jobs@example.com", "wrong-one", "did not accept"), ("mail.example.com", "jobs@example.com", "wröng-one", "did not accept"),
                                        ("bad host", "jobs@example.com", "x", "not valid"), ("mail.example.com", 'a b"@example.com', "x", "not valid")):
        with pytest.raises(MailboxError, match=words) as found:
            with Mailbox(host, user, password):
                pass
        assert password not in str(found.value) or password == "x"


# ---------- In the app ----------

def connect(web, **data):
    return web.submit("/settings/mailbox", host="mail.example.com", user="jobs@example.com", **{"secret": "app password", "password": "correct horse battery", **data})


def test_mailbox_is_set_up_in_settings(web, db, server):
    for wrong, words in (({"password": "nope"}, "JobHunter password was not accepted"), ({"secret": "nope"}, "did not accept"), ({"host": "localhost"}, "not valid")):
        reply = web.submit("/settings/mailbox", **{"host": "mail.example.com", "user": "jobs@example.com", "secret": "app password", "password": "correct horse battery", **wrong})
        assert reply.status_code == 400 and words in reply.text and not db.query(Setting).filter_by(key="mailbox").first()
    assert "Mailbox connected" in connect(web).text
    saved = db.query(Setting).filter_by(key="mailbox").one().value
    page = web.get("/settings").text
    assert "app password" not in saved and "gAAAA" in saved and "gAAAA" not in page and "jobs@example.com" in page
    server.password = "abcdefghijklmnop"
    assert "Mailbox connected" in connect(web, secret="abcd efgh ijkl mnop").text, "Google shows app passwords with spaces"
    web.submit("/settings/mailbox/remove")
    assert not db.query(Setting).filter(Setting.key.like("mailbox%")).count()


def test_alert_jobs_reach_the_app(web, db, server):
    server.mail += [message("Indeed <alert@indeed.com>", "New jobs", INDEED), message("jobalerts-noreply@linkedin.com", "New jobs", LINKEDIN)]
    connect(web)
    assert tasks.scan_jobs()["added"] == 3, "the on-site job is left out"
    assert tasks.scan_jobs() == {"added": 0, "known": 0, "filtered": 0}
    job = db.query(Job).filter_by(company="Acme Health").one()
    assert (job.source, job.remote, job.track, job.salary) == ("indeed_alert", True, "support", "$20 - $24 an hour")
    assert "From your job alerts" in web.get("/").text and "Indeed alerts" in web.get("/sources").text
    listed = web.get("/jobs?source=linkedin_alert").text
    assert "Senior Security Engineer" in listed and "Acme Health" not in listed
    before = job.score
    web.submit(f"/job/{job.id}/description", description="Help desk, Active Directory, Microsoft 365, Intune, Windows, ticketing, troubleshooting. " * 5)
    db.refresh(job)
    assert job.score > before and "Intune" in job.description
    job.discovered_at = now_utc() - timedelta(days=31)
    db.commit()
    tasks.scan_jobs()
    db.refresh(job)
    assert not job.is_open


def test_mailbox_trouble_is_shown_and_does_not_stop_the_scan(web, db, server):
    connect(web)
    server.mail.append(message("alert@indeed.com", "New jobs", "<p>A new layout</p>"))
    tasks.scan_jobs()
    assert "No jobs could be read in 1 of 1 new emails" in db.query(ScanRun).order_by(ScanRun.id.desc()).first().errors
    server.password = "changed"
    tasks.scan_jobs()
    run = db.query(ScanRun).order_by(ScanRun.id.desc()).first()
    assert run.finished_at and "Alert mailbox: The mail server did not accept" in run.errors
    assert "did not accept" in web.get("/settings").text and "did not accept" in web.get("/sources").text


# ---------- The morning list ----------

def add(db, n=1, **fields):
    job = Job(**{"source": "dice", "external_id": str(n), "title": "Help Desk Technician", "company": f"Firm {n}", "location": "Remote", "salary": "$22 per hour", "url": f"https://example.com/{n}", "remote": True,
                 "track": "support", "score": 80, "description": "Help desk with Active Directory. CCNA and Security+ preferred.", **fields})
    db.add(job)
    db.commit()
    return job


@pytest.fixture
def mail(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "mail.example")
    monkeypatch.setenv("MAIL_FROM", "me@example.com")
    outbox = []
    monkeypatch.setattr(tasks.notify, "send", lambda subject, body, **kw: outbox.append((subject, body, kw)))
    return outbox


def test_morning_list(db, mail):
    add(db)
    add(db, 2, company="FIRM 1", title="Service Desk Analyst", score=70)
    add(db, 3, source="indeed_alert", company="Gamma", description="")
    letter = add(db, 4, company="Delta", title="Security Engineer", track="senior", score=95, status="applying")
    add(db, 5, status="dismissed")
    db.add(Application(job_id=letter.id, track="senior", cover_letter="My own letter", ai_status="done", ai_notes="+ Sentinel\n- Needs five years in a SOC"))
    db.commit()
    tasks.daily_digest()
    (subject, body, extra), = mail
    assert subject == "JobHunter: 3 jobs for this morning" and body.index("Delta") < body.index("Firm 1") < body.index("Gamma")
    for words in ("Pay: $22 per hour", "80 of 100", "help desk", "CCNA; ", "Security+ (you have it in progress)", "Needs five years in a SOC", "My own letter", "the Help Desk Technician role at Firm 1", "https://example.com/1", "only part of the ad", "/answers"):
        assert words.lower() in body.lower(), words
    assert "FIRM 1" not in body and "Firm 5" not in body and len(extra["attachments"]) == 2
    tasks.daily_digest()
    assert mail[1][0] == "JobHunter: 1 job for this morning" and "FIRM 1" in mail[1][1], "each job is listed once"


def test_a_failed_morning_email_is_tried_again(db, mail, monkeypatch):
    job = add(db)

    def fail(*a, **k):
        raise OSError
    monkeypatch.setattr(tasks.notify, "send", fail)
    tasks.daily_digest()
    db.refresh(job)
    assert not job.listed


# ---------- Answers and one-click tracking ----------

def test_answer_sheet(web, db):
    page = web.get("/answers").text
    assert "still need an answer" in page and "IDEA Public Schools" in page and "CompTIA A+" in page
    web.submit("/answers", sheet="Sponsorship?\r\nNo\r\n \r\nExpected pay\r\n\r\nNotes <b>\r\nOne\r\nTwo")
    page = web.get("/answers").text
    assert "<dt>Sponsorship?</dt><dd class=\"preline\">No</dd>" in page and "One\nTwo" in page and "1 still needs an answer" in page and "Notes <b>" not in page


def test_one_click_applied(web, db, mail):
    job, twin, other = add(db, company="Acme, Inc."), add(db, 2, source="adzuna", company="ACME", title="Help Desk Technician (Remote)"), add(db, 3, company="Acme", title="Service Desk Analyst")
    page = web.submit(f"/job/{job.id}/applied", back="/jobs")
    web.submit(f"/job/{job.id}/applied")
    assert page.url.path == "/jobs" and "Recorded as sent" in page.text
    app = db.query(Application).one()
    assert app.status == "submitted" and app.submission_method == "manual" and app.submitted_at
    for row in (twin, other):
        db.refresh(row)
    assert (twin.status, other.status) == ("dismissed", "new"), "the same opening on another site goes, a different job stays"
    assert "already applied to this opening" in web.get(f"/job/{twin.id}").text
    app.submitted_at = now_utc() - timedelta(days=8)
    db.commit()
    assert "I followed up" in web.get("/").text and "consider a follow-up" in tasks.digest_text(db)
    web.submit(f"/application/{app.id}/outcome", outcome="followed_up")
    assert "No reply after 7 days" not in web.get("/").text and "consider a follow-up" not in tasks.digest_text(db)
    web.submit(f"/application/{app.id}/outcome", outcome="undo")
    db.refresh(app)
    assert app.status == "draft" and app.submitted_at is None and not app.user_approved


def test_an_opening_is_never_sent_or_offered_twice(web, db, make_app, mail, monkeypatch):
    first, second = make_app(), make_app(external_id="43", url="https://example.com/43", source="lever")
    web.submit(f"/job/{first.job_id}/applied")
    page = web.submit(f"/application/{second.id}/submit", method="email", email_to="jobs@acme.example", confirm="true")
    db.refresh(second)
    assert "already applied" in page.text and second.status == "approved" and mail == []
    monkeypatch.setattr(tasks, "configured_feeds", lambda: iter([("lever", "x", [{"source": "lever", "board": "x", "external_id": "9", "title": "Help Desk Technician", "company": "ACME LLC", "location": "Remote", "description": "Tier 1", "url": "https://example.com/9"}], None)]))
    assert tasks.scan_jobs() == {"added": 0, "known": 1, "filtered": 0}


def test_instant_emails_are_off_unless_asked_for(db, mail, monkeypatch):
    add(db)
    tasks.scan_jobs()
    assert mail == []
    monkeypatch.setenv("INSTANT_ALERTS", "true")
    tasks.scan_jobs()
    assert len(mail) == 1
