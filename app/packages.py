"""Application packages: drafting, fact checks and approval."""
import hashlib
import json
import re
from datetime import timedelta

from .docx_export import cover_letter_docx, resume_docx
from .facts import CREDENTIALS, TRACKS, _all_text, build_resume, bullets_for, check_claims, load_default_facts, safe_rewording, validate_facts
from .models import Application, Job, Setting, now_utc
from .pdf_export import cover_letter_pdf, resume_pdf
from .scoring import TERMS, _has

COVER = {
    "senior": """Dear Hiring Team,

I am applying for the {title} role at {company}. I am a cybersecurity consultant specializing in Microsoft Sentinel, Defender XDR, and Entra ID, and I have led incident response and threat hunting work for enterprise clients.

I came to consulting from the operations side. From 2012 to 2021 I ran infrastructure and security across the Americas for Frost S.A., with 25 engineers in 5 countries. I have had to keep services running while securing them, and I approach security work with that in mind.

I would be glad to talk through the role with you.

Sincerely,
{name}""",
    "support": """Dear Hiring Team,

I am applying for the {title} role at {company}. I have supported technology for 1,500 students and staff across multiple school campuses, from ordering and setting up equipment to ongoing support.

I am CompTIA A+ certified, I have worked with Microsoft 365, Entra ID, Active Directory, and Intune, and I speak English and Spanish. My background also includes management and security roles. I am applying here because I want hands-on support work. I am available for overnight, weekend, and rotating shifts, and I am open to temporary or contract positions.

I would be glad to talk through the role with you.

Sincerely,
{name}""",
}


def get_facts(db):
    saved = db.get(Setting, "facts")
    return validate_facts(json.loads(saved.value)) if saved else load_default_facts()


def ids_of(app):
    return [x for x in (app.bullet_ids or "").split(",") if x] or None


def create_draft(db, job, facts):
    app = Application(job_id=job.id)
    reset_to_base(app, job, facts, job.track if job.track in TRACKS else "senior")
    db.add(app)
    job.status = "applying"
    db.commit()
    return app


def standard_letter(job, facts, track):
    return COVER[track].format(title=job.title, company=job.company, name=facts["name"])


def reset_to_base(app, job, facts, track):
    app.track, app.bullet_ids, app.rewrites = track, "", ""
    app.tailored_resume = facts["tracks"][track]["summary"]
    app.cover_letter = standard_letter(job, facts, track)
    app.ai_status = app.ai_notes = ""


def rewrites_of(app, facts):
    """{bullet id: {'from', 'to', 'use'}}. One is ignored once its original changes in the fact library."""
    now = {i: text for _, bullets in bullets_for(facts, app.track) for i, text in bullets}
    return {i: r for i, r in json.loads(app.rewrites or "{}").items() if now.get(i) == r["from"]}


def apply_wording(app, facts, bullets):
    """Take the AI's bullets [(id, text)]: keep its choice and order, and keep only rewording that adds no new claim."""
    known = {i: (role, text) for role, items in bullets_for(facts, app.track) for i, text in items}
    picked = [(i, " ".join(text.split())) for i, text in bullets if i in known]
    app.bullet_ids = ",".join(dict.fromkeys(i for i, _ in picked))
    app.rewrites = json.dumps({i: {"from": known[i][1], "to": text, "use": True} for i, text in picked if text != known[i][1] and safe_rewording(known[i][1], text, known[i][0])}, ensure_ascii=False)


def arranged(app, facts):
    """[(role, [(id, original text)])] with the chosen bullets first, in their order, then the rest."""
    order = {i: n for n, i in enumerate(ids_of(app) or [])}
    return [(role, sorted(items, key=lambda b: order.get(b[0], len(order)))) for role, items in bullets_for(facts, app.track)]


def resume_of(app, facts):
    return build_resume(facts, app.track, app.tailored_resume.strip() or None, ids_of(app), {i: r["to"] for i, r in rewrites_of(app, facts).items() if r["use"]})


