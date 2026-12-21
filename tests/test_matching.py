"""Covers the scanning, filtering and scoring bugs found in the first version."""
import pytest

from app import sources, tasks
from app.models import Job, ScanRun
from app.scoring import is_remote, score_job


def item(n=1, **fields):
    return {"source": "greenhouse", "board": "acme", "external_id": str(n), "title": "Service Desk Analyst", "company": "Acme", "location": "Remote, US",
            "description": "Tier 1 help desk, Active Directory and Microsoft 365 support for end users.", "url": f"https://example.com/{n}", "workplace": "", **fields}


@pytest.fixture
def scan(db, monkeypatch):
    def run(*items, error=None):
        monkeypatch.setattr(tasks, "configured_feeds", lambda: [("greenhouse", "acme", None if error else list(items), error)])
        return tasks.scan_jobs()
    return run


def test_filters_leave_out_weak_and_far_jobs(scan, db, monkeypatch):
    counts = scan(item(1), item(2, title="Office Chef", description="Cooking"), item(3, location="Denver, CO", description="Help desk, on site."),
                  item(4, location="Houston, TX", description="Help desk, tier 1, on site."), item(5, location="Remote, India"))
    assert counts == {"added": 1, "known": 0, "filtered": 4}, "only the remote U.S. job is kept"
    monkeypatch.setenv("PROFILE_REMOTE_ONLY", "false")
    assert scan(item(4, location="Houston, TX", description="Help desk, tier 1, on site."), item(3, location="Denver, CO", description="Help desk, on site."))["added"] == 1


def test_one_bad_posting_does_not_stop_the_scan(scan, db):
    counts = scan(item(1, title="Help Desk " + "x" * 900, location="Remote, US " * 80), item(2, description="help desk remote \x00 tier 1"), item(3))
    assert counts["added"] >= 2
    run = db.query(ScanRun).one()
    assert run.finished_at and ("could not save" in run.errors) == (counts["added"] == 2)


def test_known_jobs_are_not_added_twice_and_closed_jobs_are_marked(scan, db):
    scan(item(1), item(2))
    assert scan(item(1)) == {"added": 0, "known": 1, "filtered": 0}
    assert {j.external_id: j.is_open for j in db.query(Job)} == {"1": True, "2": False}
    scan(error="HTTP 500")
    assert db.query(Job).filter_by(external_id="1").one().is_open, "a failed feed must not close jobs"


def test_unsafe_links_are_ignored(scan):
    assert scan(item(1, url="javascript:alert(1)"))["filtered"] == 1


def test_senior_and_support_roles_compete_on_equal_terms():
    senior, _, a = score_job("Senior Security Engineer", "Microsoft Sentinel, Defender XDR, SIEM, incident response, Entra, Azure", "Remote")
    support, _, b = score_job("Help Desk Technician", "Tier 1 support, Active Directory, Microsoft 365, Windows, troubleshooting", "Remote")
    assert (a, b) == ("senior", "support")
    assert senior >= 65 and support >= 65 and abs(senior - support) <= 20
    assert score_job("Security Officer", "Patrol the building, weekend shifts")[0] == 0


def test_support_preferences():
    base = score_job("Help Desk Technician", "help desk", "Remote")[0]
    assert score_job("Help Desk Technician", "help desk, overnight and weekend shifts, 6 month contract, start immediately", "Remote")[0] == base + 15
    assert score_job("Help Desk Technician", "help desk $14 - $16 per hour", "Remote")[0] < 40
    assert score_job("Help Desk Technician", "help desk $18 - $25/hour", "Remote")[0] == base
    assert score_job("Help Desk Technician", "help desk $32/hr", "Remote")[0] == base, "better pay is never marked down"
    senior = "Sentinel SIEM incident response"
    assert score_job("Senior Security Engineer", senior + " $14/hr contract", "Remote")[0] == score_job("Senior Security Engineer", senior, "Remote")[0]


@pytest.mark.parametrize("args,expected", [
    (("Analyst", "", "Remote - US"), True), (("Analyst", "This is a fully remote position.", "Austin"), True), (("Analyst", "You will support remote users.", "Austin"), False),
    (("Analyst", "This is not a remote position.", "Austin"), False), (("Analyst", "", "Hybrid - Remote/Austin"), False), (("Analyst", "", "Austin", "remote"), True),
    (("Analyst", "This is a hybrid role.", "Remote"), False), (("Analyst", "You will work 3 days per week in the office.", "Austin", "remote"), False), (("Analyst", "Support our hybrid cloud environment.", "Remote"), True)])
def test_remote_detection(args, expected):
    assert is_remote(*args) is expected


def test_feed_text_is_cleaned():
    assert sources.to_text("&lt;p&gt;Hello &amp;amp; welcome&lt;/p&gt;&lt;ul&gt;&lt;li&gt;One&lt;/li&gt;&lt;/ul&gt;&lt;script&gt;x()&lt;/script&gt;") == "Hello & welcome\n- One"


def test_a_broken_board_does_not_stop_the_others(monkeypatch):
    monkeypatch.setenv("GREENHOUSE_BOARDS", "bad,../evil,good")
    monkeypatch.setattr(sources, "greenhouse_jobs", lambda b: [item()] if b == "good" else 1 / 0)
    monkeypatch.setattr(sources, "requests", sources.requests)
    feeds = {board: (jobs, error) for _, board, jobs, error in sources.configured_feeds()}
    # The fetch function is looked up when the generator starts, so all three outcomes are visible here.
    assert feeds["bad"][1] == "ZeroDivisionError" and "valid" in feeds["../evil"][1] and len(feeds["good"][0]) == 1


def test_job_leaves_the_new_list_once_opened(web, db):
    db.add(Job(title="Help Desk", company="Acme", url="https://example.com/1", score=80))
    db.commit()
    job = db.query(Job).one()
    assert job.status == "new"
    web.get(f"/job/{job.id}")
    db.refresh(job)
    assert job.status == "reviewed"
    web.submit(f"/job/{job.id}/status", status="dismissed")
    assert "Help Desk" not in web.get("/jobs").text and "Help Desk" in web.get("/jobs?show=dismissed").text


def test_old_databases_are_upgraded(db):
    from sqlalchemy import text

    from app import db as database
    with database.engine.begin() as c:
        c.execute(text("DROP TABLE jobs"))
        c.execute(text("CREATE TABLE jobs (id serial primary key, source varchar(40), external_id varchar(300), title varchar(300), company varchar(300), location varchar(300), remote boolean, employment_type varchar(100), salary varchar(200), description text, url text unique, score integer, status varchar(40), discovered_at timestamptz)"))
        c.execute(text("INSERT INTO jobs (title, url, status) VALUES ('Old job', 'https://example.com/old', 'new')"))
    database.ensure_schema()
    job = db.query(Job).one()
    assert job.title == "Old job" and job.is_open is True and job.track == "senior"
