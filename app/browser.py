"""The browser extension: a copy made for this server, and the few requests it may send.

The copy holds a random key that works only for the /ext/ addresses below. Only its hash is stored. Making a new copy, or turning the
extension off, stops the old key. The extension never sends anything to a job site or an employer."""
import hmac
import io
import json
import secrets
import zipfile
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from . import actions, ai, config, packages
from . import security as sec
from .db import get_db
from .models import Application, Job, Setting

FILES = Path(__file__).parent / "extension"
PROBLEMS = {
    "paste_link": "There is no job text on this page.",
    "paste_short": "There is too little text on this page. Open one job so that its full description shows, then click the JobHunter icon again.",
    "url": "Pages with this kind of address cannot be read.",
    "ai_off": "AI is off on your JobHunter server. The steps to turn it on are on its dashboard.",
    "ai_limit": "You have reached today's AI limit (AI_DAILY_LIMIT on your server).",
    "locked": "This application has already been sent.",
}


def make_copy(db):
    """A zip of the extension that knows this server's address and holds a new key."""
    site, key = config.text("SITE_URL").rstrip("/"), secrets.token_urlsafe(32)
    db.merge(Setting(key="extension", value=sec._sha(key)))
    db.commit()
    manifest = json.loads((FILES / "manifest.json").read_text("utf-8"))
    manifest["host_permissions"] = [f"https://{urlsplit(site).hostname}/*"]  # the only site it may contact
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(FILES.iterdir()):
            if path.name != "manifest.json":
                z.writestr(f"jobhunter-extension/{path.name}", path.read_bytes())
        z.writestr("jobhunter-extension/manifest.json", json.dumps(manifest, indent=2))
        z.writestr("jobhunter-extension/config.js", f"// Private: this key connects the extension to your server.\nexport const SITE = {json.dumps(site)};\nexport const KEY = {json.dumps(key)};\n")
    return buffer.getvalue()


def connected(request: Request, db: Session = Depends(get_db)):
    saved = db.get(Setting, "extension")
    key = request.headers.get("authorization", "").removeprefix("Bearer ")
    if not saved or not hmac.compare_digest(sec._sha(key), saved.value):
        raise HTTPException(401, "This copy of the extension is no longer connected.")


router = APIRouter(prefix="/ext", dependencies=[Depends(connected)])


class Page(BaseModel):
    text: str = ""
    url: str = ""
    again: bool = False


def find(db, app_id):
    record = db.get(Application, app_id)
    if not record:
        raise HTTPException(404, "That application no longer exists.")
    return record, db.get(Job, record.job_id)


def state(db, record, problem=None):
    job, facts = db.get(Job, record.job_id), packages.get_facts(db)
    if record.status not in actions.EDITABLE:
        stage = "applied"
    elif record.ai_status == "queued":
        stage = "reading" if job.pasted else "writing"
    else:
        stage = record.ai_status or "draft"
    out = {"id": record.id, "job": job.id, "stage": stage, "problem": PROBLEMS.get(problem, ""), "read": not job.pasted, "title": job.title, "company": job.company, "place": job.location, "pay": job.salary,
           "note": record.ai_notes if stage in ("error", "not_remote") else "", "applied_before": bool(packages.applied_elsewhere(db, job))}
    if stage in ("done", "applied"):
        lines = record.ai_notes.split("\n") if record.ai_status == "done" else []
        chosen = packages.ids_of(record)
        out |= {"employer": [x[2:] for x in lines if x.startswith("* ")], "matches": [x[2:] for x in lines if x.startswith("+ ")], "gaps": [x[2:] for x in lines if x.startswith("- ")],
                "summary": record.tailored_resume, "letter": record.cover_letter, "warnings": packages.warnings_of(record, job, facts),
                "changes": [{"from": r["from"], "to": r["to"]} for i, r in packages.rewrites_of(record, facts).items() if r["use"] and (chosen is None or i in chosen)]}
    return out


@router.post("/page")
def page(request: Request, page: Page, db: Session = Depends(get_db)):
    if not ai.enabled():
        return {"problem": PROBLEMS["ai_off"]}
    link = actions.clean_link(page.url)
    job = db.query(Job).filter_by(url=link).first() if link else None
    record = actions.application_of(db, job) if job else None
    if record and not page.again and (record.status not in actions.EDITABLE or record.ai_status in ("queued", "done", "not_remote")):
        return state(db, record)  # clicking twice on one job costs nothing
    record, problem = actions.take_page(request, db, page.text, page.url)
    return state(db, record, problem) if record else {"problem": PROBLEMS[problem]}


@router.get("/application/{app_id}")
def progress(app_id: int, db: Session = Depends(get_db)):
    return state(db, find(db, app_id)[0])


@router.post("/application/{app_id}/{action}")
def act(request: Request, app_id: int, action: str, db: Session = Depends(get_db)):
    record, job = find(db, app_id)
    problem = None
    if action == "tailor":
        problem = actions.start_ai(request, db, record)
    elif action == "applied":
        actions.record_sent(request, db, job)
    elif action == "skip":
        if actions.skip(db, job):
            return {"stage": "skipped"}
    else:
        raise HTTPException(404, "Unknown action.")
    db.refresh(record)
    return state(db, record, problem)


@router.get("/application/{app_id}/{which}.pdf")
def pdf(app_id: int, which: str, db: Session = Depends(get_db)):
    if which not in ("resume", "cover"):
        raise HTTPException(404, "That file does not exist.")
    name, data = packages.files_of(find(db, app_id)[0], packages.get_facts(db), "pdf")[which == "cover"]
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})
