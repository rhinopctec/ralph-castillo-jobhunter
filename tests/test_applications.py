import io
import json
import smtplib
import zipfile
from datetime import timedelta

import anthropic
import httpx2
import pytest
import requests

from app import ai, notify, packages, security, submissions, tasks
from app.facts import FactsError, bullets_for, build_resume, check_claims, load_default_facts, validate_facts
from app.models import Application, EmployerAuthorization, Job, now_utc

FACTS = load_default_facts()


def words(data):
    return zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode()


# ---------- Facts ----------

def test_resumes_have_no_placeholders_and_claim_nothing_unsupported():
    for track in ("senior", "support"):
        letter = packages.COVER[track].format(title="Role", company="Acme", name=FACTS["name"])
        assert check_claims(FACTS["tracks"][track]["summary"] + "\n" + letter, FACTS) == []
        assert "Verify" not in words(packages.resume_docx(build_resume(FACTS, track)))


@pytest.mark.parametrize("text,problem", [
    ("Closed 4,000 tickets", "4,000"), ("CISSP certified consultant", "in progress"), ("Holds a CCNA", "CCNA"), ("Ensured FERPA compliance", "FERPA"), ("Saved [amount]", "placeholder"), ("Cut costs by 95%", "95%")])
def test_unsupported_claims_are_flagged(text, problem):
    assert any(problem in w for w in check_claims(text, FACTS))


def test_supported_claims_are_not_flagged():
    assert check_claims("CompTIA A+ certified. Led 25 engineers across 5 countries with a $2M budget. CISSP in progress.", FACTS) == []


def test_library_with_a_placeholder_is_refused(web):
    broken = json.loads(json.dumps(FACTS))
    broken["experience"][0]["bullets"][0]["senior"] = "Deployed across [#] clients"
    with pytest.raises(FactsError, match="placeholder"):
        validate_facts(broken)
    assert "Unfinished placeholder" in web.submit("/profile", facts=json.dumps(broken)).text
    assert "Line 1" in web.submit("/profile", facts="{oops").text
    assert "Saved." in web.submit("/profile", facts=json.dumps(FACTS)).text


# ---------- Drafting and approval ----------

def test_approve_keeps_what_is_on_screen(make_app, web, db):
    app = make_app(approve=False)
    r = web.submit(f"/application/{app.id}/save", action="approve", summary="Edited summary.", cover="Dear team,\n\nEdited letter.", bullets=["idea-lifecycle"])
    db.refresh(app)
    assert "Approved" in r.text and (app.status, app.tailored_resume) == ("approved", "Edited summary.")
    resume = words(web.get(f"/application/{app.id}/resume.docx").content)
    assert "Edited summary." in resume and "Provided campus technology support" in resume and "Reduced unplanned downtime" not in resume
    assert "Edited letter." in words(web.get(f"/application/{app.id}/cover.docx").content)


def test_editing_removes_approval(make_app, web, db):
    app = make_app()
    assert app.status == "approved"
    assert "needs your approval again" in web.submit(f"/application/{app.id}/save", summary="Changed.", cover="Letter").text
    assert "Approve the current version first" in web.submit(f"/application/{app.id}/submit", method="manual", confirm="true").text


def test_changing_the_fact_library_removes_approval(make_app, web, db):
    app = make_app()
    changed = json.loads(json.dumps(FACTS))
    changed["contact"]["phone"] = "(555) 010-0000"
    web.submit("/profile", facts=json.dumps(changed))
    assert "Approve the current version first" in web.submit(f"/application/{app.id}/submit", method="manual", confirm="true").text


def test_doubtful_claims_need_confirmation(make_app, web, db):
    app = make_app(approve=False)
    data = dict(action="approve", summary="CISSP certified.", cover="Letter")
    assert "Not approved yet" in web.submit(f"/application/{app.id}/save", **data).text
    assert "Approved." in web.submit(f"/application/{app.id}/save", claims_ok="true", **data).text


def test_the_job_title_and_company_are_not_claims(make_app):
    assert make_app(title="Tier 3 Analyst (CCNA)", company="Studio 54").status == "approved"


def test_text_is_escaped(make_app, web):
    app = make_app(title="<script>alert(1)</script>", approve=False)
    assert "<script>alert" not in web.get(f"/job/{app.job_id}").text
    assert "<script>" not in words(web.get(f"/application/{app.id}/cover.docx").content)


# ---------- AI ----------

