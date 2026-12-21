from collections import Counter
from datetime import timedelta
from zoneinfo import ZoneInfo

from . import config
from .models import Application, Job, now_utc
from .security import _aware
from .sources import LABELS

TRACK_NAMES = {"senior": "Senior cybersecurity", "support": "IT support (Tier 1–2)"}
METHOD_NAMES = {"manual": "Employer's page", "email": "Email", "greenhouse": "Greenhouse key", "lever": "Lever key"}


def percent(part, whole):
    return f"{100 * part / whole:.0f}%" if whole else "–"


def report(db):
    zone = ZoneInfo(config.text("TIMEZONE", "America/Chicago"))
    rows = db.query(Application, Job).join(Job, Job.id == Application.job_id).all()
    sent = [(a, j) for a, j in rows if a.submitted_at]

    def week_of(stamp):
        day = stamp.astimezone(zone).date()
        return day - timedelta(days=day.weekday())

    this_week = week_of(now_utc())
    weeks = [this_week - timedelta(weeks=n) for n in range(7, -1, -1)]
    per_week = Counter(week_of(_aware(a.submitted_at)) for a, _ in sent)
    replies = sum(bool(a.responded_at) for a, _ in sent)
    interviews = sum(bool(a.interviewed_at) for a, _ in sent)
    offers = sum(a.status == "offer" for a, _ in sent)

    def breakdown(key):
        groups = {}
        for a, j in sent:
            groups.setdefault(key(a, j), []).append(a)
        table = []
        for name, group in sorted(groups.items(), key=lambda x: -len(x[1])):
            interviewed = sum(bool(a.interviewed_at) for a in group)
            table.append({"name": name, "sent": len(group), "replies": sum(bool(a.responded_at) for a in group),
                          "interviews": interviewed, "rate": percent(interviewed, len(group))})
        return table

    return {
        "weekly": [{"label": f"{w:%b} {w.day}", "count": per_week[w]} for w in weeks],
        "peak": max([per_week[w] for w in weeks] + [1]),
        "funnel": [("Jobs matched", db.query(Job).count()), ("Drafted", len(rows)), ("Sent", len(sent)), ("Replied", replies),
                   ("Interviewed", interviews), ("Offers", offers)],
        "total": len(sent), "sent_this_week": per_week[this_week],
        "reply_rate": percent(replies, len(sent)), "interview_rate": percent(interviews, len(sent)),
        "tables": [("Resume version", breakdown(lambda a, j: TRACK_NAMES.get(a.track, a.track))),
                   ("Job source", breakdown(lambda a, j: LABELS.get(j.source, j.source))),
                   ("Sent through", breakdown(lambda a, j: METHOD_NAMES.get(a.submission_method, "Not recorded")))],
    }
