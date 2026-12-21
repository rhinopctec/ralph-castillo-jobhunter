import logging
import re
import smtplib
from datetime import timedelta

from celery import Celery
from celery.schedules import crontab
from sqlalchemy.exc import SQLAlchemyError

from . import ai, config, notify
from .db import SessionLocal
from .models import Application, AuditLog, Job, ScanRun, now_utc
from .packages import get_facts, package_hash, valid_bullets
from .scoring import score_job
from .sources import configured_feeds

log = logging.getLogger(__name__)
redis_url = config.text("REDIS_URL", "redis://localhost:6379/0")
celery_app = Celery("jobhunter", broker=redis_url)
celery_app.conf.update(
    timezone=config.text("TIMEZONE", "America/Chicago"), task_ignore_result=True, task_time_limit=900, broker_connection_retry_on_startup=True,
    beat_schedule={
        "scan": {"task": "app.tasks.scan_jobs", "schedule": config.integer("SCAN_INTERVAL_MINUTES", 30, low=5) * 60},
        "digest": {"task": "app.tasks.daily_digest", "schedule": crontab(hour=config.integer("DIGEST_HOUR", 8, 0, 23), minute=0)},
    },
)
FOLLOW_UP = timedelta(days=7)
ABROAD = re.compile(r"^(?!.*(?:\bUSA?\b|U\.S\.|United States|North America|Americas)).*\b(?:EMEA|APAC|LATAM|Europe|UK|United Kingdom|England|Ireland|Germany|France|Spain|Portugal|Poland|Romania|Netherlands|Israel|India|Singapore|Japan|Australia|Philippines|Canada|Mexico|Brazil|Argentina|Colombia)\b", re.I)


def in_reach(location, remote, track):
    """Remote jobs open to people in the U.S., plus support jobs near home, which can be on site."""
    if remote and not ABROAD.search(location):
        return True
    near = any(area.lower() in location.lower() for area in config.names("LOCAL_AREAS"))
    return (near and track == "support") or not config.flag("PROFILE_REMOTE_ONLY", True)


def save_job(db, item):
    """Store one posting. Returns 'added', 'known' or 'filtered'."""
    title, url = " ".join(item["title"].split()), item["url"]
    if not title or not url.startswith(("https://", "http://")):
        return "filtered"
    known = db.query(Job).filter((Job.url == url) | ((Job.source == item["source"]) & (Job.external_id == item["external_id"]))).first()
    if known:
        known.is_open = True
        db.commit()
        return "known"
    score, remote, track = score_job(title, item["description"], item["location"], item.get("workplace", ""), item.get("salary", ""), item.get("employment_type", ""))
    if score < config.integer("MIN_MATCH_SCORE", 40, 0, 100) or not in_reach(item["location"], remote, track):
        return "filtered"
    db.add(Job(source=item["source"], board=item["board"], external_id=item["external_id"][:300], title=title[:300], company=item["company"][:300],
               location=item["location"][:300], description=item["description"], url=url, salary=item.get("salary", "Not listed")[:200],
               employment_type=item.get("employment_type", "Unspecified")[:100], score=score, remote=remote, track=track))
    db.commit()
    return "added"


@celery_app.task(name="app.tasks.scan_jobs")
def scan_jobs():
    with SessionLocal() as db:
        run = ScanRun()
        db.add(run)
        db.commit()
        counts, errors = {"added": 0, "known": 0, "filtered": 0}, []
        for source, board, jobs, error in configured_feeds():
            if error:
                errors.append(f"{source} {board}: {error}")
                continue
            for item in jobs:
                try:
                    counts[save_job(db, item)] += 1
                except SQLAlchemyError as exc:
                    db.rollback()
                    log.exception("Could not save a posting")
                    errors.append(f"{source} {board}: could not save “{item['title'][:60]}” ({type(exc).__name__})")
            listed = {i["external_id"] for i in jobs}
            for job in db.query(Job).filter_by(source=source, board=board, is_open=True):
                if job.external_id not in listed:
                    job.is_open = False
            db.commit()
        run.added, run.known, run.filtered = counts["added"], counts["known"], counts["filtered"]
        run.found, run.errors, run.finished_at = sum(counts.values()), "\n".join(errors[:30]), now_utc()
        db.commit()
        announce_matches(db)
        return counts


