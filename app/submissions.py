"""Sends an approved package through a channel the employer has authorized. There is no bot and no form-filling here.

Greenhouse and Lever only accept API applications that carry a secret key issued by the employer.
Without a key saved for that exact job board, the only choices are the employer's page or an address they publish."""
import json
import re
import smtplib

import requests

from . import notify
from .models import EmployerAuthorization
from .security import decrypt
from .sources import HEADERS, SLUG

GREENHOUSE_FIELDS = {"first_name", "last_name", "email", "phone", "resume", "resume_text", "cover_letter", "cover_letter_text"}
EMAIL = re.compile(r"^[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[A-Za-z]{2,}$")
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class Rejected(Exception):
    """Nothing was submitted. It is safe to try again."""


class Unconfirmed(Exception):
    """The request may have gone through, so it must not be repeated automatically."""


def authorization_for(db, job):
    if job.source not in ("greenhouse", "lever") or not job.board:
        return None
    return db.query(EmployerAuthorization).filter_by(provider=job.source, board=job.board).first()


def submit(db, method, job, app, facts, files, email_to=""):
    """Returns a reference for the record. Raises Rejected or Unconfirmed."""
    if method == "email":
        return _email(job, app, facts, files, email_to)
    auth = authorization_for(db, job)
    if not auth or method != job.source:
        raise Rejected("No employer authorization is saved for this job board.")
    if not SLUG.match(job.board) or not re.fullmatch(r"[A-Za-z0-9-]+", job.external_id):
        raise Rejected("This job has no valid posting ID.")
    return (_greenhouse if method == "greenhouse" else _lever)(job, app, facts, files, decrypt(auth.api_key))


def _email(job, app, facts, files, email_to):
    if not notify.enabled():
        raise Rejected("Outgoing email is not set up.")
    if not EMAIL.match(email_to):
        raise Rejected("Enter one valid email address.")
    try:
        notify.send(f"Application: {job.title} - {facts['name']}", app.cover_letter, to=email_to, attachments=files, reply_to=facts["contact"]["email"])
    except (smtplib.SMTPConnectError, smtplib.SMTPHeloError, smtplib.SMTPAuthenticationError, smtplib.SMTPNotSupportedError,
            smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError, ConnectionRefusedError) as exc:
        raise Rejected(f"The mail server refused the message ({type(exc).__name__}).") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise Unconfirmed(f"The mail server stopped responding ({type(exc).__name__}). Check your Sent folder.") from exc
    return f"Emailed to {email_to}"


def _post(url, what, **kwargs):
    # Exceptions from requests can contain the URL, which holds the key for Lever, so only their type is shown.
    try:
        response = requests.post(url, timeout=60, headers=HEADERS, allow_redirects=False, **kwargs)
    except requests.RequestException as exc:
        raise Unconfirmed(f"{what} did not answer ({type(exc).__name__}). Check with the employer before trying again.") from None
    if response.status_code >= 500 or 300 <= response.status_code < 400:
        raise Unconfirmed(f"{what} returned HTTP {response.status_code}. Check with the employer before trying again.")
    if response.status_code >= 400:
        raise Rejected(f"{what} rejected the application (HTTP {response.status_code}).")
    return response


def unanswerable_questions(posting):
    """Required Greenhouse questions this app must leave to you. Greenhouse does not reject incomplete applications, so we must."""
    asked = list(posting.get("questions") or []) + list(posting.get("location_questions") or [])
    for block in posting.get("compliance") or []:
        asked += block.get("questions") or []
    missing = [q.get("label") or "Unnamed question" for q in asked
               if q.get("required") and not GREENHOUSE_FIELDS & {f.get("name") for f in q.get("fields") or []}]
    missing += [q.get("label") or "Demographic question" for q in (posting.get("demographic_questions") or {}).get("questions") or [] if q.get("required")]
    if any(d.get("requires_consent") or d.get("requires_processing_consent") or d.get("requires_retention_consent") for d in posting.get("data_compliance") or []):
        missing.append("Data-privacy consent")
    return missing


def _greenhouse(job, app, facts, files, key):
    url = f"https://boards-api.greenhouse.io/v1/boards/{job.board}/jobs/{job.external_id}"
    try:
        posting = requests.get(url, params={"questions": "true"}, timeout=20, headers=HEADERS)
        posting.raise_for_status()
        missing = unanswerable_questions(posting.json())
    except (requests.RequestException, ValueError) as exc:
        raise Rejected(f"Could not read the job's questions ({type(exc).__name__}). The posting may be closed.") from None
    if missing:
        raise Rejected("This job asks questions only you should answer: " + "; ".join(missing[:8]) + ". Apply on the employer's page.")
    first, _, last = facts["name"].partition(" ")
    c = facts["contact"]
    _post(url, "Greenhouse", auth=(key, ""), data={"first_name": first, "last_name": last, "email": c["email"], "phone": c["phone"]},
          files={"resume": (files[0][0], files[0][1], DOCX_TYPE), "cover_letter": (files[1][0], files[1][1], DOCX_TYPE)})
    return f"Greenhouse job {job.external_id}"


def _lever(job, app, facts, files, key):
    c = facts["contact"]
    response = _post(f"https://api.lever.co/v0/postings/{job.board}/{job.external_id}", "Lever", params={"key": key},
                     data={"name": facts["name"], "email": c["email"], "phone": c["phone"], "comments": app.cover_letter,
                           "urls[LinkedIn]": c.get("linkedin", ""), "urls[Portfolio]": c.get("website", "")},
                     files={"resume": (files[0][0], files[0][1], DOCX_TYPE)})
    try:
        body = response.json()
    except (ValueError, json.JSONDecodeError):
        body = {}
    if body.get("ok") is False:
        raise Rejected("Lever rejected the application.")
    if not body.get("applicationId"):
        raise Unconfirmed("Lever answered without an application ID. Check with the employer before trying again.")
    return f"Lever application {str(body['applicationId'])[:100]}"
