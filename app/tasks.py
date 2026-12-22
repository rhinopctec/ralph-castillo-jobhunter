import json
import logging
import re
import smtplib
from datetime import datetime, timedelta

from celery import Celery
from celery.schedules import crontab
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

from . import ai, alerts, config, notify
from . import security as sec
from .db import SessionLocal
from .facts import TRACKS, build_resume, bullets_for
from .models import Application, AuditLog, Job, ScanRun, Setting, now_utc
from .docx_export import resume_docx
from .packages import applied_openings, apply_wording, create_draft, fit_of, get_facts, opening_key, package_hash, reset_to_base, standard_letter
from .scoring import score_job
from .sources import LABELS, SITES, configured_feeds, site_state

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
STALE = timedelta(days=30)
ABROAD = re.compile(r"^(?!.*(?:\bUSA?\b|U\.S\.|United States|North America|Americas)).*\b(?:EMEA|APAC|LATAM|Latin America|South America|Asia|Africa|Middle East|Europe|UK|United Kingdom|England|Ireland|Germany|France|Spain|Portugal|Poland|Romania|Netherlands|Israel|India|Singapore|Japan|Australia|Philippines|Canada|(?<!New )Mexico|Brazil|Argentina|Colombia)\b", re.I)


def remote_only():
    return config.flag("PROFILE_REMOTE_ONLY", True)


def in_reach(location, remote, near=False):
    """Remote jobs open to people in the U.S. With PROFILE_REMOTE_ONLY off, also jobs near home."""
    if remote:
        return not ABROAD.search(location)
    areas = config.names("LOCAL_AREAS")
    return not remote_only() and (near or not areas or any(area.lower() in location.lower() for area in areas))


def same_job(db, item, title):
    """The same opening, already found on another site."""
    rows = db.query(Job).filter(func.lower(Job.title) == title.lower()[:300], func.lower(Job.company) == item["company"].lower()[:300],
                                Job.source != item["source"], Job.discovered_at > now_utc() - STALE)
    place = item["location"].split(",")[0].strip().lower()
    return any(j.location.split(",")[0].strip().lower() == place or (j.remote and item.get("workplace") == "remote") for j in rows)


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
    if same_job(db, item, title):
        return "known"
    score, remote, track = score_job(title, item["description"], item["location"], item.get("workplace", ""), item.get("salary", ""), item.get("employment_type", ""))
    if score < config.integer("MIN_MATCH_SCORE", 40, 0, 100) or not in_reach(item["location"], remote, item.get("near", False)):
        return "filtered"
    if item.get("more"):  # the search gave only a summary, so fetch the full ad for jobs worth keeping
        try:
            item["description"] = item["more"]() or item["description"]
        except Exception as exc:
            log.warning("Kept the summary only (%s)", type(exc).__name__)
        score, remote, track = score_job(title, item["description"], item["location"], item.get("workplace", ""), item.get("salary", ""), item.get("employment_type", ""))
        if not in_reach(item["location"], remote, item.get("near", False)):  # the full ad says it is not really remote
            return "filtered"
    db.add(Job(source=item["source"], board=item["board"], external_id=item["external_id"][:300], title=title[:300], company=item["company"][:300],
               location=item["location"][:300], description=item["description"], url=url, salary=item.get("salary", "Not listed")[:200],
               employment_type=item.get("employment_type", "Unspecified")[:100], score=score, remote=remote, track=track))
    db.commit()
    return "added"


def current_employers(db):
    """Places the owner still works, from the fact library, so the app never lines up an application to them."""
    try:
        roles = [r for v in get_facts(db)["tracks"] for r, _ in bullets_for(get_facts(db), v)]
    except ValueError:
        return set()
    return {name.strip().lower() for r in roles if "present" in r["dates"].lower() for name in r["company"].split("/") if name.strip()}


def mailbox_settings(db):
    """{'host', 'user', 'password'} for the alert mailbox, or None when it is not set up."""
    row = db.get(Setting, "mailbox")
    box = json.loads(row.value) if row else None
    return {**box, "password": sec.decrypt(box["password"])} if box else None


