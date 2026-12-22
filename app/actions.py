"""What the web pages and the browser extension both do. Each function returns a message key when something needs explaining."""
import logging
import re
from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from . import ai, alerts, config, packages, tasks
from . import security as sec
from .models import Application, AuditLog, Job, now_utc

log = logging.getLogger(__name__)
EDITABLE = ("draft", "approved")


def application_of(db, job):
    return db.query(Application).filter_by(job_id=job.id).first()


def ensure_draft(db, job):
    if not application_of(db, job):
        try:
            packages.create_draft(db, job, packages.get_facts(db))
        except IntegrityError:
            db.rollback()
    return db.query(Application).filter_by(job_id=job.id).one()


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


def take_page(request, db, text, url):
    """(application, message) for a job page the owner copied or sent from their own browser. AI reads it, then tailors the application."""
    text = re.sub(r"\n{3,}", "\n\n", text.replace("\x00", "").replace("\r\n", "\n")).strip()[:100_000]
    first, _, rest = text.partition("\n")
    if re.fullmatch(r"https?://\S+", first.strip()):  # a link on the first line is the job's link, not part of the page
        text, url = rest.strip(), url.strip() or first.strip()
        if not text:
            return None, "paste_link"
    if len(text) < 300:
        return None, "paste_short"
    if url.strip() and not clean_link(url):
        return None, "url"
    link = clean_link(url) or f"pasted:{sec._sha(text)}"
    job = db.query(Job).filter_by(url=link).first()
    record = application_of(db, job) if job else None
    if record and record.status not in EDITABLE:
        return record, "sent_before"
    if record and record.ai_status == "queued":
        return record, None
    if not job:
        job = Job(source="manual", external_id=sec._sha(link), title="Pasted job page", company="Not read yet", url=link)
        db.add(job)
    job.description, job.pasted, job.status = text, True, "reviewed" if not record else "applying"
    db.commit()
    record = record or ensure_draft(db, job)
    return record, start_ai(request, db, record)


def start_ai(request, db, record):
    if record.status not in EDITABLE:
        return "locked"
    if not ai.enabled():
        return "ai_off"
    if record.ai_status == "queued":
        return None
    used = db.query(AuditLog).filter(AuditLog.action == "ai_draft", AuditLog.at > now_utc() - timedelta(days=1)).count()
    if used >= config.integer("AI_DAILY_LIMIT", 30):
        return "ai_limit"
    record.user_approved, record.status, record.ai_status, record.ai_notes = False, "draft", "queued", ""
    db.commit()
    sec.audit(db, "ai_draft", request, f"application {record.id}")
    try:
        tasks.tailor_application.apply_async((record.id,), retry=False)
    except Exception:
        log.exception("Could not queue tailoring")
        record.ai_status, record.ai_notes = "error", "The request could not be queued. Check that Redis and the worker are running."
        db.commit()
    return None


def record_sent(request, db, job):
    """The owner sent this application themselves. True if it was recorded."""
    record = ensure_draft(db, job)
    done = db.execute(update(Application).where(Application.id == record.id, Application.status.in_(EDITABLE), Application.ai_status != "queued").values(
        status="submitted", submission_method="manual", submission_ref="You marked it as sent", submitted_at=now_utc(), followed_up_at=None))
    db.commit()
    if done.rowcount != 1:
        return False
    packages.dismiss_twins(db, job)
    db.commit()
    sec.audit(db, "submitted", request, f"application {record.id} marked as sent by hand")
    return True


def skip(db, job):
    """Not wanted after all: drop the unsent draft and take the job off the lists."""
    record = application_of(db, job)
    if record and (record.status not in EDITABLE or record.ai_status == "queued"):
        return False
    if record:
        db.delete(record)
    job.status = "dismissed"
    db.commit()
    return True