def announce_matches(db):
    if not notify.enabled():
        return
    jobs = db.query(Job).filter(Job.notified.is_(False), Job.status == "new", Job.is_open, Job.source != "manual", Job.score >= config.integer("NOTIFY_MIN_SCORE", 65, 0, 100)).order_by(Job.score.desc()).all()
    if not jobs:
        return
    lines = [f"{j.score}  {j.title}, {j.company}\n    {config.text('SITE_URL')}/job/{j.id}" for j in jobs[:15]]
    if len(jobs) > 15:
        lines.append(f"...and {len(jobs) - 15} more in the app.")
    if deliver(f"{len(jobs)} new job match{'es' if len(jobs) != 1 else ''}", "Strong matches from the latest scan:\n\n" + "\n\n".join(lines)):
        for j in jobs:
            j.notified = True
        db.commit()


def deliver(subject, body):
    try:
        notify.send(f"JobHunter: {subject}", body)
        return True
    except (smtplib.SMTPException, OSError) as exc:
        log.error("Email not sent: %s", type(exc).__name__)
        return False


def digest_text(db):
    now = now_utc()
    sent = db.query(Application).filter(Application.submitted_at > now - timedelta(days=1)).count()
    due = db.query(Application, Job).join(Job, Job.id == Application.job_id).filter(Application.status == "submitted", Application.submitted_at < now - FOLLOW_UP).order_by(Application.submitted_at).all()
    ready = db.query(Application).filter_by(status="approved").count()
    unconfirmed = db.query(Application).filter(Application.status.in_(("submitting", "unconfirmed"))).count()
    new = db.query(Job).filter_by(status="new", is_open=True).count()
    last = db.query(ScanRun).order_by(ScanRun.id.desc()).first()
    lines = [f"Sent in the last 24 hours: {sent} (goal {config.integer('DAILY_TARGET_APPLICATIONS', 10)})", f"Approved and waiting to be sent: {ready}", f"New jobs to review: {new}"]
    if unconfirmed:
        lines.append(f"Submissions to confirm by hand: {unconfirmed}")
    if due:
        lines += ["", "No reply after 7 days, consider a follow-up:"] + [f"- {j.title}, {j.company} (sent {a.submitted_at:%b %d})" for a, j in due[:15]]
    if last and last.errors:
        lines += ["", "Problems in the last scan:", last.errors]
    return "\n".join(lines + ["", config.text("SITE_URL")])


@celery_app.task(name="app.tasks.daily_digest")
def daily_digest():
    if notify.enabled():
        with SessionLocal() as db:
            deliver("daily summary", digest_text(db))


@celery_app.task(name="app.tasks.tailor_application")
def tailor_application(app_id, client=None):
    with SessionLocal() as db:
        app = db.get(Application, app_id)
        job = db.get(Job, app.job_id) if app else None
        if not job or app.ai_status != "queued" or app.status != "draft":
            return
        facts = get_facts(db)
        before = package_hash(app, facts)
        try:
            draft = ai.tailor(job, facts, client)
        except ai.AIError as exc:
            app.ai_status, app.ai_notes = "error", str(exc)
            db.commit()
            return
        except Exception as exc:
            log.exception("Tailoring failed")
            app.ai_status, app.ai_notes = "error", f"Unexpected problem ({type(exc).__name__}). See the worker log."
            db.commit()
            return
        db.refresh(app)
        if app.ai_status != "queued":
            return  # cancelled while the AI was working
        if app.status != "draft" or package_hash(app, facts) != before:
            app.ai_status, app.ai_notes = "error", "You edited this draft while the AI was working, so your version was kept."
            db.commit()
            return
        app.track, app.tailored_resume, app.cover_letter = draft.track, draft.summary.strip(), draft.cover_letter.strip()
        app.bullet_ids = ",".join(valid_bullets(facts, draft.track, draft.bullet_ids))
        app.ai_status = "done"
        app.ai_notes = "\n".join([f"+ {m}" for m in draft.matches[:6]] + [f"- {g}" for g in draft.gaps[:6]])
        db.add(AuditLog(action="ai_draft_done", detail=f"application {app.id}"))
        db.commit()
