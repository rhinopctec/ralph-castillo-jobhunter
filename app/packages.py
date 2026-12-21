"""Application packages: drafting, fact checks and approval."""
import hashlib
import json

from .docx_export import cover_letter_docx, resume_docx
from .facts import TRACKS, build_resume, bullets_for, check_claims, load_default_facts, validate_facts
from .models import Application, Setting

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


def reset_to_base(app, job, facts, track):
    app.track, app.bullet_ids = track, ""
    app.tailored_resume = facts["tracks"][track]["summary"]
    app.cover_letter = COVER[track].format(title=job.title, company=job.company, name=facts["name"])
    app.ai_status = app.ai_notes = ""


def resume_of(app, facts):
    return build_resume(facts, app.track, app.tailored_resume.strip() or None, ids_of(app))


def package_hash(app, facts):
    """Covers everything the employer would receive, including the fact library text."""
    content = json.dumps([resume_of(app, facts), app.cover_letter], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(content.encode()).hexdigest()


def warnings_of(app, job, facts):
    found = check_claims(app.tailored_resume, facts) + check_claims(app.cover_letter, facts, (job.title, job.company))
    if not app.cover_letter.strip():
        found.append("The cover letter is empty.")
    return list(dict.fromkeys(found))


def is_approved(app, facts):
    return app.user_approved and app.approved_hash == package_hash(app, facts)


def files_of(app, facts):
    """[(filename, bytes)] for the resume and the cover letter."""
    r = resume_of(app, facts)
    return [(f"{facts['tracks'][app.track]['file_name']}.docx", resume_docx(r)),
            (f"{facts['name'].replace(' ', '_')}_Cover_Letter.docx", cover_letter_docx(r, app.cover_letter))]


def valid_bullets(facts, track, wanted):
    """Keep only ids that exist for this version, in resume order."""
    wanted = set(wanted)
    return [b for _, bullets in bullets_for(facts, track) for b, _ in bullets if b in wanted]
