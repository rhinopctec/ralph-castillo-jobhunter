"""Covers the job sites, the Sources page and automatic cover letters. Sample data follows the real feeds; nothing here uses the network."""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import requests

from app import sources, tasks
from app.models import Application, AuditLog, Job, ScanRun, now_utc

AD = "Tier 1 help desk, Active Directory and Microsoft 365 support for end users. " * 6


class Reply:
    def __init__(self, body, status=200):
        self.status_code, self.content = status, (body if isinstance(body, str) else json.dumps(body)).encode()

    def json(self):
        return json.loads(self.content)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError("https://secret-address?app_key=hidden", response=self)


@pytest.fixture
def answer(monkeypatch):
    """Make every request return this reply, and record what was asked."""
    asked = []

    def use(reply):
        def call(url, **kwargs):
            asked.append((url, kwargs))
            return reply(url, kwargs) if callable(reply) else reply
        monkeypatch.setattr(sources.requests, "get", call)
        monkeypatch.setattr(sources.requests, "post", call)
        monkeypatch.setattr(sources.time, "sleep", lambda s: None)
        return asked
    return use


def dice_reply(body):
    text = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": json.dumps(body)}]}})
    return Reply(f"event: message\ndata: {text}\n\n")


def dice_ad(n, kinds, place="Houston, Texas, USA"):
    return {"guid": f"g{n}", "title": "Help Desk Analyst", "summary": "Tier 1 help desk", "companyName": f"Firm {n}", "jobLocation": {"displayName": place}, "workplaceTypes": kinds,
            "detailsPageUrl": f"https://www.dice.com/job-detail/g{n}", "salary": "USD 19.00 - 22.00 per hour", "employmentType": "Contract"}


def test_dice(answer, monkeypatch):
    def reply(url, kwargs):
        arguments = kwargs["json"]["params"]["arguments"]
        if "job_id" in arguments:
            return dice_reply({"description": "<b>Full</b> ad"})
        return dice_reply({"data": [dice_ad(1, ["On-Site"]), dice_ad(2, ["Remote"], "Austin, Texas, USA"), dice_ad(3, ["Remote", "On-Site"], "Franklin, Tennessee, USA")]})
    asked = answer(reply)
    sources.dice_jobs()
    assert len(asked) == 7 and all(k["json"]["params"]["arguments"]["workplace_types"] == ["Remote"] for _, k in asked), "remote searches only"
    asked.clear()
    monkeypatch.setenv("PROFILE_REMOTE_ONLY", "false")
    jobs, problems = sources.dice_jobs()
    by_id = {j["external_id"]: j for j in jobs}
    assert not problems and len(by_id) == 3 and len(asked) == 10, "seven remote searches and three near home, without repeats"
    assert [by_id[f"g{n}"]["workplace"] for n in (1, 2, 3)] == ["on-site", "remote", ""], "an ad that ticks every box is not taken as remote"
    assert by_id["g1"]["salary"] == "$19.00 - $22.00 per hour" and by_id["g1"]["more"]() == "Full ad"


def test_dice_is_retried_when_busy_and_reports_failure(answer):
    busy = Reply('data: {"jsonrpc":"2.0","id":1,"error":{"message":"Rate limit exceeded"}}')
    replies = iter([busy, dice_reply({"data": []})])
    answer(lambda *_: next(replies))
    assert sources.dice_call("search_jobs", {}) == {"data": []}
    answer(busy)
    assert "ValueError" in sources.dice_jobs()[1][0]


def test_a_busy_dice_does_not_hold_up_the_scan(answer):
    asked = answer(lambda url, k: Reply({}, 429) if "job_id" in k["json"]["params"]["arguments"] else dice_reply({"data": [dice_ad(n, ["Remote"], "") for n in range(9)]}))
    jobs, _ = sources.dice_jobs()
    asked.clear()
    for job in jobs:
        try:
            assert job["more"]() == ""
        except requests.HTTPError:
            pass
    assert len(asked) == 3 and jobs[0]["location"] == "Remote"