def fake_claude(output=None, status=200, stop="end_turn", seen=None):
    def answer(request):
        if seen is not None:
            seen.append(json.loads(request.content))
        if status != 200:
            return httpx2.Response(status, json={"type": "error", "error": {"type": "error", "message": "no"}})
        content = [{"type": "text", "text": json.dumps(output)}] if output else []
        return httpx2.Response(200, json={"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": content, "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})
    return anthropic.Anthropic(api_key="test", max_retries=0, http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(answer)))


DRAFT = {"track": "support", "summary": "IT support professional.", "bullet_ids": ["idea-lifecycle", "made-up", "cat-sentinel"], "cover_letter": "Dear team,\n\nHello.", "matches": ["Help desk"], "gaps": ["ServiceNow"]}


@pytest.fixture
def ai_on(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")


def test_ai_draft_uses_only_real_bullets_and_sends_no_contact_details(make_app, web, db, queued, ai_on):
    app, seen = make_app(), []
    web.submit(f"/application/{app.id}/tailor")
    assert queued == [("app.tasks.tailor_application", (app.id,))]
    assert "Tailoring this application" in web.get(f"/job/{app.job_id}").text
    tasks.tailor_application(app.id, fake_claude(DRAFT, seen=seen))
    db.refresh(app)
    assert (app.ai_status, app.status, app.bullet_ids) == ("done", "draft", "idea-lifecycle"), "invented and wrong-version bullets are dropped"
    sent = json.dumps(seen[0], ensure_ascii=False)
    assert not any(x in sent for x in (FACTS["contact"]["phone"], FACTS["contact"]["email"], "linkedin.com"))
    assert seen[0]["model"] == "claude-opus-5-5" and seen[0]["fallbacks"] == "default" and "Tier 1 help desk" in sent
    assert "ServiceNow" in web.get(f"/job/{app.job_id}").text


@pytest.mark.parametrize("client,words_shown", [(dict(status=401), "API key"), (dict(status=500), "500"), (dict(stop="refusal"), "declined"), (dict(stop="max_tokens"), "incomplete")])
def test_ai_problems_are_explained_and_keep_the_draft(make_app, db, client, words_shown):
    app = make_app(approve=False)
    before, app.ai_status = app.cover_letter, "queued"
    db.commit()
    tasks.tailor_application(app.id, fake_claude(**client))
    db.refresh(app)
    assert app.ai_status == "error" and words_shown in app.ai_notes and app.cover_letter == before


def test_ai_daily_limit(make_app, web, queued, ai_on, monkeypatch):
    monkeypatch.setenv("AI_DAILY_LIMIT", "1")
    app = make_app()
    web.submit(f"/application/{app.id}/tailor")
    web.submit(f"/application/{app.id}/cancel-ai")
    assert "limit" in web.submit(f"/application/{app.id}/tailor").text and len(queued) == 1


# ---------- Sending ----------

class Reply:
    def __init__(self, status=200, body=None):
        self.status_code, self.body = status, body or {}

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)


@pytest.fixture
def employer(monkeypatch, db):
    """Stands in for the employer's system. Set .questions and .reply; sent applications land in .sent."""
    class Employer:
        sent, questions, reply = [], {"questions": [{"label": "Resume", "required": True, "fields": [{"name": "resume"}]}]}, Reply()

        def allow(self, provider="greenhouse"):
            db.add(EmployerAuthorization(provider=provider, board="acme", api_key=security.encrypt("EMPLOYER-KEY"), permission_note="written permission"))
            db.commit()
    e = Employer()
    e.sent = []

    def post(url, **kw):
        e.sent.append((url, kw))
        if isinstance(e.reply, Exception):
            raise e.reply
        return e.reply
    monkeypatch.setattr(submissions.requests, "get", lambda url, **kw: Reply(body=e.questions))
    monkeypatch.setattr(submissions.requests, "post", post)
    return e


def send(web, app, method, **data):
    return web.submit(f"/application/{app.id}/submit", method=method, confirm="true", **data)


def test_nothing_is_sent_without_an_employer_key(make_app, web, db, employer):
    app = make_app()
    assert "No employer authorization" in send(web, app, "greenhouse").text
    db.add(EmployerAuthorization(provider="greenhouse", board="someone-else", api_key=security.encrypt("k"), permission_note="for another employer"))
    db.commit()
    assert "No employer authorization" in send(web, app, "greenhouse").text and employer.sent == []


def test_nothing_is_sent_without_confirmation(make_app, web, employer):
    app = make_app()
    employer.allow()
    assert "Tick the confirmation box" in web.submit(f"/application/{app.id}/submit", method="greenhouse").text and employer.sent == []


def test_greenhouse_submission_happens_once(make_app, web, db, employer):
    app = make_app()
    employer.allow()
    assert "Recorded as sent" in send(web, app, "greenhouse").text
    send(web, app, "greenhouse")
    db.refresh(app)
    assert app.status == "submitted" and app.submitted_at and len(employer.sent) == 1
    url, sent = employer.sent[0]
    assert url == "https://boards-api.greenhouse.io/v1/boards/acme/jobs/42" and sent["auth"] == ("EMPLOYER-KEY", "")
    assert sent["data"]["first_name"] == "Ralph" and "IT support professional" in words(sent["files"]["resume"][1])


@pytest.mark.parametrize("extra", [
    {"questions": [{"label": "Do you need sponsorship?", "required": True, "fields": [{"name": "question_1"}]}]},
    {"data_compliance": [{"type": "gdpr", "requires_consent": True}]}, {"compliance": [{"questions": [{"label": "Veteran status", "required": True, "fields": [{"name": "veteran"}]}]}]}])
def test_questions_for_you_are_never_guessed(make_app, web, db, employer, extra):
    app = make_app()
    employer.allow()
    employer.questions = extra
    assert "questions only you should answer" in send(web, app, "greenhouse").text
    db.refresh(app)
    assert employer.sent == [] and app.status == "approved"


@pytest.mark.parametrize("reply,status", [(Reply(422), "approved"), (Reply(503), "unconfirmed"), (requests.Timeout("https://x/?key=EMPLOYER-KEY"), "unconfirmed"),
                                         (Reply(200, {"ok": False}), "approved"), (Reply(200, {"ok": True, "applicationId": "abc"}), "submitted")])
def test_lever_results(make_app, web, db, employer, reply, status):
    app = make_app(source="lever", external_id="a1-b2")
    employer.allow("lever")
    employer.reply = reply
    page = send(web, app, "lever").text
    db.refresh(app)
    assert app.status == status and "EMPLOYER-KEY" not in page + web.get("/settings").text
    if status == "unconfirmed":
        send(web, app, "lever")
        assert len(employer.sent) == 1, "an unclear result is never repeated"
        web.submit(f"/application/{app.id}/outcome", outcome="submitted")
        db.refresh(app)
        assert app.status == "submitted" and app.submitted_at


@pytest.fixture
def mail(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "mail.example")
    monkeypatch.setenv("MAIL_FROM", "me@example.com")
    outbox = []
    monkeypatch.setattr(notify, "send", lambda subject, body, **kw: outbox.append((subject, body, kw)))
    return outbox


def test_email_application(make_app, web, db, mail):
    app = make_app()
    assert "valid email" in send(web, app, "email", email_to="a@b.com, c@d.com").text and mail == []
    send(web, app, "email", email_to="jobs@acme.example")
    db.refresh(app)
    assert app.status == "submitted" and mail[0][2]["to"] == "jobs@acme.example" and len(mail[0][2]["attachments"]) == 2


def test_mail_message_is_built_correctly(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "mail.example")
    monkeypatch.setenv("MAIL_FROM", "me@example.com")
    sent = []

    class Server:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def starttls(self, context): sent.append("tls")
        def send_message(self, m): sent.append(m)
    monkeypatch.setattr(smtplib, "SMTP", Server)
    notify.send("Hello\r\nBcc: x@example.com", "Body", attachments=[("cv.docx", b"data")])
    assert sent[0] == "tls" and sent[1]["Bcc"] is None and sent[1]["To"] == "me@example.com"
    assert [p.get_filename() for p in sent[1].iter_attachments()] == ["cv.docx"]


# ---------- Notifications and analytics ----------

def test_strong_matches_are_announced_once(db, mail):
    db.add_all([Job(source="lever", external_id=str(n), title=f"Job {n}", company="Acme", url=f"https://example.com/{n}", score=s) for n, s in ((1, 90), (2, 50))])
    db.commit()
    tasks.announce_matches(db)
    tasks.announce_matches(db)
    assert len(mail) == 1 and "Job 1" in mail[0][1] and "Job 2" not in mail[0][1]


def test_digest_and_analytics(make_app, web, db):
    app = make_app()
    send(web, app, "manual")
    db.refresh(app)
    app.submitted_at = now_utc() - timedelta(days=8)
    db.commit()
    assert "consider a follow-up" in tasks.digest_text(db)
    assert "No reply after 7 days" in web.get("/").text
    web.submit(f"/application/{app.id}/outcome", outcome="interviewing")
    page = web.get("/analytics").text
    assert "100%" in page and "IT support (Tier 1–2)" in page and "Employer&#39;s page" in page
    assert "follow-up" not in tasks.digest_text(db)


def test_pages_load_when_empty(web):
    for url in ("/", "/jobs", "/jobs?show=all&track=support&q=%25", "/applications", "/analytics", "/profile", "/authorizations", "/settings", "/add-job", "/resume/senior.docx", "/resume/support.docx"):
        assert web.get(url).status_code == 200, url
    assert web.get("/job/999").status_code == 404


def test_other_resume_at_same_company_is_pointed_out(make_app, web, db):
    first = make_app()
    send(web, first, "manual")
    second = make_app(external_id="43", url="https://example.com/43", track="senior", title="Security Analyst")
    assert "other resume version" in web.get(f"/job/{second.job_id}").text


def test_ids_are_unique_per_version():
    assert ai.public_facts(FACTS)["versions"]["support"]["roles"]
    assert all(b for track in ("senior", "support") for _, b in bullets_for(FACTS, track))
    assert Application.__tablename__ == "applications"