def package_hash(app, facts):
    """Covers everything the employer would receive, including the fact library text."""
    content = json.dumps([resume_of(app, facts), app.cover_letter], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(content.encode()).hexdigest()


def warnings_of(app, job, facts):
    found = check_claims(app.tailored_resume, facts) + check_claims(app.cover_letter, facts, (job.title, job.company))
    used = sum(r["use"] and (ids_of(app) is None or i in ids_of(app)) for i, r in rewrites_of(app, facts).items())
    if used:
        found.append(f"{used} resume bullet{'s were' if used != 1 else ' was'} reworded by AI. Compare each one with your original.")
    if not app.cover_letter.strip():
        found.append("The cover letter is empty.")
    return list(dict.fromkeys(found))


def is_approved(app, facts):
    return app.user_approved and app.approved_hash == package_hash(app, facts)


def files_of(app, facts, kind="docx"):
    """[(filename, bytes)] for the resume and the cover letter."""
    r = resume_of(app, facts)
    return [(f"{facts['tracks'][app.track]['file_name']}.{kind}", (resume_pdf if kind == "pdf" else resume_docx)(r)),
            (f"{facts['name'].replace(' ', '_')}_Cover_Letter.{kind}", (cover_letter_pdf if kind == "pdf" else cover_letter_docx)(r, app.cover_letter))]


def valid_bullets(facts, track, wanted):
    """Keep only ids that exist for this version, in the order given."""
    known = {b for _, bullets in bullets_for(facts, track) for b, _ in bullets}
    return [b for b in dict.fromkeys(wanted) if b in known]


def fit_of(job, facts, app=None):
    """(matches, gaps): from the AI's reading when there is one, otherwise from the skills and credentials the ad names."""
    if app and app.ai_status == "done" and app.ai_notes:
        lines = app.ai_notes.split("\n")
        return [x[2:] for x in lines if x.startswith("+ ")], [x[2:] for x in lines if x.startswith("- ")]
    track = job.track if job.track in TRACKS else "senior"
    ad, library = f"{job.title}\n{job.description}".lower(), _all_text(facts).lower()
    pending = "\n".join(facts["in_progress"]).lower()
    gaps = []
    for term in CREDENTIALS:
        if re.search(r"(?<![\w-])" + re.escape(term.lower()) + r"(?![\w-])", ad):
            if term.lower() in pending:
                gaps.append(f"{term} (you have it in progress)")
            elif term.lower() not in library:
                gaps.append(term)
    return [t for t in dict.fromkeys(TERMS[track]) if _has(t, ad) and _has(t, library)][:8], gaps[:8]


APPLIED_FOR = timedelta(days=180)
FILLER = {"inc", "llc", "ltd", "corp", "corporation", "co", "company", "the", "remote", "us", "usa"}


def opening_key(title, company):
    """The same opening gets the same key on every site, whatever the punctuation, 'Inc.' or 'Remote'."""
    parts = [" ".join(w for w in re.findall(r"[a-z0-9+#]+", text.lower()) if w not in FILLER) for text in (title, company)]
    return tuple(parts) if all(parts) and parts[1] not in ("unknown", "not listed") else None


def applied_openings(db):
    """{opening key: job id} for everything sent in the last 180 days."""
    rows = db.query(Job.title, Job.company, Job.id).join(Application, Application.job_id == Job.id).filter(Application.submitted_at > now_utc() - APPLIED_FOR)
    return {key: job_id for title, company, job_id in rows if (key := opening_key(title, company))}


def applied_elsewhere(db, job):
    """The job id of the same opening if it was already applied to, or None."""
    found = applied_openings(db).get(opening_key(job.title, job.company))
    return found if found != job.id else None


def dismiss_twins(db, job):
    """After applying, take the same opening from other sites off the lists."""
    key = opening_key(job.title, job.company)
    for other in db.query(Job).filter(Job.status.in_(("new", "reviewed")), Job.id != job.id):
        if key and opening_key(other.title, other.company) == key:
            other.status = "dismissed"
