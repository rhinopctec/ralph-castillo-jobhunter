import json
import logging
import re
import smtplib
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import pyotp
import segno
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import desc, func, or_, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import ai, alerts, analytics, answers, config, notify, packages, submissions, tasks
from . import security as sec
from .db import get_db
from .facts import TRACKS, FactsError, validate_facts
from .models import Application, AuditLog, EmployerAuthorization, Job, ScanRun, Setting, User, UserSession, now_utc
from .scoring import score_job
from .sources import LABELS, SITES, SLUG, boards, search_links, site_state

log = logging.getLogger(__name__)
HERE = Path(__file__).parent
app = FastAPI(title="JobHunter", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals["source_names"] = LABELS
app.add_middleware(TrustedHostMiddleware, allowed_hosts=[config.text("SITE_HOST", "localhost"), "localhost", "127.0.0.1"])
# signed_in protects every page; form_guard also protects every change against forged requests.
page = [Depends(sec.signed_in)]
guard = [Depends(sec.form_guard)]

BOARD_LISTS = (("Greenhouse", "GREENHOUSE_BOARDS"), ("Lever", "LEVER_SITES"), ("Ashby", "ASHBY_BOARDS"))
EDITABLE = ("draft", "approved")
BACK = {"/": "/", "/jobs": "/jobs"}  # where a one-click button may return to
OUTCOMES = ("interviewing", "offer", "rejected", "withdrawn")
MESSAGES = {
    "saved": "Saved.",
    "scan": "Scan queued. New matches appear here within a few minutes.",
    "scan_failed": "The scan could not be queued. Check that Redis and the worker are running.",
    "dup": "That job is already in your pipeline.",
    "url": "Enter a full web address starting with https://.",
    "approved": "Approved. Choose how to send it below.",
    "warn": "Not approved yet: check the warnings, then tick the box to confirm each claim is true.",
    "edited": "Saved. The content changed, so it needs your approval again.",
    "ai_off": "AI tailoring is off. Add ANTHROPIC_API_KEY to .env and restart.",
    "ai_limit": "You have reached today's AI draft limit (AI_DAILY_LIMIT).",
    "locked": "This application has been sent, so its content is locked. Your notes were saved.",
    "sent": "Recorded as sent. Good luck!",
    "recorded": "Recorded.",
    "need_approval": "Approve the current version first.",
    "confirm": "Tick the confirmation box to submit.",
    "reset": "Draft reset to the standard version.",
    "mail_ok": "Test email sent. Check your inbox.",
    "mail_bad": "The test email could not be sent. Check the SMTP settings in .env.",
    "pw": "Password changed. Other devices were signed out.",
    "pw_bad": "Your current password was wrong, or the new one is too short or does not match.",
    "mfa_on": "Two-step sign-in is on.",
    "mfa_off": "Two-step sign-in is off.",
    "mfa_bad": "That code or password was not accepted. Each code works only once.",
    "auth_saved": "Employer authorization saved.",
    "auth_bad": "Fill in every field, and use the board name exactly as it appears in the job link.",
    "paste_link": "That is only the link. JobHunter does not open Indeed or other sites, so it needs the page itself: open the job, press Ctrl+A, then Ctrl+C, and paste it here.",
    "paste_short": "That is too short to be a job page. Open the job, select everything with Ctrl+A, copy it with Ctrl+C, and paste it here.",
    "sent_before": "You already applied to this job.",
    "already": "You already applied to this opening, so nothing was sent.",
    "undone": "Taken back. The application is a draft again.",
    "full_ad": "Full ad saved and scored again.",
    "box_ok": "Mailbox connected. Alerts are read at the next scan.",
    "box_off": "Mailbox turned off, and its password was deleted.",
    "facts_reset": "Fact library restored from candidate/facts.json.",
}


@app.middleware("http")
async def headers(request: Request, call_next):
    response = await call_next(request)
    script = "script-src 'self'; " if request.url.path == "/clip" else ""  # the only page with a script
    response.headers["Content-Security-Policy"] = f"default-src 'none'; {script}style-src 'self'; img-src 'self' data:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if not request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 303:
        return RedirectResponse(exc.headers["Location"], 303)
    return render(request, "error.html", status=exc.status_code, code=exc.status_code, detail=exc.detail)


@app.exception_handler(FactsError)
async def facts_error(request: Request, exc: FactsError):
    return render(request, "error.html", status=500, code="Fact library problem", detail=str(exc))


def render(request, name, status=200, **context):
    context |= {"csrf": getattr(request.state, "csrf", ""), "flash": MESSAGES.get(request.query_params.get("m", "")),
                "path": request.url.path, "app_name": config.text("APP_NAME", "Ralph Castillo JobHunter")}
    return templates.TemplateResponse(request, name, context, status_code=status)


def go(path, message=None):
    return RedirectResponse(path + (f"?m={message}" if message else ""), 303)


def find(db, model, key):
    row = db.get(model, key)
    if not row:
        raise HTTPException(404, "That item does not exist.")
    return row


# ---------- Sign-in ----------

@app.get("/healthz")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return JSONResponse({"ok": True})


@app.get("/setup")
def setup_form(request: Request, db: Session = Depends(get_db)):
    return go("/login") if db.get(User, 1) else render(request, "setup.html", min_password=sec.MIN_PASSWORD)


@app.post("/setup", dependencies=[Depends(sec.same_origin)])
def setup(request: Request, code: str = Form(""), username: str = Form(""), password: str = Form(""), again: str = Form(""),
          db: Session = Depends(get_db)):
    if db.get(User, 1):
        return go("/login")
    if sec.throttled(db, request):
        return render(request, "setup.html", 429, error="Too many attempts. Wait 15 minutes.", min_password=sec.MIN_PASSWORD)
    expected, username, error = config.text("SETUP_CODE"), username.strip()[:100], None
    if len(expected) < 8 or not sec.hmac.compare_digest(code.strip().encode(), expected.encode()):
        sec.audit(db, "setup_failed", request)
        error = "That setup code is not right. It is the SETUP_CODE line in your .env file."
    elif not username or len(password) < sec.MIN_PASSWORD or password != again:
        error = f"Choose a user name, and a password of at least {sec.MIN_PASSWORD} characters entered the same way twice."
    if error:
        return render(request, "setup.html", 400, error=error, min_password=sec.MIN_PASSWORD)
    user = User(id=1, username=username, password_hash=sec.hasher.hash(password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return go("/login")
    sec.audit(db, "account_created", request)
    response = go("/")
    sec.start_session(db, user, response)
    return response


@app.get("/login")
def login_form(request: Request, db: Session = Depends(get_db)):
    if not db.get(User, 1):
        return go("/setup")
    return go("/") if sec.find_session(request, db) else render(request, "login.html")


@app.post("/login", dependencies=[Depends(sec.same_origin)])
def login(request: Request, username: str = Form(""), password: str = Form(""), code: str = Form(""), db: Session = Depends(get_db)):
    if sec.throttled(db, request):
        return render(request, "login.html", 429, error="Too many failed attempts. Wait 15 minutes.")
    user = db.query(User).filter_by(username=username.strip()).first()
    if not sec.password_ok(user, password) or (user.totp_enabled and not sec.totp_ok(db, user, code)):
        sec.audit(db, "login_failed", request)
        return render(request, "login.html", 401, error="Sign-in failed. Check your user name, password and authenticator code.")
    sec.audit(db, "login", request)
    response = go("/")
    sec.start_session(db, user, response)
    return response


@app.post("/logout")
def logout(session: UserSession = Depends(sec.form_guard), db: Session = Depends(get_db)):
    db.delete(session)
    db.commit()
    response = go("/login")
    response.delete_cookie(sec.COOKIE, path="/", secure=True, httponly=True)
    return response


# ---------- Dashboard and jobs ----------

def with_jobs(db):
    return db.query(Application, Job).join(Job, Job.id == Application.job_id)


@app.get("/", dependencies=page)
def dashboard(request: Request, db: Session = Depends(get_db)):
    now = now_utc()

    def count(model, *where):
        return db.query(model).filter(*where).count()

    open_new = (Job.status == "new", Job.is_open)
    return render(
        request, "dashboard.html", ai_on=ai.enabled(),
        new=count(Job, *open_new), drafts=count(Application, Application.status == "draft"), ready=count(Application, Application.status == "approved"),
        sent_today=count(Application, Application.submitted_at > now - timedelta(days=1)), target=config.integer("DAILY_TARGET_APPLICATIONS", 10),
        attention=with_jobs(db).filter(Application.status.in_(("submitting", "unconfirmed"))).all(),
        follow_up=tasks.due_follow_ups(db).limit(10).all(),
        alerted=db.query(Job).filter(*open_new, Job.source.in_(alerts.SITES)).order_by(desc(Job.score), desc(Job.id)).limit(6).all(),
        written=with_jobs(db).filter(Application.status == "draft", Application.ai_status == "done").order_by(desc(Application.id)).limit(10).all(),
        top=db.query(Job).filter(*open_new, Job.source.not_in(alerts.SITES)).order_by(desc(Job.score), desc(Job.id)).limit(6).all(),
        scan=db.query(ScanRun).order_by(desc(ScanRun.id)).first(),
        sites=sum(site_state(s) == "on" for s in SITES), companies=sum(len(boards(s)) for _, s in BOARD_LISTS))


@app.post("/scan", dependencies=guard)
def run_scan():
    try:
        tasks.scan_jobs.apply_async(retry=False)
    except Exception:
        log.exception("Could not queue the scan")
        return go("/", "scan_failed")
    return go("/", "scan")


def read_state(last):
    return {"problems": last.get("problems"), "when": f"{datetime.fromisoformat(last['at']):%b %d, %H:%M}" if last else ""}


@app.get("/sources", dependencies=page)
def sources_page(request: Request, db: Session = Depends(get_db)):
    found = dict(db.query(Job.source, func.count()).filter(Job.is_open, Job.status != "dismissed").group_by(Job.source).all())
    rows = []
    for name, (label, about, url, *_) in SITES.items():
        last = tasks.last_check(db, name)
        rows.append({"label": label, "about": about, "url": url, "state": site_state(name), "open": found.get(name, 0), **read_state(last)})
    state = tasks.last_check(db, "", "mailbox_state")
    alert_rows = [{"name": name, "label": site[0], "open": found.get(name, 0), **read_state(tasks.last_check(db, name))} for name, site in alerts.SITES.items()]
    return render(request, "sources.html", mailbox=bool(db.get(Setting, "mailbox")), mailbox_problem=state.get("problem"), alert_rows=alert_rows, remote_only=tasks.remote_only(), sites=rows, boards=[(label, setting, boards(setting)) for label, setting in BOARD_LISTS], searches=search_links())


@app.get("/jobs", dependencies=page)
def jobs(request: Request, show: str = "new", track: str = "", source: str = "", q: str = "", p: int = 1, db: Session = Depends(get_db)):
    query, p, q = db.query(Job), max(1, min(p, 10000)), q.strip()
    if show in ("new", "reviewed", "applying", "dismissed"):
        query = query.filter(Job.status == show)
    if show in ("new", "reviewed"):
        query = query.filter(Job.is_open)
    if track in TRACKS:
        query = query.filter(Job.track == track)
    if source in LABELS:
        query = query.filter(Job.source == source)
    if q:
        query = query.filter(or_(Job.title.icontains(q, autoescape=True), Job.company.icontains(q, autoescape=True)))
    rows = query.order_by(desc(Job.score), desc(Job.id)).offset((p - 1) * 50).limit(51).all()
    return render(request, "jobs.html", rows=rows[:50], more=len(rows) > 50, show=show, track=track, source=source, sources=[s for s, in db.query(Job.source).distinct().order_by(Job.source)], q=q, p=p,
                  link=f"/jobs?show={quote(show)}&track={quote(track)}&source={quote(source)}&q={quote(q)}")


def clean_link(url):
    """A tidy https link, or '' if it is not usable. A job picked in an Indeed or LinkedIn list becomes a link to that job."""
    url = url.strip()
    if not url.startswith(("https://", "http://")) or len(url) > 8000:
        return ""
    for source in alerts.SITES:
        found = alerts.job_link(source, url)
        if found and found[0]:
            return found[1]
    return url if len(url) <= 2000 else re.split(r"[?#]", url)[0][:2000]


# Run by the browser on the page the owner is looking at. A plain new tab works even where a site blocks forms and requests to other sites.
BOOKMARK = """(()=>{const s=String(getSelection()).trim(),t=(s.length>300?s:document.body.innerText).slice(0,100000),u=SITE+'/clip#u='+encodeURIComponent(location.href)+'&t='+encodeURIComponent(t);if(!open(u,'_blank'))location.href=u})()"""


@app.get("/clip", dependencies=page)
def clip(request: Request):
    code = BOOKMARK.replace("SITE", json.dumps(config.text("SITE_URL").rstrip("/")))
    return render(request, "clip.html", ai_on=ai.enabled(), bookmark="javascript:" + quote(code, safe="()[]{}=>,;:.!|&?'+*/_-"))


@app.post("/paste", dependencies=guard)
def paste(request: Request, text: str = Form(""), url: str = Form(""), db: Session = Depends(get_db)):
    """A job page the owner copied from their own browser. AI reads it, then tailors the application."""
    text = re.sub(r"\n{3,}", "\n\n", text.replace("\x00", "").replace("\r\n", "\n")).strip()[:100_000]
    first, _, rest = text.partition("\n")
    if re.fullmatch(r"https?://\S+", first.strip()):  # a link on the first line is the job's link, not part of the page
        text, url = rest.strip(), url.strip() or first.strip()
        if not text:
            return go("/", "paste_link")
    if len(text) < 300:
        return go("/", "paste_short")
    if url.strip() and not clean_link(url):
        return go("/", "url")
    link = clean_link(url) or f"pasted:{sec._sha(text)}"
    job = db.query(Job).filter_by(url=link).first()
    record = db.query(Application).filter_by(job_id=job.id).first() if job else None
    if record and record.status not in EDITABLE:
        return go(f"/job/{job.id}", "sent_before")
    if record and record.ai_status == "queued":
        return go(f"/job/{job.id}")
    if not job:
        job = Job(source="manual", external_id=sec._sha(link), title="Pasted job page", company="Not read yet", url=link)
        db.add(job)
    job.description, job.pasted, job.status = text, True, "reviewed" if not record else "applying"
    db.commit()
    record = record or packages.create_draft(db, job, packages.get_facts(db))
    return tailor_app(request, record.id, db)


@app.get("/add-job", dependencies=page)
def add_job_form(request: Request):
    return render(request, "add_job.html")


@app.post("/add-job", dependencies=guard)
def add_job(title: str = Form(...), company: str = Form(...), url: str = Form(...), location: str = Form(""), salary: str = Form(""),
            description: str = Form(""), db: Session = Depends(get_db)):
    url = url.strip()
    if not url.startswith(("https://", "http://")) or len(url) > 2000:
        return go("/add-job", "url")
    if db.query(Job).filter_by(url=url).first():
        return go("/jobs", "dup")
    score, remote, track = score_job(title, description, location, pay=salary)
    job = Job(source="manual", external_id=sec._sha(url), title=title.strip()[:300], company=company.strip()[:300], url=url,
              location=location.strip()[:300], salary=salary.strip()[:200] or "Not listed", description=description.replace("\x00", ""),
              score=score, remote=remote, track=track, status="reviewed")
    db.add(job)
    db.commit()
    return go(f"/job/{job.id}")


@app.get("/job/{job_id}", dependencies=page)
def job_detail(request: Request, job_id: int, db: Session = Depends(get_db)):
    job = find(db, Job, job_id)
    if job.status == "new":
        job.status = "reviewed"
        db.commit()
    record, context = db.query(Application).filter_by(job_id=job_id).first(), {}
    if record:
        facts = packages.get_facts(db)
        context = {
            "facts": facts, "roles": packages.arranged(record, facts), "rewrites": packages.rewrites_of(record, facts), "chosen": packages.ids_of(record),
            "warnings": packages.warnings_of(record, job, facts), "approved": packages.is_approved(record, facts),
            "editable": record.status in EDITABLE, "authorization": submissions.authorization_for(db, job), "mail_on": notify.enabled(),
            "other": with_jobs(db).filter(Job.company == job.company, Job.id != job.id, Application.track != record.track,
                                          Application.submitted_at.is_not(None)).first(),
        }
    context.setdefault("editable", False)
    sent = bool(record and record.submitted_at)
    return render(request, "job.html", from_alert=job.source in alerts.SITES, applied_before=None if sent else packages.applied_elsewhere(db, job), job=job, app=record, ai_on=ai.enabled(), waiting=bool(record and record.ai_status == "queued"),
                  outcomes=OUTCOMES, **context)


@app.post("/job/{job_id}/status", dependencies=guard)
def job_status(job_id: int, status: str = Form(...), db: Session = Depends(get_db)):
    job = find(db, Job, job_id)
    if status in ("dismissed", "reviewed") and job.status != "applying":
        job.status = status
        db.commit()
    return go("/jobs", "saved")


@app.post("/job/{job_id}/applied", dependencies=guard)
def mark_applied(request: Request, job_id: int, back: str = Form(""), db: Session = Depends(get_db)):
    """One click for an application the owner sent themselves."""
    job = find(db, Job, job_id)
    back = BACK.get(back, f"/job/{job_id}")
    if not db.query(Application).filter_by(job_id=job_id).first():
        try:
            packages.create_draft(db, job, packages.get_facts(db))
        except IntegrityError:
            db.rollback()
    record = db.query(Application).filter_by(job_id=job_id).one()
    done = db.execute(update(Application).where(Application.id == record.id, Application.status.in_(EDITABLE), Application.ai_status != "queued").values(
        status="submitted", submission_method="manual", submission_ref="You marked it as sent", submitted_at=now_utc(), followed_up_at=None))
    db.commit()
    if done.rowcount != 1:
        return go(back)
    packages.dismiss_twins(db, job)
    db.commit()
    sec.audit(db, "submitted", request, f"application {record.id} marked as sent by hand")
    return go(back, "sent")


@app.post("/job/{job_id}/description", dependencies=guard)
def full_ad(job_id: int, description: str = Form(...), db: Session = Depends(get_db)):
    """Alert emails show part of an ad. This adds the rest."""
    job = find(db, Job, job_id)
    record = db.query(Application).filter_by(job_id=job_id).first()
    if job.source not in alerts.SITES or not description.strip() or (record and record.status not in EDITABLE):
        return go(f"/job/{job_id}")
    job.description = description.replace("\x00", "").replace("\r\n", "\n").strip()[:60_000]
    job.score, job.remote, job.track = score_job(job.title, job.description, job.location, pay=job.salary, kind=job.employment_type)
    db.commit()
    return go(f"/job/{job_id}", "full_ad")


@app.post("/job/{job_id}/prepare", dependencies=guard)
def prepare(request: Request, job_id: int, use_ai: bool = Form(False), db: Session = Depends(get_db)):
    job = find(db, Job, job_id)
    if not db.query(Application).filter_by(job_id=job_id).first():
        try:
            packages.create_draft(db, job, packages.get_facts(db))
        except IntegrityError:
            db.rollback()
    if use_ai:
        return tailor_app(request, db.query(Application).filter_by(job_id=job_id).one().id, db)
    return go(f"/job/{job_id}")


# ---------- Applications ----------

@app.post("/application/{app_id}/save", dependencies=guard)
def save_app(request: Request, app_id: int, action: str = Form("save"), summary: str = Form(""), bullets: list[str] = Form([]), reworded: list[str] = Form([]),
             cover: str = Form(""), answers: str = Form(""), claims_ok: bool = Form(False), db: Session = Depends(get_db)):
    """Save and Approve share one form, so approving always covers exactly what is on the screen."""
    record = find(db, Application, app_id)
    back = f"/job/{record.job_id}"
    record.answers = answers
    if record.status not in EDITABLE or record.ai_status == "queued":
        db.commit()
        return go(back, "locked" if record.submitted_at else "saved")
    facts = packages.get_facts(db)
    was_approved = packages.is_approved(record, facts)
    record.tailored_resume, record.cover_letter = summary.strip(), cover.replace("\r\n", "\n").strip()
    record.bullet_ids = ",".join(packages.valid_bullets(facts, record.track, bullets))
    record.rewrites = json.dumps({i: {**r, "use": i in reworded} for i, r in packages.rewrites_of(record, facts).items()}, ensure_ascii=False)
    if action == "approve":
        if packages.warnings_of(record, find(db, Job, record.job_id), facts) and not claims_ok:
            record.user_approved, record.status = False, "draft"
            db.commit()
            return go(back, "warn")
        record.user_approved, record.status, record.approved_hash = True, "approved", packages.package_hash(record, facts)
        db.commit()
        sec.audit(db, "application_approved", request, f"application {record.id}")
        return go(back, "approved")
    if was_approved and packages.is_approved(record, facts):
        db.commit()
        return go(back, "saved")
    record.user_approved, record.status = False, "draft"
    db.commit()
    return go(back, "edited" if was_approved else "saved")


@app.post("/application/{app_id}/reset", dependencies=guard)
def reset_app(app_id: int, track: str = Form(...), db: Session = Depends(get_db)):
    record = find(db, Application, app_id)
    if record.status not in EDITABLE or track not in TRACKS:
        return go(f"/job/{record.job_id}", "locked")
    packages.reset_to_base(record, find(db, Job, record.job_id), packages.get_facts(db), track)
    record.user_approved, record.status = False, "draft"
    db.commit()
    return go(f"/job/{record.job_id}", "reset")


@app.post("/application/{app_id}/tailor", dependencies=guard)
def tailor_app(request: Request, app_id: int, db: Session = Depends(get_db)):
    record = find(db, Application, app_id)
    back = f"/job/{record.job_id}"
    if record.status not in EDITABLE:
        return go(back, "locked")
    if not ai.enabled():
        return go(back, "ai_off")
    if record.ai_status == "queued":
        return go(back)
    used = db.query(AuditLog).filter(AuditLog.action == "ai_draft", AuditLog.at > now_utc() - timedelta(days=1)).count()
    if used >= config.integer("AI_DAILY_LIMIT", 30):
        return go(back, "ai_limit")
    record.user_approved, record.status, record.ai_status, record.ai_notes = False, "draft", "queued", ""
    db.commit()
    sec.audit(db, "ai_draft", request, f"application {record.id}")
    try:
        tasks.tailor_application.apply_async((record.id,), retry=False)
    except Exception:
        log.exception("Could not queue tailoring")
        record.ai_status, record.ai_notes = "error", "The request could not be queued. Check that Redis and the worker are running."
        db.commit()
    return go(back)


@app.post("/application/{app_id}/cancel-ai", dependencies=guard)
def cancel_ai(app_id: int, db: Session = Depends(get_db)):
    record = find(db, Application, app_id)
    if record.ai_status == "queued":
        record.ai_status = ""
        db.commit()
    return go(f"/job/{record.job_id}")


@app.get("/application/{app_id}/{which}.docx", dependencies=page)
def download(app_id: int, which: str, db: Session = Depends(get_db)):
    record = find(db, Application, app_id)
    if which not in ("resume", "cover"):
        raise HTTPException(404, "That file does not exist.")
    return docx(*packages.files_of(record, packages.get_facts(db))[which == "cover"])


def docx(name, data):
    return Response(data, media_type=submissions.DOCX_TYPE, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@app.post("/application/{app_id}/submit", dependencies=guard)
def submit_app(request: Request, app_id: int, method: str = Form(...), email_to: str = Form(""), confirm: bool = Form(False),
               db: Session = Depends(get_db)):
    record = find(db, Application, app_id)
    job, facts, back = find(db, Job, record.job_id), packages.get_facts(db), f"/job/{record.job_id}"
    if method not in ("manual", "email", "greenhouse", "lever"):
        raise HTTPException(400, "Unknown submission method.")
    if record.status != "approved" or not packages.is_approved(record, facts):
        return go(back, "need_approval")
    if not confirm:
        return go(back, "confirm")
    if method != "manual" and packages.applied_elsewhere(db, job):
        return go(back, "already")
    files = packages.files_of(record, facts)
    # Claim the application first, so that a double click can never send it twice.
    claimed = db.execute(update(Application).where(Application.id == app_id, Application.status == "approved")
                         .values(status="submitting", submission_method=method))
    db.commit()
    if claimed.rowcount != 1:
        return go(back, "need_approval")
    db.refresh(record)
    try:
        if method == "manual":
            reference = "Sent on the employer's page"
        else:
            reference = submissions.submit(db, method, job, record, facts, files, email_to.strip())
    except submissions.Rejected as exc:
        record.status, record.submission_ref, outcome = "approved", str(exc)[:300], "submission_rejected"
    except submissions.Unconfirmed as exc:
        record.status, record.submission_ref, outcome = "unconfirmed", str(exc)[:300], "submission_unconfirmed"
    except Exception as exc:
        log.error("Submission failed: %s", type(exc).__name__)  # the message itself could contain an employer key
        record.status, outcome = "unconfirmed", "submission_unconfirmed"
        record.submission_ref = f"Unexpected problem ({type(exc).__name__}). Check with the employer before trying again."
    else:
        record.status, record.submission_ref, record.submitted_at, outcome = "submitted", reference[:300], now_utc(), "submitted"
        packages.dismiss_twins(db, job)
    db.commit()
    sec.audit(db, outcome, request, f"application {record.id} via {method}: {record.submission_ref}")
    return go(back, "sent" if outcome == "submitted" else None)


@app.post("/application/{app_id}/outcome", dependencies=guard)
def set_outcome(request: Request, app_id: int, outcome: str = Form(...), db: Session = Depends(get_db)):
    record = find(db, Application, app_id)
    if outcome in ("submitted", "approved") and record.status in ("unconfirmed", "submitting"):
        record.status = outcome
        if outcome == "submitted":
            record.submitted_at = record.submitted_at or now_utc()
    elif outcome == "followed_up" and record.status == "submitted":
        record.followed_up_at = now_utc()
    elif outcome == "undo" and record.status == "submitted" and record.submission_method == "manual":
        record.status, record.submitted_at, record.followed_up_at = "draft", None, None
        record.user_approved, record.submission_method, record.submission_ref = False, "", ""
    elif outcome in OUTCOMES and record.submitted_at:
        record.status = outcome
        if outcome != "withdrawn":
            record.responded_at = record.responded_at or now_utc()
        if outcome in ("interviewing", "offer"):
            record.interviewed_at = record.interviewed_at or now_utc()
    else:
        raise HTTPException(400, "That change is not possible from the current status.")
    db.commit()
    sec.audit(db, "outcome", request, f"application {record.id}: {outcome}")
    return go(f"/job/{record.job_id}", "undone" if outcome == "undo" else "recorded")


@app.get("/applications", dependencies=page)
def applications(request: Request, db: Session = Depends(get_db)):
    return render(request, "applications.html", rows=with_jobs(db).order_by(desc(Application.created_at)).limit(500).all())


@app.get("/analytics", dependencies=page)
def analytics_page(request: Request, db: Session = Depends(get_db)):
    return render(request, "analytics.html", **analytics.report(db))


# ---------- Resumes, employer keys and settings ----------

@app.get("/profile", dependencies=page)
def profile(request: Request, db: Session = Depends(get_db)):
    saved, facts, problem = db.get(Setting, "facts"), None, None
    try:
        facts = packages.get_facts(db)
    except ValueError as exc:
        problem = str(exc)
    raw = saved.value if saved else json.dumps(facts, indent=2, ensure_ascii=False)
    return render(request, "profile.html", facts=facts, error=problem, raw=raw, custom=bool(saved))


@app.post("/profile", dependencies=guard)
def save_profile(request: Request, facts: str = Form(...), db: Session = Depends(get_db)):
    try:
        parsed = validate_facts(json.loads(facts))
    except json.JSONDecodeError as exc:
        error = f"Line {exc.lineno}: {exc.msg}"
    except FactsError as exc:
        error = str(exc)
    else:
        db.merge(Setting(key="facts", value=json.dumps(parsed, indent=2, ensure_ascii=False)))
        db.commit()
        sec.audit(db, "facts_changed", request)
        return go("/profile", "saved")
    return render(request, "profile.html", 400, facts=None, error=f"Not saved. {error}", raw=facts, custom=True)


@app.post("/profile/reset", dependencies=guard)
def reset_profile(request: Request, db: Session = Depends(get_db)):
    saved = db.get(Setting, "facts")
    if saved:
        db.delete(saved)
        db.commit()
        sec.audit(db, "facts_reset", request)
    return go("/profile", "facts_reset")


@app.get("/resume/{track}.docx", dependencies=page)
def base_resume(track: str, db: Session = Depends(get_db)):
    if track not in TRACKS:
        raise HTTPException(404, "That file does not exist.")
    facts = packages.get_facts(db)
    return docx(f"{facts['tracks'][track]['file_name']}.docx", packages.resume_docx(packages.build_resume(facts, track)))


@app.get("/answers", dependencies=page)
def answers_page(request: Request, db: Session = Depends(get_db)):
    raw = answers.load(db)
    rows = answers.parse(raw)
    return render(request, "answers.html", raw=raw, answers=rows, missing=sum(not a for _, a in rows), limit=answers.MAX_LENGTH, resume=answers.from_resume(packages.get_facts(db)))


@app.post("/answers", dependencies=guard)
def save_answers(sheet: str = Form(""), db: Session = Depends(get_db)):
    db.merge(Setting(key="answers", value=sheet.replace("\x00", "").replace("\r\n", "\n").strip()[:answers.MAX_LENGTH]))
    db.commit()
    return go("/answers", "saved")


@app.get("/authorizations", dependencies=page)
def authorizations(request: Request, db: Session = Depends(get_db)):
    return render(request, "authorizations.html", rows=db.query(EmployerAuthorization).order_by(EmployerAuthorization.board).all())


@app.post("/authorizations", dependencies=guard)
def add_authorization(request: Request, provider: str = Form(""), board: str = Form(""), api_key: str = Form(""), permission_note: str = Form(""),
                      confirm: bool = Form(False), db: Session = Depends(get_db)):
    board, api_key, permission_note = board.strip(), api_key.strip(), permission_note.strip()
    if provider not in ("greenhouse", "lever") or not SLUG.match(board) or not api_key or len(permission_note) < 10 or not confirm:
        return go("/authorizations", "auth_bad")
    row = db.query(EmployerAuthorization).filter_by(provider=provider, board=board).first() or EmployerAuthorization(provider=provider, board=board)
    row.api_key, row.permission_note = sec.encrypt(api_key), permission_note[:2000]
    db.add(row)
    db.commit()
    sec.audit(db, "authorization_saved", request, f"{provider} {board}")
    return go("/authorizations", "auth_saved")


@app.post("/authorizations/{auth_id}/delete", dependencies=guard)
def delete_authorization(request: Request, auth_id: int, db: Session = Depends(get_db)):
    row = find(db, EmployerAuthorization, auth_id)
    detail = f"{row.provider} {row.board}"
    db.delete(row)
    db.commit()
    sec.audit(db, "authorization_deleted", request, detail)
    return go("/authorizations", "recorded")


def settings_page(request, db, status=200, error=None):
    user, qr, secret = db.get(User, 1), None, None
    if not user.totp_enabled:
        if not user.totp_secret:
            user.totp_secret = sec.encrypt(pyotp.random_base32())
            db.commit()
        secret = sec.decrypt(user.totp_secret)
        qr = segno.make(pyotp.TOTP(secret).provisioning_uri(name=user.username, issuer_name="JobHunter")).svg_data_uri(scale=5, border=3, dark="#000", light="#fff")
    saved, state = db.get(Setting, "mailbox"), tasks.last_check(db, "", "mailbox_state")
    box = {k: v for k, v in json.loads(saved.value).items() if k != "password"} if saved else None
    return render(request, "settings.html", status, error=error, box=box, box_state={**state, **read_state(state)}, digest_hour=config.integer("DIGEST_HOUR", 8, 0, 23), instant=config.flag("INSTANT_ALERTS"), auto=tasks.auto_draft_limit(), auto_score=tasks.auto_draft_score(), user=user, qr=qr, secret=secret, mail_on=notify.enabled(), ai_on=ai.enabled(),
                  model=config.text("AI_MODEL", "claude-opus-5-5"), min_password=sec.MIN_PASSWORD,
                  log=db.query(AuditLog).order_by(desc(AuditLog.id)).limit(30).all())


@app.get("/settings", dependencies=page)
def settings(request: Request, db: Session = Depends(get_db)):
    return settings_page(request, db)


def recheck(db, request, password):
    """Ask for the password again before a sensitive change, with the same throttle as sign-in."""
    if sec.throttled(db, request):
        return False
    if sec.password_ok(db.get(User, 1), password):
        return True
    sec.audit(db, "password_check_failed", request)
    return False


@app.post("/settings/password")
def change_password(request: Request, current: str = Form(""), new: str = Form(""), again: str = Form(""),
                    session: UserSession = Depends(sec.form_guard), db: Session = Depends(get_db)):
    if len(new) < sec.MIN_PASSWORD or new != again or not recheck(db, request, current):
        return go("/settings", "pw_bad")
    db.get(User, 1).password_hash = sec.hasher.hash(new)
    db.commit()
    sec.end_sessions(db, 1, keep=session.token_hash)
    sec.audit(db, "password_changed", request)
    return go("/settings", "pw")


@app.post("/settings/mfa")
def change_mfa(request: Request, action: str = Form(...), code: str = Form(""), password: str = Form(""),
               session: UserSession = Depends(sec.form_guard), db: Session = Depends(get_db)):
    user, turning_on = db.get(User, 1), action == "enable"
    if turning_on == user.totp_enabled or not user.totp_secret or not recheck(db, request, password):
        return go("/settings", "mfa_bad")
    if not sec.totp_ok(db, user, code):
        sec.audit(db, "password_check_failed", request, "authenticator code")
        return go("/settings", "mfa_bad")
    user.totp_enabled = turning_on
    if not turning_on:
        user.totp_secret = ""
    db.commit()
    sec.end_sessions(db, 1, keep=session.token_hash)
    sec.audit(db, "mfa_on" if turning_on else "mfa_off", request)
    return go("/settings", "mfa_on" if turning_on else "mfa_off")


@app.post("/settings/mailbox", dependencies=guard)
def save_mailbox(request: Request, host: str = Form(""), user: str = Form(""), secret: str = Form(""), password: str = Form(""), db: Session = Depends(get_db)):
    """Saved only once the mail server has accepted it."""
    host, user, secret = host.strip().lower(), user.strip(), secret.strip()
    if re.fullmatch(r"(?:[a-z]{4}\s){3}[a-z]{4}", secret):  # Google shows its app passwords in groups of four
        secret = re.sub(r"\s", "", secret)
    if not recheck(db, request, password):
        return settings_page(request, db, 400, "Your JobHunter password was not accepted, so the mailbox was not saved.")
    try:
        with alerts.Mailbox(host, user, secret):
            pass
    except alerts.MailboxError as exc:
        return settings_page(request, db, 400, f"Mailbox not saved. {exc}")
    old = db.get(Setting, "mailbox")
    if old and {k: json.loads(old.value)[k] for k in ("host", "user")} != {"host": host, "user": user}:
        db.query(Setting).filter(Setting.key == "mailbox_seen").delete()
    db.query(Setting).filter(Setting.key == "mailbox_state").delete()
    db.merge(Setting(key="mailbox", value=json.dumps({"host": host, "user": user, "password": sec.encrypt(secret)})))
    db.commit()
    sec.audit(db, "mailbox_connected", request, user)
    return go("/settings", "box_ok")


@app.post("/settings/mailbox/remove", dependencies=guard)
def remove_mailbox(request: Request, db: Session = Depends(get_db)):
    db.query(Setting).filter(Setting.key.in_(("mailbox", "mailbox_seen", "mailbox_state"))).delete()
    db.commit()
    sec.audit(db, "mailbox_removed", request)
    return go("/settings", "box_off")


@app.post("/settings/test-email", dependencies=guard)
def test_email():
    if not notify.enabled():
        return go("/settings", "mail_bad")
    try:
        notify.send("JobHunter: test email", "Email notifications are working.")
    except (smtplib.SMTPException, OSError) as exc:
        log.error("Test email failed: %s", type(exc).__name__)
        return go("/settings", "mail_bad")
    return go("/settings", "mail_ok")