def read_alerts(db, save_all, errors):
    """Add the jobs in new alert emails. The place in the mailbox is stored only after its jobs are."""
    if not db.get(Setting, "mailbox"):
        return
    row = db.get(Setting, "mailbox_seen")
    try:
        with alerts.Mailbox(**mailbox_settings(db)) as box:
            mail, seen = box.new_alerts(json.loads(row.value) if row else {})
    except (alerts.MailboxError, RuntimeError) as exc:
        errors.append(f"Alert mailbox: {exc}")
        db.merge(Setting(key="mailbox_state", value=json.dumps({"at": now_utc().isoformat(), "problem": str(exc)})))
        db.commit()
        return
    for source, pages in mail.items():
        jobs, unread = [], 0
        for markup in pages:
            try:
                found = alerts.parse_jobs(source, markup)
            except Exception as exc:  # one odd email must not stop the rest
                log.warning("Could not read an alert (%s)", type(exc).__name__)
                found = []
            jobs += found
            unread += not found
        problem = f"No jobs could be read in {unread} of {len(pages)} new emails" if unread else ""
        save_all(LABELS[source], jobs)
        if unread == len(pages):
            errors.append(f"{LABELS[source]}: {problem}")
        db.merge(Setting(key=f"site:{source}", value=json.dumps({"at": now_utc().isoformat(), "ok": True, "problems": problem})))
    db.merge(Setting(key="mailbox_seen", value=json.dumps(seen)))
    db.merge(Setting(key="mailbox_state", value=json.dumps({"at": now_utc().isoformat(), "problem": ""})))
    db.query(Job).filter(Job.source.in_(alerts.SITES), Job.is_open, Job.discovered_at < now_utc() - STALE).update({"is_open": False}, synchronize_session=False)
    db.commit()


def last_check(db, source, key=None):
    row = db.get(Setting, key or f"site:{source}")
    return json.loads(row.value) if row else {}


def is_due(db, source):
    """Sites are checked at their own pace. A failed check is tried again at the next scan."""
    last = last_check(db, source)
    return not last.get("ok") or now_utc() - datetime.fromisoformat(last["at"]) >= timedelta(hours=SITES[source][3], minutes=-5)


@celery_app.task(name="app.tasks.scan_jobs")
def scan_jobs():
    with SessionLocal() as db:
        run = ScanRun()
        db.add(run)
        db.commit()
        counts, errors, mine = {"added": 0, "known": 0, "filtered": 0}, [], current_employers(db)
        applied = applied_openings(db)

        def save_all(name, jobs):
            for item in jobs:
                if any(re.search(rf"\b{re.escape(name)}\b", item["company"].lower()) for name in mine):
                    counts["filtered"] += 1
                    continue
                if opening_key(item["title"], item["company"]) in applied and not db.query(Job).filter_by(url=item["url"]).first():
                    counts["known"] += 1  # already applied to this opening, so do not offer it again
                    continue
                try:
                    counts[save_job(db, item)] += 1
                except SQLAlchemyError as exc:
                    db.rollback()
                    log.exception("Could not save a posting")
                    errors.append(f"{name}: could not save “{item['title'][:60]}” ({type(exc).__name__})")

        for source, board, jobs, error in configured_feeds():
            if error:
                errors.append(f"{LABELS.get(source, source)} {board}: {error}")
                continue
            save_all(f"{LABELS.get(source, source)} {board}", jobs)
            listed = {i["external_id"] for i in jobs}
            for job in db.query(Job).filter_by(source=source, board=board, is_open=True):
                if job.external_id not in listed:
                    job.is_open = False
            db.commit()
        for source in SITES:
            if site_state(source) != "on" or not is_due(db, source):
                continue
            jobs, problems = SITES[source][5]()
            errors += [f"{LABELS[source]}, {p}" for p in problems]
            save_all(LABELS[source], jobs)
            # A search shows only recent ads, so a missing one is not proof that it closed. Let it age out instead.
            listed = {i["external_id"] for i in jobs}
            for job in db.query(Job).filter(Job.source == source, Job.is_open, Job.discovered_at < now_utc() - STALE):
                job.is_open = job.external_id in listed
            db.merge(Setting(key=f"site:{source}", value=json.dumps({"at": now_utc().isoformat(), "ok": bool(jobs) or not problems, "problems": "; ".join(problems)[:300]})))
            db.commit()
        read_alerts(db, save_all, errors)
        if remote_only():  # clear out on-site and hybrid jobs found before this was turned on; they stay under Dismissed
            db.query(Job).filter(Job.remote.is_(False), Job.source != "manual", Job.status.in_(("new", "reviewed"))).update({"status": "dismissed"}, synchronize_session=False)
        run.added, run.known, run.filtered = counts["added"], counts["known"], counts["filtered"]
        run.found, run.errors, run.finished_at = sum(counts.values()), "\n".join(errors[:30]), now_utc()
        db.commit()
        if config.flag("INSTANT_ALERTS"):
            announce_matches(db)
        auto_draft(db)
        return counts


def auto_draft_limit():
    """Automatic drafts allowed per day. 0 when AI or this feature is off."""
    return config.integer("AUTO_DRAFT_PER_DAY", 10, 0, 100) if ai.enabled() else 0


def auto_draft_score():
    return config.integer("AUTO_DRAFT_MIN_SCORE", 75, 0, 100)