@pytest.mark.parametrize("fetch,body,company,salary", [
    (sources.himalayas_jobs, {"jobs": [{"guid": "h1", "title": "IT Help Desk", "companyName": "Acme", "locationRestrictions": ["United States"], "description": "<p>Hi</p>", "applicationLink": "https://himalayas.app/1", "minSalary": 40000, "maxSalary": 50000, "currency": "USD", "salaryPeriod": "annual"}]}, "Acme", "$40,000 - $50,000 per year"),
    (sources.jobicy_jobs, {"jobs": [{"id": 5, "jobTitle": "Help Desk &amp; More", "companyName": "Acme", "jobGeo": "USA", "jobType": ["Contract"], "jobDescription": "<p>Hi</p>", "url": "https://jobicy.com/5", "salaryMin": 20, "salaryMax": 25, "salaryCurrency": "USD", "salaryPeriod": "hourly"}]}, "Acme", "$20.00 - $25.00 per hour"),
    (sources.remotive_jobs, {"jobs": [{"id": 6, "title": "Help Desk", "company_name": "Acme", "candidate_required_location": "USA", "job_type": "full_time", "description": "<p>Hi</p>", "url": "https://remotive.com/6", "salary": ""}]}, "Acme", "Not listed"),
    (sources.remoteok_jobs, [{"legal": "notice"}, {"id": "7", "position": "Help Desk", "company": "Acme", "location": "US Only", "description": "<p>That\u00e2\u0080\u0099s it</p>", "url": "https://remoteok.com/7", "salary_min": 0, "salary_max": 0}], "Acme", "Not listed"),
    (sources.weworkremotely_jobs, "<?xml version='1.0'?><rss><channel><item><title>Acme: Help Desk</title><region>Anywhere in the World</region><country></country><type>Contract</type><description>&lt;p&gt;Hi&lt;/p&gt;</description><guid>https://weworkremotely.com/8</guid><link>https://weworkremotely.com/8?x=1</link></item></channel></rss>", "Acme", None),
])
def test_remote_boards(answer, fetch, body, company, salary):
    answer(Reply(body))
    (job,), problems = fetch()
    assert not problems and job["company"] == company and job["title"].startswith(("Help Desk", "IT Help Desk")) and "&amp;" not in job["title"]
    assert job["workplace"] == "remote" and job["url"].startswith("https://") and "<" not in job["description"]
    assert salary is None or job["salary"] == salary
    if fetch is sources.remoteok_jobs:
        assert job["description"] == "That’s it"


def test_usajobs_and_adzuna_need_keys_and_never_leak_them(answer, monkeypatch):
    monkeypatch.delenv("JOB_SITES")
    assert "USAJOBS_API_KEY" in sources.site_state("usajobs") and sources.site_state("dice") == "on"
    for name in ("USAJOBS_EMAIL", "USAJOBS_API_KEY", "ADZUNA_APP_ID", "ADZUNA_APP_KEY"):
        monkeypatch.setenv(name, "mine")
    assert sources.site_state("usajobs") == sources.site_state("adzuna") == "on"
    asked = answer(Reply({"SearchResult": {"SearchResultItems": [{"MatchedObjectId": "9", "MatchedObjectDescriptor": {
        "PositionTitle": "IT Specialist (Customer Support)", "OrganizationName": "Veterans Affairs", "PositionLocationDisplay": "Houston, Texas", "PositionURI": "https://www.usajobs.gov/job/9",
        "PositionRemuneration": [{"MinimumRange": "24.10", "MaximumRange": "31.33", "RateIntervalCode": "PH"}], "UserArea": {"Details": {"JobSummary": "Help desk", "MajorDuties": ["One", "Two"]}}}}]}}))
    (job,), problems = sources.usajobs_jobs()
    assert not problems and job["salary"] == "$24.10 - $31.33 per hour" and "One\nTwo" in job["description"] and asked[0][1]["headers"]["Authorization-Key"] == "mine"
    answer(Reply({"results": [{"id": 3, "title": "<strong>Help Desk</strong>", "company": {"display_name": "Acme"}, "location": {"display_name": "Houston, Harris County"}, "description": "x", "redirect_url": "https://www.adzuna.com/3", "salary_min": 1, "salary_max": 2, "salary_is_predicted": "1"}]}))
    (job,), problems = sources.adzuna_jobs()
    assert not problems and job["title"] == "Help Desk" and job["salary"] == "Not listed"
    answer(Reply({}, 403))
    jobs, problems = sources.adzuna_jobs()
    assert not jobs and "HTTP 403" in problems[0] and "hidden" not in str(problems)