def auto_draft(db):
    """Write a custom resume summary and cover letter for the strongest new matches. They stay drafts until the owner approves them."""
    day_ago = now_utc() - timedelta(days=1)
    drafts = db.query(AuditLog).filter(AuditLog.action == "ai_draft", AuditLog.at > day_ago)
    room = min(auto_draft_limit() - drafts.filter(AuditLog.detail.endswith("(automatic)")).count(), config.integer("AI_DAILY_LIMIT", 30) - drafts.count())
    if room <= 0:
        return
    # One automatic draft per employer each week: staffing firms list many near-identical jobs.
    recent = db.query(func.lower(Job.company)).join(Application, Application.job_id == Job.id).filter(Application.created_at > now_utc() - timedelta(days=7))
    busy = {company for company, in recent}
    facts = get_facts(db)
    # A letter can only be specific when the ad has some detail in it.
    jobs = db.query(Job).filter(Job.status == "new", Job.is_open, Job.source != "manual", Job.score >= auto_draft_score(), func.length(Job.description) >= 300)
    for job in jobs.order_by(Job.score.desc(), Job.id.desc()).limit(300).all():
        if room <= 0:
            break
        if job.company.lower() in busy or db.query(Application).filter_by(job_id=job.id).first():
            continue
        busy.add(job.company.lower())
        room -= 1
        app = create_draft(db, job, facts)
        app.ai_status = "queued"
        db.add(AuditLog(action="ai_draft", detail=f"application {app.id} (automatic)"))
        db.commit()
        try:
            tailor_application.apply_async(args=(app.id,), retry=False)
        except Exception as exc:
            log.error("Could not queue a draft: %s", type(exc).__name__)
            app.ai_status, app.ai_notes = "error", "The automatic draft could not be started. Choose Tailor with AI to try again."
            db.commit()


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


def deliver(subject, body, **extra):
    try:
        notify.send(f"JobHunter: {subject}", body, **extra)
        return True
    except (smtplib.SMTPException, OSError) as exc:
        log.error("Email not sent: %s", type(exc).__name__)
        return False


def due_follow_ups(db):
    """Sent a week ago or more, with no reply and no follow-up yet."""
    return db.query(Application, Job).join(Job, Job.id == Application.job_id).filter(
        Application.status == "submitted", Application.submitted_at < now_utc() - FOLLOW_UP, Application.followed_up_at.is_(None)).order_by(Application.submitted_at)


def morning_jobs(db):
    """(best matches, best from alert emails), each [(job, application or None)]. One per employer, and nothing listed on an earlier morning."""
    rows = db.query(Job, Application).outerjoin(Application, Application.job_id == Job.id).filter(
        Job.is_open, Job.listed.is_(False), Job.source != "manual", Job.discovered_at > now_utc() - timedelta(days=7),
        (Job.status == "new") | ((Application.status == "draft") & (Application.ai_status == "done"))).order_by(Job.score.desc(), Job.id.desc()).limit(1000)
    applied, employers, scanned, alerted = applied_openings(db), set(), [], []
    for job, app in rows:
        group, room = (alerted, 5) if job.source in alerts.SITES else (scanned, 7)
        if len(group) < room and job.company.lower() not in employers and opening_key(job.title, job.company) not in applied:
            employers.add(job.company.lower())
            group.append((job, app))
    return scanned, alerted


def describe(number, job, app, facts):
    track = app.track if app else job.track if job.track in TRACKS else "senior"
    matches, gaps = fit_of(job, facts, app)
    lines = [f"{number}. {job.title}, {job.company}", f"   Pay: {job.salary}", f"   Place: {job.location or 'not listed'}", f"   Fit: {job.score} of 100" + (f". Matches: {'; '.join(matches)}" if matches else ""),
             f"   Gaps: {'; '.join(gaps) or 'none found by the automatic check'}"]
    if job.source in alerts.SITES:
        lines.append(f"   {LABELS[job.source]} show only part of the ad, so read the full one first.")
    return "\n".join(lines + [f"   Resume: {facts['tracks'][track]['label']}" + (", tailored by AI. Download it from JobHunter" if app else ", attached"), f"   Letter: number {number} below", f"   Apply: {job.url}", f"   Files and I applied button: {config.text('SITE_URL')}/job/{job.id}"])


def digest_text(db, picks=((), ())):
    now, facts = now_utc(), get_facts(db)
    sent = db.query(Application).filter(Application.submitted_at > now - timedelta(days=1)).count()
    due = due_follow_ups(db).limit(15).all()
    ready = db.query(Application).filter_by(status="approved").count()
    unconfirmed = db.query(Application).filter(Application.status.in_(("submitting", "unconfirmed"))).count()
    new = db.query(Job).filter_by(status="new", is_open=True).count()
    last = db.query(ScanRun).order_by(ScanRun.id.desc()).first()
    lines, letters, number = [], [], 0
    for heading, group in zip(("BEST NEW JOBS", "BEST FROM YOUR JOB ALERTS"), picks):
        if group:
            lines += [heading, ""]
        for job, app in group:
            number += 1
            track = app.track if app else job.track if job.track in TRACKS else "senior"
            lines += [describe(number, job, app, facts), ""]
            letters += [f"--- {number}. {job.title}, {job.company} ---", "", app.cover_letter if app else standard_letter(job, facts, track), ""]
    if not number:
        lines += ["No new jobs since the last list.", ""]
    if due:
        lines += ["NO REPLY AFTER 7 DAYS, consider a follow-up:"] + [f"- {j.title}, {j.company} (sent {a.submitted_at:%b %d}) {config.text('SITE_URL')}/job/{j.id}" for a, j in due] + [""]
    lines += ["TOTALS", f"Sent in the last 24 hours: {sent} (goal {config.integer('DAILY_TARGET_APPLICATIONS', 10)})", f"Approved and waiting to be sent: {ready}", f"New jobs to review: {new}"]
    if unconfirmed:
        lines.append(f"Submissions to confirm by hand: {unconfirmed}")
    if last and last.errors:
        lines += ["", "Problems in the last scan:", last.errors]
    lines += ["", f"Answers for application forms: {config.text('SITE_URL')}/answers"]
    if letters:
        lines += ["", "COVER LETTERS", "Drafts. Read each one and change what does not sound like you before you send it.", ""] + letters
    return "\n".join(lines)


@celery_app.task(name="app.tasks.daily_digest")
def daily_digest():
    if not notify.enabled():
        return
    with SessionLocal() as db:
        picks, facts = morning_jobs(db), get_facts(db)
        jobs = [pair for group in picks for pair in group]
        tracks = {app.track if app else job.track for job, app in jobs} & set(TRACKS)
        files = [(f"{facts['tracks'][t]['file_name']}.docx", resume_docx(build_resume(facts, t))) for t in sorted(tracks)]
        subject = f"{len(jobs)} job{'s' if len(jobs) != 1 else ''} for this morning" if jobs else "daily summary"
        if deliver(subject, digest_text(db, picks), attachments=files):
            for job, _ in jobs:
                job.listed = True
            db.commit()


def read_pasted(job, app, facts, client=None):
    """Turn the pasted page into a job, then start its application again from the standard version. Returns what to say if it is not remote."""
    posting, description = ai.read_page(job.description, client)
    place = " ".join(posting.location.split())
    if posting.workplace != "not stated" and posting.workplace not in place.lower():
        place = f"{place} ({posting.workplace})" if place else posting.workplace.capitalize()
    job.title, job.company, job.location = " ".join(posting.title.split())[:300], " ".join(posting.company.split())[:300], place[:300]
    job.salary, job.employment_type = posting.pay.strip()[:200] or "Not listed", posting.job_type.strip()[:100] or "Unspecified"
    job.description, job.pasted = description, False
    job.score, job.remote, job.track = score_job(job.title, description, job.location, posting.workplace, job.salary, job.employment_type)
    status = app.ai_status
    reset_to_base(app, job, facts, job.track if job.track in TRACKS else "senior")
    app.ai_status = status
    if posting.workplace in ("on-site", "hybrid"):
        return f"This job is {posting.workplace}, and you want fully remote jobs only."
    if posting.workplace == "remote":
        return "The page calls this job remote, but the ad also mentions office days or another limit. Read that part before you go on."
    return "The page does not clearly say that this job is fully remote."


@celery_app.task(name="app.tasks.tailor_application")
def tailor_application(app_id, client=None):
    with SessionLocal() as db:
        app = db.get(Application, app_id)
        job = db.get(Job, app.job_id) if app else None
        if not job or app.ai_status != "queued" or app.status != "draft":
            return
        facts = get_facts(db)
        try:
            if job.pasted:
                not_remote = read_pasted(job, app, facts, client)
                if remote_only() and not job.remote:  # stop before writing anything; tailoring again goes on, because the page has been read
                    app.ai_status, app.ai_notes = "not_remote", not_remote
                    db.commit()
                    return
                db.commit()
            before = package_hash(app, facts)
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
        apply_wording(app, facts, [(b.id, b.text) for b in draft.bullets])
        app.ai_status = "done"
        app.ai_notes = "\n".join([f"* {e}" for e in draft.employer[:4]] + [f"+ {m}" for m in draft.matches[:6]] + [f"- {g}" for g in draft.gaps[:6]])
        db.add(AuditLog(action="ai_draft_done", detail=f"application {app.id}"))
        db.commit()