def test_ashby(answer):
    answer(Reply({"jobs": [{"id": "a", "title": "Support Engineer", "location": "US", "workplaceType": "OnSite", "employmentType": "FullTime", "jobUrl": "https://jobs.ashbyhq.com/x/a", "descriptionPlain": "Hi", "isListed": True}, {"id": "b", "isListed": False}]}))
    (job,) = sources.ashby_jobs("x")
    assert (job["workplace"], job["employment_type"], job["salary"]) == ("on-site", "Full-Time", "Not listed")


def ad(n=1, source="dice", **fields):
    return {"source": source, "board": "", "external_id": str(n), "title": "Service Desk Analyst", "company": f"Firm {n}", "location": "Remote, US", "description": AD,
            "url": f"https://example.com/{source}/{n}", "workplace": "remote", **fields}


@pytest.fixture
def site(monkeypatch):
    """Replace Dice with fixed results and leave the other sites off."""
    monkeypatch.setenv("JOB_SITES", "dice")

    def use(*jobs, problems=()):
        calls = []
        entry = (*sources.SITES["dice"][:5], lambda: calls.append(1) or (list(jobs), list(problems)))
        monkeypatch.setitem(sources.SITES, "dice", entry)
        return calls
    return use


def test_a_site_is_checked_at_its_own_pace(site, db):
    calls = site(ad())
    assert tasks.scan_jobs()["added"] == 1
    tasks.scan_jobs()
    assert len(calls) == 1, "not due again yet"
    calls = site(problems=["help desk: HTTP 500"])
    db.query(tasks.Setting).delete()
    db.commit()
    tasks.scan_jobs()
    tasks.scan_jobs()
    assert len(calls) == 2, "a failed check is tried again at the next scan"
    assert "Dice, help desk: HTTP 500" in db.query(ScanRun).order_by(ScanRun.id.desc()).first().errors


def test_searches_do_not_close_jobs_until_they_are_old(site, db):
    db.add_all([Job(source="dice", external_id="old", title="A", url="https://example.com/a", discovered_at=now_utc() - timedelta(days=31)),
                Job(source="dice", external_id="recent", title="B", url="https://example.com/b")])
    db.commit()
    site()
    tasks.scan_jobs()
    assert {j.external_id: j.is_open for j in db.query(Job)} == {"old": False, "recent": True}


def test_near_home_full_ads_and_repeats(site, db, monkeypatch):
    def broken():
        raise requests.ConnectionError
    monkeypatch.setenv("PROFILE_REMOTE_ONLY", "false")
    site(ad(1, workplace="on-site", location="Sugar Land, Texas, USA", near=True, more=lambda: "Full help desk ad"), ad(2, workplace="on-site", location="Dallas, Texas, USA"), ad(3, more=broken))
    assert tasks.scan_jobs() == {"added": 2, "known": 0, "filtered": 1}
    assert {j.external_id: j.description[:9] for j in db.query(Job)} == {"1": "Full help", "3": AD[:9]}
    assert tasks.save_job(db, ad(3, source="remoteok", company="FIRM 3")) == "known", "the same job on a second site"
    assert tasks.save_job(db, ad(9, source="remoteok", company="Firm 1", location="Austin, Texas", near=True, workplace="on-site")) == "added", "a different town is a different job"


def test_sources_page(web, db, monkeypatch):
    monkeypatch.delenv("JOB_SITES")
    monkeypatch.delenv("GREENHOUSE_BOARDS")
    text = web.get("/sources").text
    for words in ("Dice", "needs a free key", "huntress", "indeed.com/jobs?q=help+desk&amp;l=Remote", "linkedin.com/jobs/search", "ziprecruiter.com", "glassdoor.com", "monster.com", "careerbuilder.com"):
        assert words in text, words
    assert "near Houston" not in text
    monkeypatch.setenv("PROFILE_REMOTE_ONLY", "false")
    assert "near Houston" in web.get("/sources").text


# ---------- Automatic cover letters ----------

@pytest.fixture
def auto(site, queued, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("AUTO_DRAFT_MIN_SCORE", "60")
    return SimpleNamespace(site=site, queued=queued)


def test_strong_matches_get_a_letter_that_waits_for_approval(auto, web, db):
    auto.site(ad(1), ad(2, company="Firm 1", title="Help Desk Technician"), ad(3, description="Help desk, tier 1, Active Directory, Microsoft 365"), ad(4, title="Security Architect", description="Writing " * 60))
    tasks.scan_jobs()
    record = db.query(Application).one()
    assert auto.queued == [("app.tasks.tailor_application", (record.id,))], "one per employer, and only when the ad is detailed and the match is strong"
    assert (record.status, record.ai_status, record.user_approved) == ("draft", "queued", False)
    record.ai_status = "done"
    db.commit()
    assert "Applications written for you" in web.get("/").text
    db.query(tasks.Setting).delete()
    db.commit()
    tasks.scan_jobs()
    assert len(auto.queued) == 1, "the same employer is not drafted again"


@pytest.mark.parametrize("name,value,expected", [("AUTO_DRAFT_PER_DAY", "2", 2), ("AUTO_DRAFT_PER_DAY", "0", 0), ("AI_DAILY_LIMIT", "1", 1), ("ANTHROPIC_API_KEY", "", 0), ("AUTO_DRAFT_MIN_SCORE", "100", 0)])
def test_automatic_letters_respect_the_limits(auto, db, monkeypatch, name, value, expected):
    monkeypatch.setenv(name, value)
    auto.site(*[ad(n) for n in range(5)])
    tasks.scan_jobs()
    tasks.auto_draft(db)
    assert len(auto.queued) == db.query(AuditLog).filter_by(action="ai_draft").count() == expected


def test_ai_tailoring_is_easy_to_find(web, db, queued, monkeypatch):
    db.add(Job(title="Help Desk", company="Acme", url="https://example.com/1", score=80))
    db.commit()
    job = db.query(Job).one()
    assert "Turn on AI resume tailoring" in web.get("/").text and "AI tailoring is off" in web.get(f"/job/{job.id}").text
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    assert "Turn on AI resume tailoring" not in web.get("/").text
    assert "Tailoring this application" in web.submit(f"/job/{job.id}/prepare", use_ai="true").text
    assert queued == [("app.tasks.tailor_application", (db.query(Application).one().id,))]


def test_the_current_employer_is_left_out(site, db):
    assert tasks.current_employers(db) == {"catapult systems", "quisitive"}
    site(ad(1, company="Quisitive, LLC"), ad(2))
    assert tasks.scan_jobs() == {"added": 1, "known": 0, "filtered": 1}


def test_only_fully_remote_jobs_are_kept(site, db):
    db.add_all([Job(source="dice", external_id="x", title="A", url="https://example.com/a", remote=False), Job(source="manual", external_id="y", title="B", url="https://example.com/b", remote=False)])
    db.commit()
    site(ad(1), ad(2, more=lambda: AD + "This is a hybrid position."), ad(3, workplace="", location="Austin, Texas"), ad(4, workplace="on-site", location="Houston, Texas", near=True))
    assert tasks.scan_jobs() == {"added": 1, "known": 0, "filtered": 3}
    assert {j.external_id: j.status for j in db.query(Job)} == {"1": "new", "x": "dismissed", "y": "new"}, "jobs added by hand are left alone"
